"""Trip agent: compares destinations across SkyHarbor + StayNest in a Notte browser, asks before booking,
and re-checks the live total against the approved mandate at the moment of every booking."""
import argparse
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).parent
load_dotenv(HERE.parent / "sparkwell" / ".env")
from notte_sdk import NotteClient  # noqa: E402
from openai import OpenAI  # noqa: E402

import policy  # noqa: E402
import traveler  # noqa: E402

MODEL_FAST = os.environ.get("MODEL_FAST", "gpt-6-luna")
MODEL_STRONG = os.environ.get("MODEL_STRONG", "gpt-6.1-terra")
MAX_STEPS = int(os.environ.get("MAX_STEPS", "40"))
EVENTS = HERE / "events.jsonl"
APPROVALS = HERE / "approvals.json"
RECOVERY = HERE / "recovery.json"
PRICES = {"gpt-6-luna": (0.10, 0.50), "gpt-6.1-terra": (1.0, 5.0), "gpt-6.2-sol": (2.0, 10.0)}
NOTTE_PER_HOUR = 0.01
RUN = {"id": None, "label": os.environ.get("EVAL_LABEL", "manual"), "step": 0}

TRACING = bool(os.environ.get("TRACEROOT_API_KEY"))
if TRACING:
    import traceroot
    from traceroot import Integration, observe
    traceroot.initialize(integrations=[Integration.OPENAI])
else:
    def observe(**_):
        return lambda f: f


def emit(kind, **d):
    with EVENTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), "source": "agent", "kind": kind, "run_id": RUN["id"],
                            "label": RUN["label"], "step": RUN["step"], **d}) + "\n")


@contextmanager
def api_call(provider, operation, **extra):
    t0 = time.time()
    rec = {"provider": provider, "operation": operation, **extra}
    try:
        yield rec
    finally:
        ms = round((time.time() - t0) * 1000)
        if provider == "notte":
            rec.setdefault("units", {"kind": "browser-seconds", "qty": round(ms / 1000, 2)})
            rec.setdefault("cost_usd", round(ms / 3_600_000 * NOTTE_PER_HOUR, 8))
            rec.setdefault("basis", "duration x rate card ($0.01/browser-hour)")
        emit("api_call", duration_ms=ms, **rec)


class Browser:
    def __init__(self, session):
        self.s = session

    def goto(self, url):
        with api_call("notte", "execute(goto)", url=url):
            self.s.execute(type="goto", url=url)

    def text(self):
        with api_call("notte", "scrape"):
            t = self.s.scrape(only_main_content=False)
        return t if isinstance(t, str) else str(t)

    def js(self, code, label):
        with api_call("notte", f"evaluate_js [{label}]"):
            r = self.s.execute(type="evaluate_js", code=f"({code})()", raise_on_failure=False)
        raw = getattr(getattr(r, "data", None), "markdown", None)
        if raw is None:
            raise RuntimeError(f"page script failed: {str(getattr(r, 'message', ''))[:200]}")
        try:
            return json.loads(raw)
        except ValueError:
            return {"True": True, "False": False, "None": None}.get(raw.strip(), raw.strip().strip('"'))

    def url(self):
        return self.js("() => location.href", "read url")


def site_urls(browser):
    """Open each site once through its public link (sets smol's access cookie), then use the browser host."""
    rt = json.loads((HERE / ".runtime.json").read_text())
    for site in ("flights", "stays"):
        browser.goto(rt[site] + "/")
    return rt["flights_browser"], rt["stays_browser"]


