"""The one interface every travel source implements: our test sites, Duffel, a browser.

The split that matters: `search` returns a Listing carrying the *advertised* price, and
`quote` returns an Offer carrying the *real checkout total*. The whole premise of this
project is that those two numbers differ, so the types refuse to let them be confused.
Nothing above this layer learns a merchant's name or a supplier's URL shape.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Mapping, Optional, Protocol, Sequence

from ..core.money import Money
from ..core.trip import Brief, Kind, Offer


class SupplierError(RuntimeError):
    """The supplier could not be used; the agent should report, not improvise."""


class PaymentDeclined(SupplierError):
    """The card was refused. Never retried: the agent tells the owner instead."""


class HandoffNeeded(SupplierError):
    """A CAPTCHA, a one-time code, a login wall. A human has to take over."""

    def __init__(self, signal: str):
        super().__init__(f"this page needs a human: {signal}")
        self.signal = signal


@dataclass(frozen=True)
class Listing:
    """One row on a search page. `advertised` is the headline price and may not be the truth."""

    supplier: str
    merchant: str
    kind: Kind
    ref: str
    destination: str
    advertised: Money
    variant: str = ""                    # fare class or rate code, e.g. "main" / "flex"
    label: str = ""
    detail: str = ""                     # times, stops, room: what a traveller reads
    carry_on_included: Optional[bool] = None
    overnight_layover: Optional[bool] = None
    private_room: Optional[bool] = None
    cancel_until: Optional[date] = None
    rating: Optional[float] = None
    safety: Optional[float] = None

    @property
    def key(self) -> str:
        return f"{self.destination}:{self.ref}:{self.variant}" if self.variant else f"{self.destination}:{self.ref}"


@dataclass(frozen=True)
class Booking:
    """Proof that money moved, as the merchant recorded it."""

    merchant: str
    ref: str
    confirmation: str
    charged: Money
    destination: str = ""
    at: float = 0.0


class Supplier(Protocol):
    """Implement this and the agent can use you. Nothing else is required."""

    name: str
    merchant: str
    kind: Kind

    def search(self, brief: Brief, destination: str) -> Sequence[Listing]:
        """Cheap: what the search page advertises."""

    def quote(self, listing: Listing, brief: Brief) -> Offer:
        """Expensive and authoritative: open checkout and read the total that will be charged."""

    def required_fields(self) -> frozenset[str]:
        """Exactly the personal details this merchant needs. The agent sends nothing else."""

    def book(self, offer: Offer, traveller: Mapping[str, str]) -> Booking:
        """Pay with the card on file. Raises PaymentDeclined or HandoffNeeded."""

    def bookings(self) -> Sequence[Booking]:
        """What this merchant has on record for us: used to never pay twice after a crash."""


def already_booked(supplier: Supplier, destination: str = "") -> Optional[Booking]:
    """Crash recovery: ask the merchant, do not trust our own notes."""
    for b in supplier.bookings():
        if not destination or b.destination == destination:
            return b
    return None
