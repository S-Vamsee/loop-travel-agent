"""A live screen for one run: what Loop is doing, and why it ruled everything else out.

    python -m loop.ui.server          then open http://127.0.0.1:8900

Deliberately separate from the old dashboard on 8787, which still drives the old agent.
Both can run at once until this one has earned the swap.

The agent runs in a worker thread and blocks at the hold until someone answers on the page,
so the approval on screen is the real one: the thread is genuinely waiting for it.
"""
from __future__ import annotations

import atexit
import json
import os
import pathlib
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from datetime import date
from typing import Any, Optional

import requests
from flask import Flask, jsonify, request, send_file

from ..adapters import testworld
from ..adapters.model import ModelBrain
from ..adapters.thinking import CheapestFew, QuoteEverything
from ..agent.limits import Budget, Limits
from ..agent.memory import Memory
from ..agent.runner import Agent
from ..core.money import Money
from ..core.traveller import Traveller
from ..core.trip import Brief, DateRange, Preference
from ..ports.approval import Approval, Hold
from ..ports.journal import Journal
from ..eval.score import score
from ..eval.snapshot import Snapshot

HERE = pathlib.Path(__file__).parent
ROOT = HERE.parent.parent
import sys
sys.path.insert(0, str(ROOT))
from world import CITIES          # noqa: E402  the search area, named in one place only
# The model key lives in a file, never in this code and never in a log. Loading it here
# keeps the adapter itself free of any idea where secrets are kept.
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT.parent / "sparkwell" / ".env")
    load_dotenv(ROOT / ".env")
except Exception:
    pass
app = Flask(__name__)
OWNER_TOKEN = secrets.token_urlsafe(24)
HOLD_TIMEOUT_SEC = 600

OWNER = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com",
                  phone="+15550000000", date_of_birth="1998-01-01", gender="M",
                  address="1 Market St, San Francisco")


