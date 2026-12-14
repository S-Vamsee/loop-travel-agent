"""Watch the rebuilt agent do one trip, step by step.

    python demo.py                 # ask, then approve when prompted
    python demo.py --approve       # approve automatically (for a recording)
    python demo.py --deny          # show what a refusal looks like
    python demo.py --cap 650       # make nothing fit
    python demo.py --cities SAN    # one city only
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from datetime import date

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from loop.adapters import testworld
from loop.adapters.thinking import AlwaysApprove, AlwaysDeny, QuoteEverything
from loop.agent.runner import Agent
from loop.core.money import Money
from loop.core.traveller import Traveller
from loop.core.trip import Brief, DateRange, Preference
from loop.ports.approval import Approval, Hold
from loop.ports.journal import Journal

DIM, BOLD, GREEN, RED, AMBER, CYAN, OFF = "\033[2m", "\033[1m", "\033[32m", "\033[31m", "\033[33m", "\033[36m", "\033[0m"


class Narrate(Journal):
    """Print the run as it happens, in the owner's language."""

    def record(self, kind, **f):
        if kind == "run_started":
            print(f"{BOLD}Brief{OFF}  {', '.join(f['destinations'])}, cap {f['cap']}")
        elif kind == "searched":
            print(f"{DIM}  searched {f['merchant']:<10} {f['destination']}  {f['found']} listings{OFF}")
        elif kind == "quoted":
            gap = "" if f["advertised"] == f["total"] else f"  {AMBER}(advertised {f['advertised']}){OFF}"
            print(f"{DIM}    quoted {f['ref']:<12} {f['variant']:<6} {f['total']:>9}{OFF}{gap}")
        elif kind == "chose":
            print(f"\n{BOLD}Best that meets every rule:{OFF} {f['destination']} at {f['total']}")
        elif kind == "holding_payment":
            print(f"{AMBER}{BOLD}Holding {f['total']} for your approval{OFF}"
                  + (f"   alternatives: {', '.join(f['alternatives'])}" if f["alternatives"] else ""))
        elif kind == "approved":
            print(f"{GREEN}Approved by {f['by']} ({f['scope']}), bound to {f['total']} [{f['mandate']}]{OFF}")
        elif kind == "declined_by_owner":
            print(f"{RED}Owner said no. Nothing paid.{OFF}")
        elif kind == "booked":
            print(f"{GREEN}  paid {f['merchant']:<10} {f['charged']:>9}  {f['confirmation']}{OFF}")
        elif kind == "already_booked":
            print(f"{CYAN}  {f['merchant']} already had {f['confirmation']} - not paying twice{OFF}")
        elif kind == "payment_blocked":
            print(f"{RED}  BLOCKED at the payment click [{', '.join(f['rules'])}]{OFF}\n    {f['reason']}")
        elif kind == "payment_declined":
            print(f"{RED}  {f['merchant']} declined the card. Not retried.{OFF}")
        elif kind == "report_rejected":
            print(f"{RED}  report thrown away: it invented {', '.join(f['invented'])}{OFF}")
        elif kind == "nothing_qualified":
            print(f"{RED}Nothing qualifies:{OFF}")
            for r in f["reasons"]:
                print(f"    - {r}")


class AskMe:
    """A real hold, answered by a human at the terminal."""

    def ask(self, hold: Hold) -> Approval:
        print(f"\n  {BOLD}{hold.total}{OFF} for {hold.option.destination}")
        for line in hold.lines:
            print(f"    {line}")
        print(f"    {hold.remaining} would be left under your cap")
        answer = input(f"  {BOLD}Approve this payment? [y/N] {OFF}").strip().lower()
        return Approval.yes("owner") if answer in ("y", "yes") else Approval.no("owner")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cap", default="900")
    p.add_argument("--cities", default="LAX,SAN,SMF")
    p.add_argument("--prefer", default="cheapest", choices=[x.value for x in Preference])
    p.add_argument("--approve", action="store_true")
    p.add_argument("--deny", action="store_true")
    a = p.parse_args()

    rt = json.loads((pathlib.Path(__file__).parent / ".runtime.json").read_text())
    brief = Brief(origin="SFO", destinations=tuple(a.cities.split(",")),
                  dates=DateRange(date(2027, 3, 12), date(2027, 3, 15)),
                  cap=Money.of(a.cap), prefer=Preference(a.prefer),
                  allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    owner = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com",
                      phone="+10000000000", date_of_birth="1998-01-01", gender="M")
    approver = AlwaysApprove("owner") if a.approve else AlwaysDeny("owner") if a.deny else AskMe()

    agent = Agent(testworld.flights(rt["flights"]), testworld.stays(rt["stays"]),
                  QuoteEverything(), approver, Narrate())
    out = agent.run(brief, owner)

    print(f"\n{BOLD}Report{OFF}\n{out.report}")
    print(f"\n{DIM}{out.quoted} checkout pages read, {out.considered} trips compared, "
          f"{len(out.booked)} paid, {out.spent} spent{OFF}")


if __name__ == "__main__":
    main()