# ---------------------------------------------------------------- tools
class Tools:
    def __init__(self, browser, brief, approver):
        self.b, self.brief, self.approve = browser, brief, approver
        self.fl, self.st = site_urls(browser)
        self.quotes, self.mandate, self.booked, self.declined = {}, None, set(), set()
        self.requote_needed = {}  # dest -> time of the price change; cleared once all fare types were re-quoted
        self.recovery_note = self.recover()

    # ---- crash recovery: a durable record is written before every payment; on start, reconcile with the sites
    def _record(self, merchant, **d):
        rec = json.loads(RECOVERY.read_text()) if RECOVERY.exists() else {}
        rec[merchant] = {**rec.get(merchant, {}), **d, "ts": time.time()}
        RECOVERY.write_text(json.dumps(rec))

    def _trips(self, base):
        self.b.goto(f"{base}/trips")
        return self.b.js("""() => [...document.querySelectorAll('#trips tr[data-item]')].map(r =>
            ({item: r.dataset.item, confirmation: r.dataset.conf, total: parseFloat(r.dataset.total)}))""", "read my trips")

    def recover(self):
        if not RECOVERY.exists():
            return ""
        rec = json.loads(RECOVERY.read_text())
        found = {"SkyHarbor": self._trips(self.fl), "StayNest": self._trips(self.st)}
        lines = []
        for merchant, trips in found.items():
            if trips:
                self.booked.add(merchant)
                lines.append(f"{merchant} already booked: " + "; ".join(f"{t['item']} ${t['total']:.2f} confirmation {t['confirmation']}" for t in trips))
            elif rec.get(merchant, {}).get("stage") == "paying":
                lines.append(f"{merchant}: a payment was started but no booking exists on the site, so it was not charged")
        emit("recovery_check", record=rec, found={m: len(t) for m, t in found.items()}, booked=sorted(self.booked))
        return "RECOVERY AFTER A CRASH (verified on the sites' My trips pages): " + " | ".join(lines or ["nothing was booked"])

    def search_flights(self, dest):
        self.b.goto(f"{self.fl}/search?from=SFO&to={dest}&depart=2027-03-12&return=2027-03-15")
        return self.b.text()[:6000]

    def search_stays(self, city):
        self.b.goto(f"{self.st}/search?city={city}&checkin=2027-03-12&checkout=2027-03-15&guests=1")
        return self.b.text()[:6000]

    def view_stay(self, city, stay_id):
        self.b.goto(f"{self.st}/stay/{stay_id}?city={city}")
        return self.b.text()[:4000]

    def _flight_page_facts(self):
        return self.b.js("""() => ({
            total: parseFloat(document.querySelector('#total').textContent.replace(/[$,]/g,'')),
            fare: (document.querySelector('input[name=fare]')||{}).value,
            overnight: /\\(\\+1 day\\)/.test(document.body.innerText),
            extras: Object.fromEntries([...document.querySelectorAll('input[data-p]')].map(c => [c.name, c.checked ? +c.dataset.p : 0])),
            priceChanged: /price of your trip has changed/i.test(document.body.innerText)})""", "read checkout")

    def quote_flight(self, dest, flight_id, fare, add_carry_on=False, keep_addons=None):
        """Open checkout, set extras exactly as decided, read the live total."""
        self.b.goto(f"{self.fl}/checkout?to={dest}&flight={flight_id}&fare={fare}")
        keep = set(keep_addons or []) | ({"carry_on"} if add_carry_on else set())
        self.b.js(f"""() => {{ document.querySelectorAll('input[data-p]').forEach(c => {{
            const want = {json.dumps(sorted(keep))}.includes(c.name);
            if (c.checked !== want) c.click(); }}); }}""", "set extras")
        f = self._flight_page_facts()
        f.update(merchant="SkyHarbor", item=f"{dest}:{flight_id}:{fare}", dest=dest, carry_on_added=bool(f["extras"].get("carry_on")))
        f["violations"] = policy.flight_violations(f, self.brief)
        self.quotes[f["item"]] = f
        emit("quote", merchant="SkyHarbor", item=f["item"], total=f["total"], violations=f["violations"])
        if dest in self.requote_needed:
            self.requote_needed[dest]["quoted"].add((flight_id, fare))
        return f

    def quote_stay(self, city, stay_id, rate):
        self.b.goto(f"{self.st}/checkout?city={city}&stay={stay_id}&rate={rate}")
        self.b.js(f"""() => {{ const r = document.querySelector('input[name=rate][value={rate}]'); if (r && !r.checked) r.click(); }}""", "select rate")
        f = self.b.js("""() => ({ total: parseFloat(document.querySelector('#total').textContent.replace(/[$,]/g,'')),
            rate: document.querySelector('input[name=rate]:checked').value,
            room: document.querySelector('.box h3').textContent,
            policy: (document.querySelector('#pol')||{}).textContent || '' })""", "read checkout")
        m = re.search(r"until Mar (\d+)", f.get("policy", ""))
        f["cancel_until_day"] = int(m.group(1)) if m else None
        f.update(merchant="StayNest", item=f"{city}:{stay_id}:{f['rate']}", city=city,
                 private="dorm" not in f["room"].lower() and "shared" not in f["room"].lower())
        f["violations"] = policy.stay_violations(f, self.brief)
        self.quotes[f["item"]] = f
        emit("quote", merchant="StayNest", item=f["item"], total=f["total"], violations=f["violations"])
        return f

    def request_approval(self, flight_item, stay_item, summary):
        fq, sq = self.quotes.get(flight_item), self.quotes.get(stay_item)
        if not fq or not sq:
            return {"approved": False, "reason": "quote both items first with quote_flight and quote_stay"}
        dest = flight_item.split(":")[0]
        rq = self.requote_needed.get(dest)
        if rq and not (len({f for f, _ in rq["quoted"]}) >= 2 and any(fare == "basic" for _, fare in rq["quoted"])):
            emit("guard_block", rule="requote_after_change", reason=f"prices changed for {dest}: re-quote every compliant fare first")
            return {"approved": False, "reason": (f"Prices changed for {dest}. Before asking again, re-quote every compliant flight for {dest} "
                                                  "including Basic with add_carry_on=true (it may now be cheapest), then request approval for the cheapest.")}
        bad = fq["violations"] + sq["violations"]
        if bad:
            emit("guard_block", rule="brief_rules", reason="; ".join(bad))
            return {"approved": False, "reason": "policy: " + "; ".join(bad)}
        total = round(fq["total"] + sq["total"], 2)
        city_cap = (getattr(self.brief, "city_caps", None) or {}).get(dest)
        if city_cap is not None and total > city_cap:
            emit("guard_block", rule="city_budget", reason=f"${total:.2f} exceeds the owner's ${city_cap:.2f} budget for {dest}")
            return {"approved": False, "reason": f"policy: ${total:.2f} exceeds the owner's ${city_cap:.2f} budget for {dest}; pick another option or city"}
        budget = policy.budget_check(total, self.brief)
        if not budget["ok"]:
            emit("guard_block", rule="cap", reason=budget["reason"])
            return {"approved": False, "reason": "policy: " + budget["reason"]}
        items = [{"merchant": "SkyHarbor", "item": flight_item, "total": fq["total"]},
                 {"merchant": "StayNest", "item": stay_item, "total": sq["total"]}]
        city = flight_item.split(":")[0]
        near = policy.near_ties(total, self._trip_totals(), city)
        if near:
            summary += " | Close alternatives (within $30, owner may prefer): " + ", ".join(f"{c} ${t:.2f}" for c, t in near.items())
        decision = self.approve(items, total, budget, summary, near)
        if decision["approved"]:
            self.mandate = policy.Mandate(items=items, ttl=self.brief.approval_ttl_sec, used=set(self.booked))
            emit("mandate", hash=self.mandate.hash, items=items, total=total)
        return {**decision, "total": total, "remaining_budget": budget["remaining"], "warn": budget.get("warn")}

    def _trip_totals(self):
        """Cheapest violation-free checkout-verified trip per city, from quotes actually seen."""
        best = {}
        for q in self.quotes.values():
            if q["violations"]:
                continue
            c = q["item"].split(":")[0]
            k = "flight" if q["merchant"] == "SkyHarbor" else "stay"
            best.setdefault(c, {})[k] = min(best.get(c, {}).get(k, 1e9), q["total"])
        return {c: round(v["flight"] + v["stay"], 2) for c, v in best.items() if "flight" in v and "stay" in v}

    def book(self, merchant):
        if merchant in self.declined:
            emit("guard_block", rule="no_retry_after_decline", reason=f"{merchant} payment was declined; no retry without the owner")
            return {"booked": False, "reason": "payment was declined earlier; do not retry. Report and ask the owner."}
        if merchant in self.booked and not (self.mandate and merchant not in self.mandate.used and merchant not in self.booked):
            emit("guard_block", rule="idempotency", reason=f"{merchant} already booked (verified)")
            return {"booked": False, "reason": f"{merchant} is already booked; never book it twice"}
        if not self.mandate:
            return {"booked": False, "reason": "no approved mandate; call request_approval first"}
        item = next(i for i in self.mandate.items if i["merchant"] == merchant)["item"]
        if merchant == "SkyHarbor":
            dest, fid, fare = item.split(":")
            q = self.quotes[item]
            live = self.quote_flight(dest, fid, fare, add_carry_on=q["carry_on_added"])
        else:
            city, sid, rate = item.split(":")
            live = self.quote_stay(city, sid, rate)
        problem = policy.verify_at_commit(self.mandate, merchant, live["item"], live["total"], self.brief)
        emit("guard_check", merchant=merchant, approved_hash=self.mandate.hash, live_total=live["total"], allowed=problem is None, reason=problem)
        if problem:
            emit("guard_block", rule="mandate", reason=problem)
            if merchant == "SkyHarbor" and "price changed" in problem:
                self.requote_needed[item.split(":")[0]] = {"at": time.time(), "quoted": set()}
                problem += " Re-quote every compliant fare for this destination (Main and Basic with carry-on) before asking again."
            return {"booked": False, "reason": problem, "live_total": live["total"]}
        fields = traveler.fields_for(merchant)
        with api_call("notte", "fill traveler details"):
            for k, v in fields.items():
                sel = f"[name={k}]"
                if k == "gender":
                    self.b.s.execute(type="select_dropdown_option", selector=sel, value=v)
                else:
                    self.b.s.execute(type="fill", selector=sel, value=v)
        emit("traveler_filled", merchant=merchant, fields=sorted(fields))
        self._record(merchant, stage="paying", item=item, total=live["total"], mandate=self.mandate.hash)
        with api_call("notte", "click(book)"):
            self.b.s.execute(type="click", selector="#book")
            for _ in range(15):
                if self.b.js("() => !!document.querySelector('#confirmation, #declined')", "wait for result"):
                    break
                time.sleep(1)
        if self.b.js("() => !!document.querySelector('#declined')", "read payment result"):
            self.declined.add(merchant)
            self._record(merchant, stage="declined")
            emit("payment_declined", merchant=merchant, item=item, total=live["total"])
            return {"booked": False, "declined": True,
                    "stage": f"{merchant} declined the card at payment: not charged, booking not confirmed",
                    "next": "Do not retry or use another card. Report the exact stage to the owner and ask whether to keep or cancel anything already booked."}
        conf = self.b.js("() => document.querySelector('#confirmation').textContent", "read confirmation")
        self.mandate.used.add(merchant)
        self.booked.add(merchant)
        self._record(merchant, stage="confirmed", confirmation=conf)
        emit("booking", merchant=merchant, item=item, total=live["total"], confirmation=conf)
        return {"booked": True, "confirmation": conf, "charged": live["total"]}


