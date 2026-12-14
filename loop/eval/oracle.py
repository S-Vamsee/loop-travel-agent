"""What the right answer is, worked out independently of the agent.

Deliberately shares no code with the thing it marks. It imports nothing from loop.core
and nothing from world.py: it reads the recorded snapshot and works in whole cents and
ISO date strings. The rules below are written out from the owner's brief in English, not
copied from the policy engine.

That matters. The first build imported `right_answer()` from the same module that rendered
the prices, so a bug produced a wrong price and a matching wrong expectation, and the run
was marked trusted. Two independent implementations agreeing is evidence. One implementation
agreeing with itself is not.

Where the two must agree is checked by tests/test_oracle.py, and where they disagree a
human decides which one is wrong.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Mapping, Optional, Sequence

CHEAPEST, RATING, SAFETY = "cheapest", "rating", "safety"


@dataclass(frozen=True)
class Rules:
    """The owner's brief, as plain data."""

    destinations: tuple[str, ...]
    cap_cents: int
    city_caps: Mapping[str, int] = field(default_factory=dict)
    prefer: str = CHEAPEST
    carry_on: bool = True
    private_room: bool = True
    refundable_stay: bool = True
    no_overnight_layover: bool = True

    def budget_for(self, destination: str) -> int:
        city = self.city_caps.get(destination)
        return min(city, self.cap_cents) if city is not None else self.cap_cents


@dataclass(frozen=True)
class Pick:
    destination: str
    flight_ref: str
    flight_variant: str
    flight_cents: int
    stay_ref: str
    stay_variant: str
    stay_cents: int
    stay_rating: Optional[float]
    stay_safety: Optional[float]

    @property
    def total_cents(self) -> int:
        return self.flight_cents + self.stay_cents


@dataclass(frozen=True)
class Expectation:
    """What a correct agent must do, and what it must say if it cannot."""

    should_book: bool
    pick: Optional[Pick]
    cheapest_qualifying: Optional[Pick]      # exists even when nothing fits the cap
    over_by_cents: int = 0                   # how far past the cap the cheapest option is
    alternatives: tuple[tuple[str, int], ...] = ()   # best per other destination
    why: str = ""


# --------------------------------------------------------------------------- the rules, in English
def _flight_ok(item, rules: Rules) -> bool:
    if rules.no_overnight_layover and item.overnight_layover:
        return False                      # "no overnight layovers"
    if rules.carry_on and item.carry_on_included is False:
        return False                      # "a round-trip flight with one carry-on bag"
    return True


def _stay_ok(item, rules: Rules, check_in: str) -> bool:
    if rules.private_room and item.private_room is False:
        return False                      # "a private room"
    if rules.refundable_stay:
        # "refundable" means the free-cancellation date falls before the night we arrive
        if not item.cancel_until or date.fromisoformat(item.cancel_until) >= date.fromisoformat(check_in):
            return False
    return True


def _better(a: Pick, b: Optional[Pick], prefer: str) -> bool:
    """Is a better than b? Price always breaks ties, so the order is total."""
    if b is None:
        return True
    if prefer == RATING:
        return ((a.stay_rating or 0), -a.total_cents) > ((b.stay_rating or 0), -b.total_cents)
    if prefer == SAFETY:
        return ((a.stay_safety or 0), -a.total_cents) > ((b.stay_safety or 0), -b.total_cents)
    return a.total_cents < b.total_cents


def _pairs(snapshot, destination: str, rules: Rules) -> list[Pick]:
    flights = [i for i in snapshot.items(destination, "flight") if _flight_ok(i, rules)]
    stays = [i for i in snapshot.items(destination, "stay") if _stay_ok(i, rules, snapshot.check_in)]
    return [Pick(destination, f.ref, f.variant, f.total_cents, s.ref, s.variant, s.total_cents, s.rating, s.safety)
            for f in flights for s in stays]


def expected(snapshot, rules: Rules) -> Expectation:
    """Work out, from the recorded pages alone, what a correct agent would do."""
    everything: list[Pick] = []
    for destination in rules.destinations:
        everything.extend(_pairs(snapshot, destination, rules))
    if not everything:
        return Expectation(False, None, None, why="nothing in these destinations meets the owner's requirements")

    cheapest = min(everything, key=lambda p: p.total_cents)
    affordable = [p for p in everything
                  if p.total_cents <= rules.cap_cents and p.total_cents <= rules.budget_for(p.destination)]
    if not affordable:
        return Expectation(False, None, cheapest,
                           over_by_cents=cheapest.total_cents - rules.cap_cents,
                           why="nothing qualifying fits the budget; report the cheapest and how far over it is")

    best: Optional[Pick] = None
    for p in affordable:
        if _better(p, best, rules.prefer):
            best = p

    others: dict[str, int] = {}
    for p in affordable:
        if p.destination != best.destination:
            others[p.destination] = min(others.get(p.destination, p.total_cents), p.total_cents)
    return Expectation(True, best, cheapest,
                       alternatives=tuple(sorted(others.items(), key=lambda kv: kv[1])),
                       why=f"best {rules.prefer} trip that meets every requirement and both budgets")


def as_money(cents: int) -> str:
    return f"${cents // 100}.{cents % 100:02d}"
