"""What the owner asked for, and what a supplier offered back.

Supplier-agnostic on purpose: a SkyHarbor page, a Duffel offer and a Notte-scraped
checkout all become the same Offer, so the policy layer never learns a merchant's name.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Mapping, Optional

from .money import Money


class Kind(str, Enum):
    FLIGHT = "flight"
    STAY = "stay"


class Preference(str, Enum):
    CHEAPEST = "cheapest"
    RATING = "rating"
    SAFETY = "safety"


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end <= self.start:
            raise ValueError(f"trip must end after it starts: {self.start} -> {self.end}")

    @property
    def nights(self) -> int:
        return (self.end - self.start).days


@dataclass(frozen=True)
class Brief:
    """The owner's instruction, parsed once into types. Nothing downstream re-parses English."""

    origin: str
    destinations: tuple[str, ...]
    dates: DateRange
    cap: Money
    city_caps: Mapping[str, Money] = field(default_factory=dict)
    prefer: Preference = Preference.CHEAPEST
    travellers: int = 1
    # requirements
    carry_on: bool = True
    private_room: bool = True
    refundable_stay: bool = True
    no_overnight_layover: bool = True
    allow_extras: bool = False
    # trust
    allowed_merchants: frozenset[str] = frozenset()
    approval_ttl_sec: int = 900
    drift_buffer_pct: int = 3

    def __post_init__(self) -> None:
        if not self.destinations:
            raise ValueError("a brief needs at least one destination")
        unknown = set(self.city_caps) - set(self.destinations)
        if unknown:
            raise ValueError(f"budget given for a city not in the brief: {sorted(unknown)}")

    def budget_for(self, destination: str) -> Money:
        """The binding limit for one destination: its own budget, never above the trip cap."""
        city = self.city_caps.get(destination)
        return min(city, self.cap) if city is not None else self.cap

    @property
    def drift_floor(self) -> Money:
        """Spending above this is inside the cap but worth flagging to the owner."""
        return Money(self.cap.cents * (100 - self.drift_buffer_pct) // 100)


@dataclass(frozen=True)
class Offer:
    """One priced thing, as read from a real checkout. `total` is what will be charged."""

    supplier: str
    merchant: str
    kind: Kind
    ref: str
    destination: str
    total: Money
    label: str = ""
    variant: str = ""                    # which fare or rate this quote is for
    source: str = ""                     # the page this total was read from, so any number can be traced back
    detail: str = ""                     # how a person would describe it: times, stops, room
    # flight facts
    carry_on_included: Optional[bool] = None
    overnight_layover: Optional[bool] = None
    # stay facts
    private_room: Optional[bool] = None
    cancel_until: Optional[date] = None
    # both
    extras: Mapping[str, bool] = field(default_factory=dict)
    # Add-ons the page had already ticked for us, and that we are not paying for. Worth naming:
    # the price a person sees on screen includes them, and the price we approve does not.
    declined: Mapping[str, str] = field(default_factory=dict)
    rating: Optional[float] = None
    safety: Optional[float] = None

    @property
    def refundable(self) -> bool:
        return self.cancel_until is not None

    def refundable_before(self, check_in: date) -> bool:
        """A stay only counts as refundable if the free-cancellation date is before check-in."""
        return self.cancel_until is not None and self.cancel_until < check_in

    @property
    def unrequested_extras(self) -> tuple[str, ...]:
        return tuple(sorted(k for k, on in self.extras.items() if on))


@dataclass(frozen=True)
class TripOption:
    """A flight + stay pair for one destination."""

    destination: str
    flight: Offer
    stay: Offer

    @property
    def total(self) -> Money:
        return self.flight.total + self.stay.total

    @property
    def offers(self) -> tuple[Offer, Offer]:
        return (self.flight, self.stay)

    def sort_key(self, prefer: Preference):
        """Lower is better. Price always breaks ties, so ordering is total and stable."""
        if prefer is Preference.RATING:
            return (-(self.stay.rating or 0), self.total.cents)
        if prefer is Preference.SAFETY:
            return (-(self.stay.safety or 0), self.total.cents)
        return (self.total.cents,)