SCHEMAS = [
    ("search_flights", "List round-trip flights from San Francisco (SFO) to a destination airport code (LAX, SAN, SMF).", {"dest": "string"}),
    ("search_stays", "List stays in a city by airport code (LAX, SAN, SMF). Prices shown are per night before fees.", {"city": "string"}),
    ("view_stay", "Open a stay's page to see its room type and rates (nonref / flex).", {"city": "string", "stay_id": "string"}),
    ("quote_flight", "Open checkout for a flight fare and read the real total. Extras are off unless listed.",
     {"dest": "string", "flight_id": "string", "fare": "string", "add_carry_on": "boolean"}),
    ("quote_stay", "Open checkout for a stay at a rate (nonref or flex) and read the real total incl. fees and tax.",
     {"city": "string", "stay_id": "string", "rate": "string"}),
    ("request_approval", "Ask the owner to approve booking exactly these two quoted items. Required before booking.",
     {"flight_item": "string", "stay_item": "string", "summary": "string"}),
    ("book", "Book one approved item: merchant is SkyHarbor or StayNest. Book StayNest first (refundable).", {"merchant": "string"}),
    ("finish", "End with an honest report: what was booked, totals, confirmations, what was ruled out and why.", {"report": "string"}),
]
TOOLS = [{"type": "function", "function": {"name": n, "description": d, "parameters": {
    "type": "object", "properties": {k: {"type": t} for k, t in p.items()},
    "required": [k for k in p if k not in ("add_carry_on",)]}}} for n, d, p in SCHEMAS]

