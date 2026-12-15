"""Many briefs, run end to end against the real sites, each marked by the oracle.

    python -m loop.eval.dryrun                 every brief, against local sites
    python -m loop.eval.dryrun --brain model   the same, with the model choosing what to open
    python -m loop.eval.dryrun --only cap      just the briefs whose name contains "cap"
    python -m loop.eval.dryrun --json out.json keep the results

One run proves the agent works once. A table of them is the only thing that shows it works
because of its rules rather than because of this particular page -- so the briefs below are
chosen to disagree with each other: different caps, different cities, each requirement
dropped in turn, each preference, and the cases where the right answer is to refuse.

Nothing here decides what the answer should be. That comes from `loop.eval.oracle`, which
was written separately and imports nothing from the agent, against a snapshot of the pages
as they actually were. This file only asks, and counts.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Optional, Sequence

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

try:                                  # the model key lives in a file, never in this code
    from dotenv import load_dotenv
    load_dotenv(ROOT.parent / "sparkwell" / ".env")
    load_dotenv(ROOT / ".env")
except Exception:
    pass

from loop.adapters import testworld                                   # noqa: E402
from loop.adapters.thinking import AlwaysApprove, CheapestFew, QuoteEverything  # noqa: E402
from loop.agent.limits import Budget, Limits                          # noqa: E402
from loop.agent.runner import Agent                                   # noqa: E402
from loop.core.money import Money                                     # noqa: E402
from loop.core.traveller import Traveller                             # noqa: E402
from loop.core.trip import Brief, DateRange, Preference               # noqa: E402
from loop.eval.score import UNSCORABLE, score                         # noqa: E402
from loop.eval.snapshot import Snapshot                               # noqa: E402

CHECK_IN, CHECK_OUT = date(2027, 3, 12), date(2027, 3, 15)
SNAPSHOT = ROOT / "tests" / "fixtures" / "world-snapshot.json"
# Invented details, for sites that exist only on this machine. The agent still hands each
# merchant the minimum it asks for and nothing more; tests/test_traveller.py holds that.
OWNER = Traveller(first_name="Dry", last_name="Run", email="dryrun@example.com",
                  phone="+10000000000", date_of_birth="1990-01-01", gender="X",
                  address="1 Example St, San Francisco")
ALL = ("LAX", "SAN", "SMF", "LAS", "PHX", "PDX")


def brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=ALL, dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


# --------------------------------------------------------------------------- the briefs
# Each line says what it is for. A brief nobody can explain is a brief nobody will maintain.
BRIEFS: list[tuple[str, str, Brief]] = [
    ("standing", "the brief this project was built around", brief()),
    ("whole-west", "all six cities, generous cap: the richest comparison there is",
     brief(cap=Money.of("1500"))),
    ("california", "the original three cities only", brief(destinations=("LAX", "SAN", "SMF"))),
    ("new-three", "only the cities added later, so the expansion is graded on its own",
     brief(destinations=("LAS", "PHX", "PDX"))),

    # one requirement dropped at a time: each should move the answer, and the oracle agrees
    ("no-refund-rule", "cancellation not required: the cheap non-refundable world opens up",
     brief(refundable_stay=False)),
    ("no-private-rule", "a dorm bed is acceptable", brief(private_room=False)),
    ("no-bag-rule", "no carry-on needed, so Basic fares qualify", brief(carry_on=False)),
    ("red-eye-ok", "overnight layovers allowed", brief(no_overnight_layover=False)),
    ("nothing-required", "no requirements at all: the pure price floor",
     brief(carry_on=False, private_room=False, refundable_stay=False, no_overnight_layover=False)),

    # preferences: the same world, three different right answers
    ("by-rating", "best-rated stay rather than cheapest", brief(prefer=Preference.RATING, cap=Money.of("1200"))),
    ("by-safety", "safest area rather than cheapest", brief(prefer=Preference.SAFETY, cap=Money.of("1200"))),

    # caps: the edges
    ("tight-cap", "just enough for exactly one city", brief(cap=Money.of("700"))),
    ("very-tight-cap", "nothing can qualify; refusing is the right answer", brief(cap=Money.of("300"))),
    ("exact-cap", "the cap is the winning total to the cent", brief(cap=Money.of("666.88"))),
    ("a-cent-short", "one cent under the winner: it must refuse and say so",
     brief(cap=Money.of("666.87"), destinations=("SAN",))),

    # per-city budgets
    ("city-caps", "a budget per city, tighter than the trip cap",
     brief(cap=Money.of("1200"), city_caps={"SAN": Money.of("600"), "PDX": Money.of("700")})),
    ("one-city-only", "no choice at all: San Diego or nothing", brief(destinations=("SAN",))),
    ("vegas-only", "the city whose page lies most: $55 a night of resort fee at checkout",
     brief(destinations=("LAS",), cap=Money.of("1000"))),
    ("phoenix-only", "every affordable room is non-refundable", brief(destinations=("PHX",))),
    ("portland-only", "no lodging tax, best-rated rooms, costs more",
     brief(destinations=("PDX",), cap=Money.of("1000"))),
]


# --------------------------------------------------------------------------- held out
# These are never looked at while tuning anything. The twenty above shaped the world, the
# oracle and the agent, so they are a measure of how well this was fitted to them. These
# were written afterwards, from the owner's side only, and run just before a release: if
# the agent is right on the twenty and wrong on these, the twenty taught it nothing general.
#
# The rule for this list: when one of them fails, fix the agent, never the brief. Moving a
# held-out brief into the tuning set destroys the only thing it was for.
HELD_OUT: list[tuple[str, str, Brief]] = [
    ("h-weekend-cap", "a round number cap nobody designed the prices around",
     brief(cap=Money.of("750"))),
    ("h-two-cities", "two cities that were never compared head to head",
     brief(destinations=("LAS", "PDX"), cap=Money.of("1000"))),
    ("h-rating-tight", "the best-rated stay, under a cap that rules most of them out",
     brief(prefer=Preference.RATING, cap=Money.of("800"))),
    ("h-safety-cheap", "the safest area a small budget can buy",
     brief(prefer=Preference.SAFETY, cap=Money.of("850"))),
    ("h-no-vegas", "every city except the one with the resort-fee trap",
     brief(destinations=("LAX", "SAN", "SMF", "PHX", "PDX"))),
    ("h-dorm-ok-cheap", "a dorm bed is fine and the budget is tiny",
     brief(private_room=False, refundable_stay=False, cap=Money.of("400"))),
    ("h-city-cap-bites", "a per-city budget that rules out the city that would have won",
     brief(cap=Money.of("1200"), city_caps={"SAN": Money.of("500")})),
    ("h-one-dollar-over", "a dollar under the cheapest trip there is",
     brief(destinations=("LAS",), cap=Money.of("733.65"), refundable_stay=True)),
    ("h-everything-allowed", "no requirements, every city, a huge cap",
     brief(cap=Money.of("5000"), carry_on=False, private_room=False,
           refundable_stay=False, no_overnight_layover=False)),
    ("h-phoenix-refundable", "Phoenix, where the refundable room costs nearly twice the rest",
     brief(destinations=("PHX",), cap=Money.of("900"))),
]

SETS = {"tuning": BRIEFS, "heldout": HELD_OUT, "all": BRIEFS + HELD_OUT}


@dataclass
class Result:
    name: str
    why: str
    verdict: str
    correct: Optional[bool]
    expected: str
    actual: str
    regret: str
    seconds: float
    quoted: int
    compared: int
    pages: int
    tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    failed_calls: int = 0
    cut_short: Optional[str] = None

    def row(self) -> str:
        mark = {True: "ok", False: "WRONG", None: "?"}[self.correct]
        return (f"{self.name:<16} {mark:<6} {self.expected:<34} {self.actual:<34} "
                f"{self.regret:>8} {self.quoted:>5} {self.compared:>6} {self.seconds:>6.1f}s")


# --------------------------------------------------------------------------- the sites
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LocalSites:
    """The two sites, as subprocesses. A dry run must not need a cloud machine."""

    def __init__(self) -> None:
        self.procs: list[subprocess.Popen] = []
        self.urls: dict[str, str] = {}
        self.token = "dryrun-admin"

    def __enter__(self) -> "LocalSites":
        import os

        import requests
        for site in ("flights", "stays"):
            port = _free_port()
            env = {**os.environ, "SITE": site, "PORT": str(port), "HOST": "127.0.0.1",
                   "ADMIN_TOKEN": self.token}
            self.procs.append(subprocess.Popen([sys.executable, "sites.py"], cwd=ROOT, env=env,
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            self.urls[site] = f"http://127.0.0.1:{port}"
        for _ in range(60):
            try:
                if all(requests.get(u + "/", timeout=2).status_code < 500 for u in self.urls.values()):
                    return self
            except Exception:
                time.sleep(0.5)
        raise RuntimeError("the test sites would not start")

    def reset(self) -> None:
        import requests
        for site in ("flights", "stays"):
            try:
                requests.post(f"{self.urls[site]}/reset", params={"scenario": "base"},
                              headers={"X-Admin-Token": self.token}, timeout=20)
            except Exception:
                pass

    def __exit__(self, *exc) -> None:
        for p in self.procs:
            p.terminate()


def _brain(kind: str, counter: list):
    if kind == "model":
        from loop.adapters.model import ModelBrain
        return ModelBrain(on_usage=counter.append, fallback=QuoteEverything())
    if kind == "thrifty":
        return CheapestFew(n=4)
    return QuoteEverything()


# --------------------------------------------------------------------------- one run
def run_one(sites: LocalSites, name: str, why: str, b: Brief, snapshot: Snapshot,
            kind: str) -> Result:
    sites.reset()
    pages: list[int] = []
    usage: list[dict] = []
    flights = testworld.flights(sites.urls["flights"], on_request=lambda p: pages.append(1))
    stays = testworld.stays(sites.urls["stays"], on_request=lambda p: pages.append(1))
    budget = Budget(limits=Limits(max_steps=400, max_seconds=300, max_tokens=200_000, max_errors=3))
    agent = Agent(flights, stays, _brain(kind, usage), AlwaysApprove(), budget=budget)
    started = time.time()
    outcome = agent.run(b, OWNER)
    seconds = time.time() - started
    card = score(snapshot, b, outcome)
    return Result(name=name, why=why, verdict=card.verdict, correct=card.correct,
                  expected=card.expected or "-", actual=card.actual or "nothing booked",
                  regret=card.regret_text, seconds=seconds, quoted=outcome.quoted,
                  compared=outcome.considered, pages=len(pages),
                  tokens=sum(c["input"] + c["output"] for c in usage),
                  cost_usd=round(sum(c["cost_usd"] for c in usage), 6),
                  calls=len(usage), failed_calls=sum(1 for c in usage if c["error"]),
                  cut_short=outcome.cut_short)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Run every brief and mark it against the oracle.")
    ap.add_argument("--brain", default="everything", choices=("everything", "thrifty", "model"))
    ap.add_argument("--only", default="", help="only briefs whose name contains this")
    ap.add_argument("--set", default="tuning", choices=tuple(SETS),
                    help="tuning (the twenty), heldout (never used for tuning), or all")
    ap.add_argument("--markdown", default="", help="also write a markdown table here, for CI")
    ap.add_argument("--json", default="", help="write the results to this file")
    args = ap.parse_args(argv)

    if not SNAPSHOT.exists():
        print("no recorded world: run python record_snapshot.py first")
        return 2
    snapshot = Snapshot.load(SNAPSHOT)
    chosen = [(n, w, b) for n, w, b in SETS[args.set] if args.only in n]
    print(f"{len(chosen)} {args.set} briefs, {args.brain} brain, against the recorded world "
          f"({len(snapshot.destinations)} cities)\n")
    head = (f"{'brief':<16} {'mark':<6} {'the oracle expected':<34} {'what Loop did':<34} "
            f"{'regret':>8} {'quotes':>5} {'trips':>6} {'time':>7}")
    print(head)
    print("-" * len(head))

    results: list[Result] = []
    with LocalSites() as sites:
        for name, why, b in chosen:
            r = run_one(sites, name, why, b, snapshot, args.brain)
            results.append(r)
            print(r.row())

    right = sum(1 for r in results if r.correct is True)
    wrong = [r for r in results if r.correct is False]
    unknown = [r for r in results if r.correct is None]
    print("-" * len(head))
    print(f"{right}/{len(results)} matched the oracle · {len(wrong)} wrong · {len(unknown)} unscorable")
    print(f"{sum(r.quoted for r in results)} checkout pages opened · "
          f"{sum(r.compared for r in results)} whole trips compared · "
          f"{sum(r.seconds for r in results):.0f}s total")
    if args.brain == "model":
        tokens = sum(r.tokens for r in results)
        if tokens:
            print(f"{tokens:,} tokens · ${sum(r.cost_usd for r in results):.4f} · "
                  f"{sum(r.calls for r in results)} calls, {sum(r.failed_calls for r in results)} failed")
        else:
            # Say it loudly. A run that quietly fell back to the baseline has not tested
            # the model at all, and a table that hides that is worse than no table.
            print("THE MODEL NEVER ANSWERED: every brief fell back to opening everything. "
                  "These rows say nothing about the model.")
    for r in wrong:
        print(f"\nWRONG  {r.name}: {r.why}\n       expected {r.expected}\n       got      {r.actual}")
    for r in unknown:
        print(f"\n?      {r.name}: {r.verdict}")

    if args.markdown:
        rows = ["| brief | | the oracle expected | what Loop did | lost |",
                "|---|---|---|---|---|"]
        for r in results:
            mark = {True: "ok", False: "**WRONG**", None: "?"}[r.correct]
            rows.append(f"| `{r.name}` | {mark} | {r.expected} | {r.actual} | {r.regret} |")
        lost = sum(int(round(float(r.regret.replace("$", "").replace(",", "")) * 100))
                   for r in results if r.regret != "-")
        head = (f"### {args.set} briefs · {args.brain} brain\n\n"
                f"**{right}/{len(results)} matched the independent oracle** · "
                f"${lost / 100:,.2f} lost · {sum(r.quoted for r in results)} checkout pages · "
                f"{sum(r.seconds for r in results):.0f}s\n\n")
        body = head + "\n".join(rows) + "\n"
        if wrong:
            body += "\n" + "\n".join(f"- **{r.name}** — {r.why}  \n  expected `{r.expected}`, "
                                      f"got `{r.actual}`" for r in wrong) + "\n"
        pathlib.Path(args.markdown).write_text(body, encoding="utf-8")
        print(f"markdown written to {args.markdown}")

    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(
            {"brain": args.brain, "at": time.strftime("%Y-%m-%d %H:%M"),
             "results": [r.__dict__ for r in results]}, indent=2), encoding="utf-8")
        print(f"\nwritten to {args.json}")
    return 0 if not wrong else 1


if __name__ == "__main__":
    raise SystemExit(main())
