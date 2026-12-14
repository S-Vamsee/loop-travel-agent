"""An in-memory supplier you can script: fees at checkout, a price change, a decline, a CAPTCHA.

This exists so the agent and the policy can be tested in milliseconds with no network and
no model. Every nasty case the old build could only reproduce by running a four-minute
cloud pipeline is a one-line argument here.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Mapping, Optional, Sequence

from ..core.money import Money
from ..core.trip import Brief, Kind, Offer
from ..ports.supplier import Booking, HandoffNeeded, Listing, PaymentDeclined


@dataclass
class FakeSupplier:
    """A merchant that behaves exactly as badly as you ask it to."""

    merchant: str
    kind: Kind
    listings: Sequence[Listing] = ()
    name: str = "fake"
    # scripted misbehaviour
    checkout_fees: Money = field(default_factory=Money.zero)   # the gap between advertised and real
    price_change_after: Optional[int] = None                   # raise the price on the Nth quote of an item
    price_change_by: Money = field(default_factory=Money.zero)
    decline: bool = False                                      # the card is refused
    preticked: Mapping[str, Money] = field(default_factory=dict)  # extras the page ticks for you
    handoff_signal: Optional[str] = None                       # a CAPTCHA or one-time code appears
    needs: frozenset[str] = frozenset({"first_name", "last_name", "email"})
    # observed
    views: Counter = field(default_factory=Counter)
    paid: list[Booking] = field(default_factory=list)
    payloads: list[Mapping[str, str]] = field(default_factory=list)
    _seq: int = 0

    # -- the port -------------------------------------------------------------
    def search(self, brief: Brief, destination: str) -> Sequence[Listing]:
        return tuple(l for l in self.listings if l.destination == destination)

    def quote(self, listing: Listing, brief: Brief) -> Offer:
        """Open the checkout page and read the total that would actually be charged."""
        if self.handoff_signal:
            raise HandoffNeeded(self.handoff_signal)
        self.views[listing.key] += 1
        total = listing.advertised + self.checkout_fees
        if self.price_change_after is not None and self.views[listing.key] >= self.price_change_after:
            total = total + self.price_change_by
        return Offer(
            supplier=self.name, merchant=self.merchant, kind=self.kind, ref=listing.ref,
            destination=listing.destination, total=total, label=listing.label, variant=listing.variant,
            carry_on_included=listing.carry_on_included, overnight_layover=listing.overnight_layover,
            private_room=listing.private_room, cancel_until=listing.cancel_until,
            rating=listing.rating, safety=listing.safety, extras={},
            # The adapter's job is to untick these, so they are recorded as refused, not charged.
            declined={name: str(amount) for name, amount in self.preticked.items()},
        )

    def required_fields(self) -> frozenset[str]:
        return self.needs

    def book(self, offer: Offer, traveller: Mapping[str, str]) -> Booking:
        if self.handoff_signal:
            raise HandoffNeeded(self.handoff_signal)
        self.payloads.append(dict(traveller))
        if self.decline:
            raise PaymentDeclined(f"{self.merchant} declined the card for {offer.total}")
        self._seq += 1
        booking = Booking(merchant=self.merchant, ref=offer.ref, confirmation=f"{self.merchant[:4].upper()}-{self._seq:04d}",
                          charged=offer.total, destination=offer.destination, at=float(self._seq))
        self.paid.append(booking)
        return booking

    def bookings(self) -> Sequence[Booking]:
        return tuple(self.paid)


# --------------------------------------------------------------------------- builders
def flight_listing(destination="SAN", ref="SH240", advertised="164", variant="main",
                   carry_on=True, overnight=False, merchant="SkyHarbor") -> Listing:
    return Listing(supplier="fake", merchant=merchant, kind=Kind.FLIGHT, ref=ref, destination=destination,
                   advertised=Money.of(advertised), variant=variant, label=f"{ref} {variant.title()}",
                   carry_on_included=carry_on, overnight_layover=overnight)


def stay_listing(destination="SAN", ref="lajolla", advertised="400", variant="flex",
                 private=True, cancel_until=None, rating=9.3, safety=9.3, merchant="StayNest") -> Listing:
    return Listing(supplier="fake", merchant=merchant, kind=Kind.STAY, ref=ref, destination=destination,
                   advertised=Money.of(advertised), variant=variant, label=ref.title(),
                   private_room=private, cancel_until=cancel_until, rating=rating, safety=safety)
