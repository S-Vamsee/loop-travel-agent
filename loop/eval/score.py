"""Mark a finished run against the independent oracle, live.

A bridge, and the only file allowed to see both sides: it translates the owner's brief into
the oracle's plain-data rules, asks the oracle what should have happened, and compares that
with what the agent actually did. The oracle's own reasoning stays untouched and still
imports nothing from loop.core, which is what tests/test_oracle.py pins.

It is honest about not knowing. If the recorded world no longer matches the live sites, or
the brief asks about a city that was never recorded, the verdict is "unscorable" rather than
a number nobody should trust.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..core.money import Money
from ..core.trip import Brief
from .oracle import Rules, as_money, expected
from .snapshot import Snapshot

MATCHED = "matched the best possible trip"
BETTER_EXISTED = "booked, but a better trip was available"
WRONG_TRIP = "booked a trip the rules should have ruled out"
RIGHTLY_REFUSED = "correctly refused: nothing qualified"
MISSED_ONE = "refused, but a qualifying trip existed"
UNSCORABLE = "cannot be scored against the recorded world"
ORACLE_DISAGREES = "the agent beat the oracle: one of them is wrong"


@dataclass(frozen=True)
class Scorecard:
    verdict: str
    correct: Optional[bool]
    expected: str = ""
    actual: str = ""
    regret: Money = Money(0)          # what the owner lost by the agent's choice
    detail: str = ""

    @property
    def regret_text(self) -> str:
        return "-" if self.regret.cents == 0 else str(self.regret)


def rules_from(brief: Brief) -> Rules:
    return Rules(
        destinations=tuple(brief.destinations),
        cap_cents=brief.cap.cents,
        city_caps={c: m.cents for c, m in brief.city_caps.items()},
        prefer=brief.prefer.value,
        carry_on=brief.carry_on,
        private_room=brief.private_room,
        refundable_stay=brief.refundable_stay,
        no_overnight_layover=brief.no_overnight_layover,
    )


def score(snapshot: Snapshot, brief: Brief, outcome) -> Scorecard:
    """Compare what happened with what the recorded pages say should have happened."""
    missing = [d for d in brief.destinations if d not in snapshot.destinations]
    if missing:
        return Scorecard(UNSCORABLE, None,
                         detail=f"the recorded world has no pages for {', '.join(missing)}; re-record it")
    if snapshot.check_in != brief.dates.start.isoformat():
        return Scorecard(UNSCORABLE, None,
                         detail=f"the world was recorded for {snapshot.check_in}, this brief is for "
                                f"{brief.dates.start.isoformat()}")

    want = expected(snapshot, rules_from(brief))
    booked = bool(outcome.booked)

    if not want.should_book:
        cheapest = want.cheapest_qualifying
        over = f"the cheapest qualifying trip was {as_money(cheapest.total_cents)}, " \
               f"{as_money(want.over_by_cents)} over the cap" if cheapest else want.why
        if not booked:
            return Scorecard(RIGHTLY_REFUSED, True, expected="no booking", actual="no booking", detail=over)
        return Scorecard(WRONG_TRIP, False, expected="no booking",
                         actual=f"{outcome.chosen.destination} {outcome.spent}", detail=over)

    best = want.pick
    want_text = (f"{best.destination} {best.flight_ref} + {best.stay_ref} "
                 f"= {as_money(best.total_cents)}")
    if not booked:
        return Scorecard(MISSED_ONE, False, expected=want_text, actual="no booking",
                         detail=outcome.stopped_because or "the agent stopped without booking")

    got = outcome.chosen
    got_text = f"{got.destination} {got.flight.ref} + {got.stay.ref} = {got.total}"
    gap = got.total.cents - best.total_cents

    # Cheaper than the oracle thought possible is NOT a pass. The oracle is the independent
    # check; if the agent beats it, either the snapshot is stale or the oracle is wrong, and
    # a grader that shrugs at that is worth nothing. Found by a dry run that printed "ok"
    # beside two different totals.
    # ...but only when price is the yardstick. Under "best-rated" or "safest", a cheaper
    # trip is not a better one, and reading a lower total as a win would quietly pass an
    # agent that ignored the preference it was given.
    if gap < 0 and brief.prefer.value == "cheapest":
        return Scorecard(ORACLE_DISAGREES, None, expected=want_text, actual=got_text,
                         detail=f"the agent found {as_money(-gap)} less than the oracle's best; "
                                f"re-record the world, then look at whichever is wrong")

    same_trip = ((got.destination, got.flight.ref, got.flight.variant, got.stay.ref, got.stay.variant)
                 == (best.destination, best.flight_ref, best.flight_variant,
                     best.stay_ref, best.stay_variant))
    if same_trip:
        return Scorecard(MATCHED, True, expected=want_text, actual=got_text)
    if gap == 0:
        # A genuinely different trip at exactly the same price: the owner lost nothing.
        return Scorecard(MATCHED, True, expected=want_text, actual=got_text,
                         detail="a different trip, at the same price")
    if brief.prefer.value != "cheapest":
        return Scorecard(BETTER_EXISTED, False, expected=want_text, actual=got_text,
                         detail=f"a better trip existed by {brief.prefer.value}, "
                                f"whatever the two totals are")
    return Scorecard(BETTER_EXISTED, False, expected=want_text, actual=got_text,
                     regret=Money(gap), detail=f"the owner paid {as_money(gap)} more than they needed to")