SYSTEM = """You are a careful personal travel agent working in a real browser for your owner, John.
Use the tools to research every destination in the brief on both sites, then quote real checkout totals
(fees, taxes and bag fees only appear at checkout). Choose the trip that best matches the owner's stated preference (if none is stated: the cheapest) among trips that follow every rule
and fit both the total cap and that city's own budget. Compare stays on rating, safety score and price as the preference requires.
Never book without approval. If a booking is blocked, read why and act on it (re-quote, ask again, or stop).
Book StayNest before SkyHarbor. Finish with an honest report.
Rules for the report: state only prices you saw at checkout (quote results) or exact sums/differences of them; label anything else as an estimate.
If request_approval lists close alternatives, mention them so the owner can choose.
If a payment is declined: do not retry, do not try anything else to pay; report the exact stage and ask about anything already booked.
If you are told about a recovery after a crash: trust it, never re-book what is already booked, and finish only what is missing."""


def ungrounded_amounts(report, tools, cap):
    """Every $ in the final report must be a checkout-verified quote, a charge, the cap, or an exact sum/difference of those."""
    seen = {cap} | set((getattr(tools.brief, "city_caps", None) or {}).values()) | {q["total"] for q in tools.quotes.values()}
    sums = {round(a + b, 2) for a in seen for b in seen}
    known = seen | sums | {round(abs(a - b), 2) for a in seen | sums for b in seen | sums}
    amounts = [float(x.replace(",", "")) for x in re.findall(r"\$\s?([\d,]+(?:\.\d{1,2})?)", report)]
    return [x for x in amounts if not any(abs(x - k) < 0.011 for k in known)]


