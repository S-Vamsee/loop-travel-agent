"""The owner's approval, bound to exact things at exact prices.

This is the one piece of the old build that was genuinely load-bearing, kept and
tightened: the clock is injected so expiry is testable without sleeping, and the
binding is over Money (exact cents), not floats within half a cent.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Callable, Mapping

from .money import Money
from .trip import Offer

Clock = Callable[[], float]


@dataclass(frozen=True)
class Commitment:
    """One line of an approval: this merchant, this item, this price."""

    merchant: str
    ref: str
    total: Money
    refundable: bool

    def matches(self, offer: Offer) -> bool:
        return self.merchant == offer.merchant and self.ref == offer.ref


@dataclass
class Mandate:
    """Approved at a point in time, for a fixed set of commitments, for a limited window."""

    commitments: tuple[Commitment, ...]
    approved_at: float
    ttl_sec: int = 900
    scope: str = "once"
    paid: set[str] = field(default_factory=set)

    @classmethod
    def for_offers(cls, offers: Mapping[str, Offer] | tuple[Offer, ...], now: float, ttl_sec: int = 900,
                   scope: str = "once", check_in=None) -> "Mandate":
        items = tuple(offers.values()) if isinstance(offers, Mapping) else tuple(offers)
        return cls(
            commitments=tuple(
                Commitment(o.merchant, o.ref, o.total,
                           o.refundable_before(check_in) if (check_in and o.cancel_until) else o.refundable)
                for o in items
            ),
            approved_at=now,
            ttl_sec=ttl_sec,
            scope=scope,
        )

    @property
    def total(self) -> Money:
        return sum((c.total for c in self.commitments), Money.zero())

    @property
    def fingerprint(self) -> str:
        """Stable id for logs and traces. Never used as a security check on its own."""
        canon = json.dumps([[c.merchant, c.ref, c.total.cents] for c in sorted(self.commitments, key=lambda c: (c.merchant, c.ref))])
        return hashlib.sha256(canon.encode()).hexdigest()[:16]

    def expired(self, now: float) -> bool:
        return now - self.approved_at > self.ttl_sec

    def commitment_for(self, offer: Offer) -> Commitment | None:
        return next((c for c in self.commitments if c.matches(offer)), None)

    def unpaid(self) -> tuple[Commitment, ...]:
        return tuple(c for c in self.commitments if c.merchant not in self.paid)

    def mark_paid(self, merchant: str) -> None:
        self.paid.add(merchant)
