"""Duffel flights behind the supplier port: a real airline API instead of our own test site.

Two things about Duffel fit this project unusually well:

  * Duffel's docs say to call GET /air/offers/{id} when you are ready to book, because
    "search prices returned by airlines are not guaranteed to be available at the time of
    booking". That is precisely our re-read-the-price-before-paying step, and it means the
    price_unchanged guard is doing a job the airline industry already expects.
  * An offer carries expires_at, usually about thirty minutes. Our approval window is
    fifteen, so an owner's approval cannot outlive the price it was given for.

What is verified against the docs and what is not:
  VERIFIED   POST /air/offer_requests, the offer schema (total_amount, owner, slices,
             segments, baggages), GET /air/offers/{id}, test tokens beginning duffel_test_.
  UNVERIFIED the POST /air/orders request body and the error payload shape. Duffel's docs
             pages for both were unreachable. `book()` is therefore gated behind an explicit
             allow_booking flag, and must be checked against the live sandbox once before
             anyone relies on it.

Money here is single-currency by design, so a quote in another currency is refused rather
than silently compared against a dollar cap.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Mapping, Optional, Sequence

import requests

from ..core.money import Money
from ..core.trip import Brief, Kind, Offer
from ..ports.supplier import Booking, HandoffNeeded, Listing, PaymentDeclined, SupplierError

BASE = "https://api.duffel.com"
VERSION = "v2"
LONG_LAYOVER = timedelta(hours=6)


class DuffelError(SupplierError):
    pass


def _money(amount: str, currency: str, expected: str) -> Money:
    if (currency or "").upper() != expected:
        raise DuffelError(f"Duffel quoted {currency}, but this owner's limits are in {expected}")
    return Money.of(amount)


def _carry_on_included(offer: Mapping[str, Any]) -> Optional[bool]:
    """Read the bag allowance off the offer. Duffel's own samples only show checked bags,
    so a cabin bag that is simply not mentioned reads as unknown, never as included."""
    kinds: set[str] = set()
    for slice_ in offer.get("slices", []):
        for segment in slice_.get("segments", []):
            for passenger in segment.get("passengers", []):
                for bag in passenger.get("baggages", []):
                    if (bag.get("quantity") or 0) > 0:
                        kinds.add((bag.get("type") or "").lower())
    if not kinds:
        return None
    return bool(kinds & {"carry_on", "cabin", "hand"})


def _overnight(offer: Mapping[str, Any]) -> bool:
    """A connection counts as overnight when the wait is long and lands on the next day."""
    for slice_ in offer.get("slices", []):
        segments = slice_.get("segments", [])
        for first, second in zip(segments, segments[1:]):
            try:
                lands = datetime.fromisoformat(first["arriving_at"])
                leaves = datetime.fromisoformat(second["departing_at"])
            except (KeyError, ValueError):
                continue
            if leaves - lands >= LONG_LAYOVER and leaves.date() > lands.date():
                return True
    return False


def _label(offer: Mapping[str, Any]) -> str:
    owner = (offer.get("owner") or {}).get("name", "airline")
    numbers = [f"{s.get('marketing_carrier_flight_number', '')}".strip()
               for sl in offer.get("slices", []) for s in sl.get("segments", [])]
    stops = max((len(sl.get("segments", [])) - 1) for sl in offer.get("slices", [])) if offer.get("slices") else 0
    leg = "nonstop" if stops == 0 else f"{stops} stop" + ("s" if stops > 1 else "")
    return f"{owner} {'/'.join(n for n in numbers if n)} · {leg}".strip()


@dataclass
class DuffelFlights:
    """Flights via Duffel. The merchant is Duffel, because Duffel is who gets paid."""

    token: str
    currency: str = "USD"
    cabin_class: str = "economy"
    max_connections: int = 1
    allow_booking: bool = False        # the order request body is unverified; see the module note
    timeout: int = 40
    session: Optional[requests.Session] = None
    name: str = "duffel"
    merchant: str = "Duffel"
    kind: Kind = Kind.FLIGHT
    _offers: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.token:
            raise DuffelError("no Duffel token; set DUFFEL_TOKEN in the environment")
        self.session = self.session or requests.Session()
        self.live = not self.token.startswith("duffel_test_")

    # ---------------------------------------------------------------- plumbing
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Duffel-Version": VERSION,
                "Accept": "application/json", "Content-Type": "application/json"}

    def _call(self, method: str, path: str, **kw) -> dict:
        r = self.session.request(method, f"{BASE}{path}", headers=self._headers(), timeout=self.timeout, **kw)
        if r.status_code == 429:
            raise DuffelError("Duffel rate limit reached; slow down")
        try:
            body = r.json()
        except ValueError:
            raise DuffelError(f"Duffel returned {r.status_code} with no JSON")
        if r.status_code >= 400:
            errors = body.get("errors") or [{}]
            first = errors[0]
            detail = first.get("message") or first.get("title") or r.text[:200]
            if first.get("code") in ("offer_no_longer_available", "offer_expired"):
                raise DuffelError(f"that fare is gone: {detail}")
            raise DuffelError(f"Duffel {r.status_code}: {detail}")
        return body.get("data", body)

    # ---------------------------------------------------------------- the port
    def search(self, brief: Brief, destination: str) -> Sequence[Listing]:
        slices = [{"origin": brief.origin, "destination": destination,
                   "departure_date": brief.dates.start.isoformat()},
                  {"origin": destination, "destination": brief.origin,
                   "departure_date": brief.dates.end.isoformat()}]
        payload = {"data": {"slices": slices,
                            "passengers": [{"type": "adult"}] * max(1, brief.travellers),
                            "cabin_class": self.cabin_class,
                            "max_connections": self.max_connections}}
        data = self._call("POST", "/air/offer_requests?return_offers=true", json=payload)
        out = []
        for offer in data.get("offers", []):
            self._offers[offer["id"]] = offer
            out.append(Listing(
                supplier=self.name, merchant=self.merchant, kind=Kind.FLIGHT,
                ref=offer["id"], destination=destination,
                advertised=_money(offer["total_amount"], offer.get("total_currency"), self.currency),
                variant=(offer.get("slices") or [{}])[0].get("fare_brand_name") or self.cabin_class,
                label=_label(offer),
                carry_on_included=_carry_on_included(offer),
                overnight_layover=_overnight(offer),
            ))
        return tuple(out)

    def quote(self, listing: Listing, brief: Brief) -> Offer:
        """Duffel's own advice: re-fetch the offer when you are ready to book."""
        offer = self._call("GET", f"/air/offers/{listing.ref}")
        self._offers[offer["id"]] = offer
        return Offer(
            supplier=self.name, merchant=self.merchant, kind=Kind.FLIGHT, ref=offer["id"],
            destination=listing.destination,
            total=_money(offer["total_amount"], offer.get("total_currency"), self.currency),
            label=_label(offer), variant=listing.variant,
            carry_on_included=_carry_on_included(offer),
            overnight_layover=_overnight(offer),
            extras={},
        )

    def required_fields(self) -> frozenset[str]:
        return frozenset({"first_name", "last_name", "email", "phone", "date_of_birth", "gender"})

    def book(self, offer: Offer, traveller: Mapping[str, str]) -> Booking:
        if not self.allow_booking:
            raise DuffelError(
                "booking through Duffel is switched off: the create-order request body has not "
                "been checked against the live sandbox yet. Turn on allow_booking only after it has.")
        if self.live:
            raise DuffelError("this is a live Duffel token; refusing to spend real money")
        raw = self._offers.get(offer.ref) or self._call("GET", f"/air/offers/{offer.ref}")
        passengers = [{"id": p["id"],
                       "given_name": traveller["first_name"], "family_name": traveller["last_name"],
                       "born_on": traveller["date_of_birth"], "gender": traveller["gender"][:1].lower(),
                       "email": traveller["email"], "phone_number": traveller["phone"],
                       "title": "mr"}
                      for p in raw.get("passengers", [])]
        payload = {"data": {"type": "instant", "selected_offers": [offer.ref],
                            "passengers": passengers,
                            "payments": [{"type": "balance", "amount": str(offer.total.decimal),
                                          "currency": self.currency}]}}
        try:
            order = self._call("POST", "/air/orders", json=payload)
        except DuffelError as e:
            if "payment" in str(e).lower() or "declin" in str(e).lower():
                raise PaymentDeclined(str(e)) from e
            raise
        return Booking(merchant=self.merchant, ref=offer.ref,
                       confirmation=order.get("booking_reference") or order["id"],
                       charged=_money(order.get("total_amount", str(offer.total.decimal)),
                                      order.get("total_currency", self.currency), self.currency),
                       destination=offer.destination)

    def bookings(self) -> Sequence[Booking]:
        data = self._call("GET", "/air/orders")
        orders = data if isinstance(data, list) else data.get("orders", [])
        return tuple(Booking(merchant=self.merchant, ref=o.get("offer_id", ""),
                             confirmation=o.get("booking_reference") or o["id"],
                             charged=_money(o["total_amount"], o.get("total_currency"), self.currency),
                             destination=_arrival(o))
                     for o in orders)


def _arrival(order: Mapping[str, Any]) -> str:
    slices = order.get("slices") or [{}]
    return ((slices[0].get("destination") or {}).get("iata_code")) or ""


def from_env(**kw) -> DuffelFlights:
    return DuffelFlights(token=os.environ.get("DUFFEL_TOKEN", ""), **kw)