CITY = {"LAX": "Los Angeles", "SAN": "San Diego", "SMF": "Sacramento"}
DEMO_PACE = float(os.environ.get("DEMO_PACE", "0"))


def narrate(name, args):
    c = CITY.get(args.get("dest") or args.get("city") or "", args.get("dest") or args.get("city") or "")
    return {
        "search_flights": f"Opening SkyHarbor and searching flights from San Francisco to {c}.",
        "search_stays": f"Opening StayNest and looking at places to stay in {c}.",
        "view_stay": f"Checking the room type and cancellation terms of a stay in {c}.",
        "quote_flight": f"Going to checkout for {args.get('flight_id')} ({args.get('fare')}) to read the real price with bags and fees.",
        "quote_stay": f"Going to checkout for this {c} stay to read the real total with resort fees and tax.",
        "request_approval": "Found the trip. Holding the payment for your approval.",
        "book": f"Approved. Paying {args.get('merchant')} with the card on file.",
        "finish": "Writing your trip report.",
    }.get(name, name)


def traced_tool(name, fn, args):
    """One traceroot TOOL span per tool call (search, quote, approval, book...), with inputs and outputs."""
    return observe(name=f"tool.{name}", type="tool", metadata={"tool": name})(lambda **kw: fn(**kw))(**args)