class Run:
    """Everything the page needs about the run in progress."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.status = "idle"
        self.entries: list[dict] = []
        self.hold: Optional[dict] = None
        self.answer: Optional[Approval] = None
        self.answered = threading.Event()
        self.outcome: Optional[dict] = None
        self.scorecard: Optional[dict] = None
        self.pages: list[dict] = []
        self.html: dict[int, str] = {}
        self.seen: dict[str, int] = {}
        self.started_at = 0.0
        self.brief_line = ""
        self.brief: Optional[Brief] = None
        self.brain_name = ""
        self.model_calls: list[dict] = []
        self.budget: Optional[Budget] = None

    def snapshot(self) -> dict:
        with self.lock:
            times = [p["ms"] for p in self.pages]
            kinds = [e["kind"] for e in self.entries]
            searched = {e.get("merchant") for e in self.entries if e["kind"] == "searched"}
            stages = [
                ("Read your brief", "run_started" in kinds),
                ("Searched flights", "SkyHarbor" in searched),
                ("Searched hotels", "StayNest" in searched),
                (f"Opened {sum(k == 'quoted' for k in kinds)} checkout pages", "quoted" in kinds),
                ("Compared every trip against your rules", "considered" in kinds),
                ("Asked you", "holding_payment" in kinds),
                ("Paid", "booked" in kinds),
            ]
            now = next((i for i, (_, done) in enumerate(stages) if not done), len(stages)) - 1
            # While the owner is being asked, the screen must show the pages the money is for,
            # never whatever page happened to be loaded last.
            if self.hold:
                focus = [dict(l) for l in self.hold["lines"]]
            elif self.pages:
                focus = [{"label": "the page being read now", "total": "",
                          "page": self.pages[-1]["n"], "source": self.pages[-1]["view"]}]
            else:
                focus = []
            ordered = sorted(times)
            tin = sum(c["input"] for c in self.model_calls)
            tout = sum(c["output"] for c in self.model_calls)
            return {"status": self.status, "brief": self.brief_line,
                    "brain": {"name": self.brain_name,
                              "calls": len(self.model_calls),
                              "model": self.model_calls[0]["model"] if self.model_calls else "",
                              "input": tin, "output": tout, "tokens": tin + tout,
                              "cost_usd": round(sum(c["cost_usd"] for c in self.model_calls), 6),
                              "errors": sum(1 for c in self.model_calls if c["error"])},
                    "budget": self.budget.as_dict() if self.budget else None,
                    "learned": [f"{e.get('merchant', '')}: {e.get('note', '')}"
                                for e in self.entries if e["kind"] == "learned"],
                    "elapsed": round(time.time() - self.started_at, 1) if self.started_at else 0,
                    "entries": list(self.entries), "hold": self.hold, "outcome": self.outcome,
                    "scorecard": self.scorecard,
                    "page": self.pages[-1] if self.pages else None,
                    "stages": [{"what": w, "done": d} for w, d in stages],
                    "stage_now": now,
                    "focus": focus,
                    "pages": self.pages[-40:],
                    "network": {
                        "requests": len(times),
                        "total_ms": sum(times),
                        "p50_ms": ordered[len(ordered) // 2] if ordered else 0,
                        "p95_ms": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] if ordered else 0,
                        "slowest_ms": ordered[-1] if ordered else 0,
                    }}


RUN = Run()


class LiveJournal(Journal):
    def record(self, kind: str, **fields: Any) -> None:
        with RUN.lock:
            RUN.entries.append({"at": round(time.time() - RUN.started_at, 2), "kind": kind,
                                **json.loads(json.dumps(fields, default=str))})


class WebApprover:
    """Blocks the agent until a human answers on the page. Silence times out as a refusal."""

    def ask(self, hold: Hold) -> Approval:
        with RUN.lock:
            RUN.status = "waiting for you"
            RUN.hold = {
                "total": str(hold.total), "remaining": str(hold.remaining),
                "destination": hold.option.destination,
                "lines": [{"merchant": o.merchant, "label": o.label or o.ref, "total": str(o.total),
                           "detail": o.detail, "kind": o.kind.value,
                           "source": o.source, "page": RUN.seen.get(o.source),
                           "declined": dict(o.declined)}
                          for o in hold.option.offers],
                "refused": {k: v for o in hold.option.offers for k, v in o.declined.items()},
                "alternatives": [{"destination": o.destination, "total": str(o.total),
                                  "difference": str(o.total - hold.total) if o.total > hold.total
                                  else "-" + str(hold.total - o.total)}
                                 for o in hold.alternatives],
                "expires_in_sec": hold.expires_in_sec,
            }
            RUN.answered.clear()
            RUN.answer = None
        got = RUN.answered.wait(timeout=HOLD_TIMEOUT_SEC)
        with RUN.lock:
            RUN.hold = None
            RUN.status = "working"
            answer = RUN.answer
        if not got or answer is None:
            return Approval.no("timeout", "no answer before the hold expired")
        return answer


RUNTIME = ROOT / ".runtime.json"

# --------------------------------------------------------------- where the sites live
# The console used to read .runtime.json and talk to the cloud machine from the hackathon.
# Those machines expire, and when the one holding the sites went away every run died with a
# raw 404 from deep inside the adapter. So: use the deployed sites while they are actually
# answering, and otherwise start the same two sites locally, exactly as the test suite does.
_SITES: dict[str, str] = {}
_SITES_LOCK = threading.Lock()
_SITE_PROCS: list[subprocess.Popen] = []


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _answering(url: str, seconds: float = 4) -> bool:
    try:
        return requests.get(url + "/", timeout=seconds).status_code < 400
    except Exception:
        return False


def _start_local_sites() -> dict[str, str]:
    token = secrets.token_urlsafe(12)
    urls: dict[str, str] = {"admin_token": token, "where": "local"}
    for site in ("flights", "stays"):
        port = _free_port()
        env = {**os.environ, "SITE": site, "PORT": str(port), "HOST": "127.0.0.1",
               "ADMIN_TOKEN": token}
        _SITE_PROCS.append(subprocess.Popen([sys.executable, "sites.py"], cwd=ROOT, env=env,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        urls[site] = f"http://127.0.0.1:{port}"
    for _ in range(50):
        if all(_answering(urls[s], 2) for s in ("flights", "stays")):
            return urls
        time.sleep(0.5)
    raise RuntimeError("the test sites would not start on this machine")


@atexit.register
def _stop_local_sites() -> None:
    for p in _SITE_PROCS:
        p.terminate()


def _sites() -> dict[str, str]:
    """The two sites this run will read, started here if nothing is already serving them."""
    with _SITES_LOCK:
        if _SITES and _answering(_SITES["flights"], 2):
            return _SITES
        _SITES.clear()
        if RUNTIME.exists():
            rt = json.loads(RUNTIME.read_text())
            if rt.get("flights") and _answering(rt["flights"]):
                _SITES.update({**rt, "where": "deployed"})
                return _SITES
        _SITES.update(_start_local_sites())
        return _SITES


def _viewable(url: str, rt: dict) -> str:
    """smol moves browsers to a second host, so the page a person can open is not the one we fetched."""
    for site in ("flights", "stays"):
        api = rt.get(site, "")
        browser = rt.get(f"{site}_browser") or api
        if api and url.startswith(api):
            return browser + url[len(api):]
    return url


def _suppliers():
    rt = _sites()

    def saw(page: dict) -> None:
        html = page.pop("html", "")
        page = {**page, "view": _viewable(page["url"], rt), "at": round(time.time() - RUN.started_at, 2)}
        with RUN.lock:
            page["n"] = len(RUN.pages)
            RUN.pages.append(page)
            # Keep the page itself, not a link to it: these sites bounce a browser to a second
            # host that needs a cookie, so a fresh fetch from the console would show nothing.
            # Keep the whole run: a price must stay traceable to its page right up to the
            # moment it is approved, and the chosen page is rarely the most recent one.
            if len(RUN.html) < 400:
                RUN.html[page["n"]] = html
            RUN.seen[page["url"]] = page["n"]

    return (testworld.flights(rt["flights"], on_request=saw),
            testworld.stays(rt["stays"], on_request=saw))


def _clean_slate() -> None:
    """Start each demo with empty ledgers, so My trips shows this run and not the last five."""
    rt = _sites()
    for site in ("flights", "stays"):
        try:
            requests.post(f"{rt[site]}/reset", params={"scenario": "base"},
                          headers={"X-Admin-Token": rt["admin_token"]}, timeout=20)
        except Exception:
            pass


def _usage(call: dict) -> None:
    with RUN.lock:
        RUN.model_calls.append(call)


def _brain(kind: str):
    """Which judgement the run uses. The model is one option, never the only one."""
    if kind == "model":
        return ModelBrain(on_usage=_usage, fallback=QuoteEverything())
    if kind == "thrifty":
        return CheapestFew(n=4)
    return QuoteEverything()


def _work(brief: Brief, kind: str) -> None:
    try:
        _clean_slate()
        flights, stays = _suppliers()
        brain = _brain(kind)
        memory = Memory(ROOT / "loop" / ".memory.jsonl")
        budget = Budget(limits=Limits(max_steps=200, max_seconds=240, max_tokens=120_000,
                                      max_errors=3))
        with RUN.lock:
            RUN.brain_name = getattr(brain, "name", kind)
            RUN.budget = budget
        agent = Agent(flights, stays, brain, WebApprover(), LiveJournal(),
                      budget=budget, memory=memory)
        outcome = agent.run(brief, OWNER)
        with RUN.lock:
            RUN.outcome = {
                "destination": outcome.chosen.destination if outcome.chosen else "",
                "booked": [{"merchant": b.merchant, "ref": b.ref, "confirmation": b.confirmation,
                            "charged": str(b.charged),
                            "label": next((o.label for o in (outcome.chosen.offers if outcome.chosen else ())
                                           if o.merchant == b.merchant), b.ref),
                            "detail": next((o.detail for o in (outcome.chosen.offers if outcome.chosen else ())
                                            if o.merchant == b.merchant), ""),
                            "kind": next((o.kind.value for o in (outcome.chosen.offers if outcome.chosen else ())
                                          if o.merchant == b.merchant), "")}
                           for b in outcome.booked],
                "under_cap": str(brief.cap - outcome.spent),
                "spent": str(outcome.spent), "report": outcome.report,
                "stopped_because": outcome.stopped_because,
                "quoted": outcome.quoted, "compared": outcome.considered,
                "cut_short": outcome.cut_short,
                "succeeded": outcome.succeeded,
            }
            RUN.status = "booked" if outcome.succeeded else "nothing booked"
        card = _score(brief, outcome)
        with RUN.lock:
            RUN.scorecard = card
    except Exception as e:                       # the page must show a failure, never hang on one
        with RUN.lock:
            RUN.status = "error"
            RUN.outcome = {"booked": [], "spent": "$0.00", "report": "",
                           "stopped_because": f"{type(e).__name__}: {e}", "succeeded": False}


def _score(brief: Brief, outcome) -> dict:
    """Mark the run against the independent oracle, and say so plainly if it cannot be marked."""
    fixture = ROOT / "tests" / "fixtures" / "world-snapshot.json"
    try:
        card = score(Snapshot.load(fixture), brief, outcome)
    except Exception as e:
        return {"verdict": "cannot be scored against the recorded world", "correct": None,
                "detail": f"{type(e).__name__}: {e}", "expected": "", "actual": "", "regret": "-"}
    return {"verdict": card.verdict, "correct": card.correct, "expected": card.expected,
            "actual": card.actual, "regret": card.regret_text, "detail": card.detail}


MASCOT = {"idle": ("idle", "Ready when you are."),
          "working": ("browsing", "Reading the real checkout pages."),
          "waiting for you": ("asking", "I need your go-ahead to pay."),
          "booked": ("success", "Happy vacation, boss!"),
          "nothing booked": ("blocked", "I did not book anything. Here is why."),
          "error": ("fail", "Something went wrong.")}


@app.get("/api/cities")
def cities():
    """Where Loop can look. The page builds its own list from this, so adding a city is
    a change to the world and nothing else."""
    return jsonify({code: name for code, name in CITIES.items()})


@app.get("/api/mascot")
def mascot():
    """What Loop is feeling, for the 3D widget."""
    with RUN.lock:
        state, line = MASCOT.get(RUN.status, ("idle", ""))
        last = RUN.entries[-1] if RUN.entries else None
        hold = RUN.hold
    if hold:
        line = f"{hold['total']} all in. Approve?"
    elif last and last["kind"] == "quoted":
        state, line = "checking", f"Checking the real price of {last.get('ref', 'this one')}."
    elif last and last["kind"] == "booked":
        state, line = "paying", f"Paid {last.get('merchant', '')}."
    return jsonify(mascot={"state": state, "line": line})


@app.get("/api/page/<int:n>")
def page_html(n: int):
    """The exact HTML Loop read, served back so it can be looked at."""
    with RUN.lock:
        html = RUN.html.get(n)
    if html is None:
        return "<!doctype html><title>gone</title><body style='font:14px system-ui;padding:20px'>" \
               "That page is no longer held.</body>", 404
    # One Loop on screen, not two: these sites carry their own copy of the mascot for the older
    # demo, and a cookie bar nobody needs to read twice.
    safe = re.sub(r"<loop-mascot[^>]*>.*?</loop-mascot>"
                  r"|<script[^>]*loop-widget[^>]*>\s*</script>"
                  r"|<script\b(?:(?!</script>).)*loopbot(?:(?!</script>).)*</script>",
                  "", html, flags=re.S)
    safe = safe.replace("<head>", "<head><base target='_blank'><style>"
                                  "a{pointer-events:none}form{pointer-events:none}"
                                  ".cookie,#ck{display:none!important}</style>", 1)
    return safe, 200, {"Content-Type": "text/html; charset=utf-8"}


@app.get("/loop-widget.js")
def widget():
    return send_file(ROOT / "loop-widget.js", mimetype="application/javascript")


# --------------------------------------------------------------------------- http
@app.before_request
def _guard():
    if request.method == "POST" and request.path.startswith("/api/"):
        if not secrets.compare_digest(request.headers.get("X-Owner-Token", ""), OWNER_TOKEN):
            return jsonify(error="only this page may act as the owner"), 403


@app.get("/")
def page():
    html = (HERE / "console.html").read_text(encoding="utf-8")
    return html.replace("</head>", f'<meta name="owner-token" content="{OWNER_TOKEN}"></head>', 1)


@app.get("/api/state")
def state():
    return jsonify(RUN.snapshot())


@app.post("/api/run")
def start():
    if RUN.status in ("working", "waiting for you"):
        return jsonify(error="a run is already going"), 409
    body = request.get_json(force=True, silent=True) or {}
    cities = tuple(c for c in body.get("cities", list(CITIES)) if c in CITIES)
    if not cities:
        return jsonify(error="pick at least one city"), 400
    caps = {c: Money.of(str(v)) for c, v in (body.get("cityCaps") or {}).items()
            if c in cities and str(v).strip()}
    brief = Brief(origin="SFO", destinations=cities,
                  dates=DateRange(date(2027, 3, 12), date(2027, 3, 15)),
                  cap=Money.of(str(body.get("cap", 900))), city_caps=caps,
                  prefer=Preference(body.get("prefer", "cheapest")),
                  carry_on=bool(body.get("carry_on", True)),
                  private_room=bool(body.get("private_room", True)),
                  refundable_stay=bool(body.get("refundable", True)),
                  no_overnight_layover=bool(body.get("no_overnight", True)),
                  allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    RUN.reset()
    with RUN.lock:
        RUN.status = "working"
        RUN.started_at = time.time()
        RUN.brief_line = (f"SFO to {', '.join(cities)} - Mar 12-15 - cap {brief.cap}"
                          + (f" - per city {', '.join(f'{c} {v}' for c, v in caps.items())}" if caps else "")
                          + f" - by {brief.prefer.value}")
    kind = str(body.get("brain", "thrifty" if body.get("thrifty") else "everything"))
    threading.Thread(target=_work, args=(brief, kind), daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/answer")
def answer():
    body = request.get_json(force=True, silent=True) or {}
    with RUN.lock:
        if RUN.hold is None:
            return jsonify(error="nothing is waiting for an answer"), 409
        RUN.answer = (Approval.yes("owner") if body.get("approve") else Approval.no("owner"))
    RUN.answered.set()
    return jsonify(ok=True)


def main() -> None:
    print("Loop console on http://127.0.0.1:8900")
    app.run(host="127.0.0.1", port=8900, threaded=True)


if __name__ == "__main__":
    main()
