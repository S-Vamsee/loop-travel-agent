"""A frozen record of what the booking sites actually served, read through the supplier port.

This is the evidence the oracle reasons over. It is *observed*, not generated: every number
here came back over HTTP from a checkout page. The old eval asked world.py what the answer
should be, and world.py was also what rendered the prices, so a bug agreed with itself.

Amounts are stored as whole cents and dates as ISO strings, so the oracle can work in plain
integers and never shares a line of code with the agent.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from ..core.money import Money
from ..core.trip import Brief, DateRange, Kind


@dataclass(frozen=True)
class Item:
    """One quoted thing exactly as the site presented it."""

    kind: str
    ref: str
    variant: str
    label: str
    advertised_cents: int
    total_cents: int
    carry_on_included: bool | None = None
    overnight_layover: bool | None = None
    private_room: bool | None = None
    cancel_until: str | None = None
    rating: float | None = None
    safety: float | None = None
    extras: Mapping[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class Snapshot:
    recorded_at: str
    origin: str
    check_in: str
    check_out: str
    destinations: Mapping[str, Sequence[Item]]

    @property
    def fingerprint(self) -> str:
        """Which world a score refers to. Change a price and the scores no longer compare."""
        body = json.dumps(self.as_json()["destinations"], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()[:16]

    def items(self, destination: str, kind: str) -> tuple[Item, ...]:
        return tuple(i for i in self.destinations.get(destination, ()) if i.kind == kind)

    def as_json(self) -> dict:
        return {"recorded_at": self.recorded_at, "origin": self.origin,
                "check_in": self.check_in, "check_out": self.check_out,
                "destinations": {d: [asdict(i) for i in items] for d, items in sorted(self.destinations.items())}}

    def save(self, path: Path) -> Path:
        payload = self.as_json()
        payload["fingerprint"] = self.fingerprint
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, sort_keys=False), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> "Snapshot":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        snap = cls(recorded_at=raw["recorded_at"], origin=raw["origin"],
                   check_in=raw["check_in"], check_out=raw["check_out"],
                   destinations={d: tuple(Item(**i) for i in items) for d, items in raw["destinations"].items()})
        if raw.get("fingerprint") and raw["fingerprint"] != snap.fingerprint:
            raise ValueError(f"{path} has been edited: fingerprint {raw['fingerprint']} != {snap.fingerprint}")
        return snap

    @property
    def brief_dates(self) -> DateRange:
        return DateRange(date.fromisoformat(self.check_in), date.fromisoformat(self.check_out))


def record(flights_supplier, stays_supplier, brief: Brief, destinations: Sequence[str]) -> Snapshot:
    """Quote every listing in every destination and write down what came back."""
    import dataclasses

    # Quote each room both ways. A snapshot holding only the rate this brief happened to want
    # cannot answer a question about a different brief, and the oracle would miss an option
    # without ever saying so.
    # The same is true of flights and the carry-on: quoting a Basic fare under a brief that
    # demands a bag records the fare *with* the bag fee added, and a brief that does not
    # demand one could then never be answered. Found by a dry run where the agent beat the
    # oracle by $55: the agent was right.
    both_rates = (brief, dataclasses.replace(brief, refundable_stay=not brief.refundable_stay))
    both_bags = (brief, dataclasses.replace(brief, carry_on=not brief.carry_on))
    plans = ((flights_supplier, both_bags), (stays_supplier, both_rates))

    out: dict[str, list[Item]] = {}
    for destination in destinations:
        items: dict[tuple, Item] = {}
        for supplier, briefs in plans:
            for b in briefs:
                for listing in supplier.search(b, destination):
                    offer = supplier.quote(listing, b)
                    key = (offer.kind.value, offer.ref, offer.variant,
                           tuple(sorted(offer.extras)))
                    items[key] = Item(
                        kind=offer.kind.value, ref=offer.ref, variant=offer.variant,
                        label=offer.label, advertised_cents=listing.advertised.cents,
                        total_cents=offer.total.cents,
                        carry_on_included=offer.carry_on_included,
                        overnight_layover=offer.overnight_layover,
                        private_room=offer.private_room,
                        cancel_until=offer.cancel_until.isoformat() if offer.cancel_until else None,
                        rating=offer.rating, safety=offer.safety, extras=dict(offer.extras),
                    )
        out[destination] = sorted(items.values(), key=lambda i: (i.kind, i.ref, i.variant))
    return Snapshot(recorded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    origin=brief.origin, check_in=brief.dates.start.isoformat(),
                    check_out=brief.dates.end.isoformat(), destinations=out)