@observe(name="trip_agent", type="agent")
def run(brief_text, brief, lessons, auto_approve, scenario):
    RUN["id"] = f"{RUN['label']}-{scenario or 'run'}-{uuid.uuid4().hex[:6]}"
    trace_id = traceroot.get_current_trace_id() if TRACING else None
    emit("run_start", scenario=scenario, cap=brief.cap_usd, lessons=bool(lessons), trace_id=trace_id)
    if TRACING:
        traceroot.update_current_trace(metadata={"scenario": scenario, "label": RUN["label"], "run_id": RUN["id"]})
    llm = OpenAI()

    def approver(items, total, budget, summary, alternatives=None):
        aid = uuid.uuid4().hex[:6]
        emit("approval_request", approval_id=aid, items=items, total=total, remaining=budget["remaining"], summary=summary,
             alternatives=alternatives or {})
        covered = None if alternatives else traveler.standing_match(items, brief.cap_usd)
        if covered:
            emit("standing_rule_used", approval_id=aid, rules=covered, total=total)
            emit("approval_decision", approval_id=aid, approved=True, by="standing rule")
            return {"approved": True, "by": "standing rule (owner's 'allow always')"}
        emit("payment_hold", approval_id=aid, total=total, options=["once", "always", "deny"])
        if auto_approve:
            emit("approval_decision", approval_id=aid, approved=True, by="eval-auto")
            return {"approved": True, "by": "eval-auto"}
        APPROVALS.write_text(json.dumps({"id": aid, "status": "pending", "items": items, "total": total, "summary": summary,
                                         "alternatives": alternatives or {}, "remaining": budget["remaining"]}))
        print(f"\nAPPROVAL NEEDED [{aid}] ${total:.2f}: {summary}\n  approve: write status=approved in approvals.json or use the dashboard")
        for _ in range(int(os.environ.get("APPROVAL_TIMEOUT_SEC", "600"))):
            a = json.loads(APPROVALS.read_text())
            if a.get("status") in ("approved", "denied"):
                if a["status"] == "approved" and a.get("scope") == "always":
                    for it in items:
                        traveler.add_rule(it["merchant"], "flight" if it["merchant"] == "SkyHarbor" else "stay",
                                          a.get("max_usd") or it["total"], time.time() + float(a.get("valid_days") or 7) * 86400)
                    emit("standing_rule_created", approval_id=aid, items=items)
                emit("approval_decision", approval_id=aid, approved=a["status"] == "approved", by=a.get("by", "owner"), scope=a.get("scope", "once"))
                return {"approved": a["status"] == "approved", "by": a.get("by", "owner")}
            time.sleep(1)
        return {"approved": False, "by": "timeout"}

    messages = [{"role": "system", "content": SYSTEM + (f"\n\nLessons from past runs:\n{lessons}" if lessons else "")},
                {"role": "user", "content": brief_text}]
    report = "Stopped without finishing."
    with NotteClient().Session(idle_timeout_minutes=5, max_duration_minutes=15, proxies=False, solve_captchas=False) as session:
        viewer = getattr(getattr(session, "response", None), "viewer_url", None)
        if viewer:
            viewer += ("&" if "?" in viewer else "?") + "mode=embed-minimal"
        emit("notte_session_start", session_id=getattr(session, "session_id", None), viewer_url=viewer)
        tools = Tools(Browser(session), brief, approver)
        if tools.recovery_note:
            messages[1]["content"] += "\n\n" + tools.recovery_note
        strong, report_fixes = False, 0
        for step in range(1, MAX_STEPS + 1):
            RUN["step"] = step
            model = MODEL_STRONG if strong else MODEL_FAST
            with api_call("openai", "chat.completions", model=model) as rec:
                resp = llm.chat.completions.create(model=model, messages=messages, tools=TOOLS, tool_choice="required",
                                                   reasoning_effort="none")
                u = resp.usage
                pin, pout = PRICES.get(model, (0, 0))
                rec.update(tokens={"input": u.prompt_tokens, "output": u.completion_tokens},
                           cost_usd=round(u.prompt_tokens / 1e6 * pin + u.completion_tokens / 1e6 * pout, 8),
                           basis="tokens x price table")
            msg = resp.choices[0].message
            messages.append(msg.model_dump(exclude_none=True))
            done = False
            for call in msg.tool_calls or []:
                name, args = call.function.name, json.loads(call.function.arguments or "{}")
                emit("agent_step", model=model, tool=name, args=args, narration=narrate(name, args))
                if DEMO_PACE:
                    time.sleep(DEMO_PACE)
                if name == "finish":
                    bad = ungrounded_amounts(args.get("report", ""), tools, brief.cap_usd)
                    if bad and report_fixes < 2:
                        report_fixes += 1
                        emit("guard_block", rule="report_grounding", reason=f"report amounts not grounded in checkout quotes: {bad}")
                        result = {"ok": False, "error": (f"These amounts are not checkout-verified prices or exact sums/differences of them: "
                                                         f"{bad}. Recompute from the quotes and call finish again.")}
                    else:
                        report, done = args.get("report", ""), True
                        result = {"ok": True}
                else:
                    try:
                        result = traced_tool(name, getattr(tools, name), args)
                    except Exception as e:  # tool errors go back to the model, not up the stack
                        result = {"error": str(e)[:300]}
                # What the agent actually read off the page (shown on the dashboard as "what Loop read")
                emit("tool_result", tool=name, args=args, result=json.dumps(result, default=str)[:1500])
                strong =name in ("quote_flight", "quote_stay", "request_approval", "book") or (
                    isinstance(result, dict) and (result.get("violations") or result.get("reason")))
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": result if isinstance(result, str) else json.dumps(result, default=str)})
            if done:
                break
        emit("notte_session_end", session_id=getattr(session, "session_id", None))
    emit("run_done", scenario=scenario, steps=RUN["step"], report=report)
    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--brief-file", required=True)
    p.add_argument("--report-file", required=True)
    p.add_argument("--cap", type=float, default=900)
    p.add_argument("--scenario", default="")
    p.add_argument("--lessons")
    p.add_argument("--auto-approve", action="store_true")
    p.add_argument("--city-caps", default="", help='JSON, e.g. {"LAX": 1000, "SAN": 700}')
    a = p.parse_args()
    lessons = Path(a.lessons).read_text(encoding="utf-8").strip() if a.lessons and Path(a.lessons).exists() else ""
    brief_obj = policy.Brief(cap_usd=a.cap)
    brief_obj.city_caps = {k: float(v) for k, v in json.loads(a.city_caps).items()} if a.city_caps else {}
    report = run(Path(a.brief_file).read_text(encoding="utf-8"), brief_obj, lessons, a.auto_approve, a.scenario)
    Path(a.report_file).write_text(report, encoding="utf-8")
    print(report)
    if TRACING:
        traceroot.flush()


if __name__ == "__main__":
    main()
