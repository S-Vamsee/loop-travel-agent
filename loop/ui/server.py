"""A live screen for one run: what Loop is doing, and why it ruled everything else out.

    python -m loop.ui.server          then open http://127.0.0.1:8900

Deliberately separate from the old dashboard on 8787, which still drives the old agent.
Both can run at once until this one has earned the swap.

The agent runs in a worker thread and blocks at the hold until someone answers on the page,
so the approval on screen is the real one: the thread is genuinely waiting for it.
"""
from __future__ import annotations

import json
import pathlib
import secrets
import threading
import time
from datetime import date
from typing import Any, Optional

from flask import Flask, jsonify, request

from ..adapters import testworld
from ..adapters.thinking import CheapestFew, QuoteEverything
from ..agent.runner import Agent
from ..core.money import Money
from ..core.traveller import Traveller
from ..core.trip import Brief, DateRange, Preference
from ..ports.approval import Approval, Hold
from ..ports.journal import Journal

HERE = pathlib.Path(__file__).parent
ROOT = HERE.parent.parent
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
        self.started_at = 0.0
        self.brief_line = ""

    def snapshot(self) -> dict:
        with self.lock:
            return {"status": self.status, "brief": self.brief_line,
                    "elapsed": round(time.time() - self.started_at, 1) if self.started_at else 0,
                    "entries": list(self.entries), "hold": self.hold, "outcome": self.outcome}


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
                "destination": hold.option.destination, "lines": list(hold.lines),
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


def _suppliers():
    runtime = ROOT / ".runtime.json"
    if not runtime.exists():
        raise RuntimeError("no .runtime.json: deploy the test sites first (python deploy.py)")
    rt = json.loads(runtime.read_text())
    return testworld.flights(rt["flights"]), testworld.stays(rt["stays"])


def _work(brief: Brief, thrifty: bool) -> None:
    try:
        flights, stays = _suppliers()
        brain = CheapestFew(n=4) if thrifty else QuoteEverything()
        agent = Agent(flights, stays, brain, WebApprover(), LiveJournal())
        outcome = agent.run(brief, OWNER)
        with RUN.lock:
            RUN.outcome = {
                "booked": [{"merchant": b.merchant, "ref": b.ref, "confirmation": b.confirmation,
                            "charged": str(b.charged)} for b in outcome.booked],
                "spent": str(outcome.spent), "report": outcome.report,
                "stopped_because": outcome.stopped_because,
                "quoted": outcome.quoted, "compared": outcome.considered,
                "succeeded": outcome.succeeded,
            }
            RUN.status = "booked" if outcome.succeeded else "nothing booked"
    except Exception as e:                       # the page must show a failure, never hang on one
        with RUN.lock:
            RUN.status = "error"
            RUN.outcome = {"booked": [], "spent": "$0.00", "report": "",
                           "stopped_because": f"{type(e).__name__}: {e}", "succeeded": False}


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
    cities = tuple(c for c in body.get("cities", ["LAX", "SAN", "SMF"]) if c in ("LAX", "SAN", "SMF"))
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
    threading.Thread(target=_work, args=(brief, bool(body.get("thrifty"))), daemon=True).start()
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
