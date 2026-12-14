"""SkyHarbor and StayNest behind the supplier port: real HTTP, real HTML, real checkout totals.

Everything here is adapter work: regexes, query strings, form fields. That is the point of a
port — the mess of one merchant's pages stays in one file, and nothing above it changes when
the next merchant arrives.

Two traps in these sites that this adapter has to get right, because a careless integration
would not:
  * the hotel checkout pre-selects the NON-REFUNDABLE rate whatever the URL asks for, so the
    rate is read from the radio we want, never from the one the page checked for us;
  * a Basic fare advertises a price that excludes the carry-on bag the owner asked for, so the
    bag's own price is read off the page and added before the offer is called a total.
"""
from __future__ import annotations

import re
import time
from datetime import date
from typing import Mapping, Optional, Sequence

import requests

from ..core.money import Money
from ..core.policy import HANDOFF_SIGNALS
from ..core.trip import Brief, Kind, Offer
from ..ports.supplier import Booking, HandoffNeeded, Listing, PaymentDeclined, SupplierError

MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), start=1)}

FLIGHT_ROW = re.compile(r'<div class="fl">(.*?)(?=<div class="fl">|$)', re.S)
AIRLINE = re.compile(r'class="air">([^<]*)<')
TIMES = re.compile(r'class="t">(.*?)<small>', re.S)
STOPS = re.compile(r'class="st">([^<]*)')
FARE_LINK = re.compile(r'href="/checkout\?to=(\w+)&flight=([\w]+)&fare=(\w+)">(\w+)<b>\$([\d,.]+)</b>')
HOTEL_CARD = re.compile(r'<div class="hl">(.*?)(?=<div class="hl">|$)', re.S)
HOTEL_REF = re.compile(r'href="/stay/(\w+)\?city=')
HOTEL_NAME = re.compile(r"<h3>([^<]*?)\s*(?:<span|</h3>)")
RATING = re.compile(r'class="rate">([\d.]+)<')
SAFETY = re.compile(r"Safety score <b>([\d.]+)</b>")
NIGHTS_PRICE = re.compile(r"\$([\d,]+) for \d+ nights")
CANCEL_BY = re.compile(r"Free cancellation until (\w{3}) (\d{1,2})")
RATE_RADIO = re.compile(r'<input type="radio" name="rate" value="(\w+)"([^>]*)>')
DATA_TOTAL = re.compile(r'data-total="([\d.]+)"')
FLIGHT_TOTAL = re.compile(r'id="total">\$([\d,.]+)<')
CARRY_ON = re.compile(r'name="carry_on" data-p="([\d.]+)"')
ADDON = re.compile(r'<input type="checkbox" name="(\w+)" data-p="([\d.]+)"([^>]*)>\s*([^<]*)')
CONFIRMATION = re.compile(r'id="confirmation"[^>]*>([^<]*)<')
CHARGED = re.compile(r'id="charged"[^>]*>\$?([\d,.]+)<')
TRIP_ROW = re.compile(r'data-item="([^"]*)" data-conf="([^"]*)" data-total="([^"]*)"')
DECLINED = re.compile(r'id="declined"')
CONF_CODE = re.compile(r"\b([A-Z]{3,4}-[A-Z0-9]{6})\b")


def _date_near(month_name: str, day: int, anchor: date) -> Optional[date]:
    """'Mar 9' has no year on the page. Read it as the occurrence closest to the stay."""
    month = MONTHS.get(month_name)
    if not month:
        return None
    for year in (anchor.year, anchor.year - 1, anchor.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if abs((candidate - anchor).days) <= 183:
            return candidate
    return None


class TestWorldSupplier:
    """One site, one kind of thing. Build two: one for flights, one for stays."""

    def __init__(self, base_url: str, kind: Kind, merchant: str, session: Optional[requests.Session] = None,
                 timeout: int = 30, on_request=None):
        self.base = base_url.rstrip("/")
        self.kind = kind
        self.merchant = merchant
        self.name = "testworld"
        self.timeout = timeout
        self.http = session or requests.Session()
        # Called after every page load with {merchant, method, url, ms, status}. The console uses
        # it to show the page Loop is on and what the network actually cost.
        self.on_request = on_request
        self.last_url = ""

    # -- plumbing -------------------------------------------------------------
    def _fetch(self, method: str, path: str, **kw) -> str:
        started = time.perf_counter()
        url = f"{self.base}{path}"
        try:
            r = self.http.request(method, url, timeout=self.timeout, **kw)
        except requests.RequestException as e:
            # A site that is down, slow or gone is the supplier's failure, not a crash of ours:
            # the port has one error type for that, and everything above us already handles it.
            raise SupplierError(f"{self.merchant} did not answer ({type(e).__name__})") from e
        self.last_url = r.url
        if self.on_request:
            self.on_request({"merchant": self.merchant, "method": method, "url": r.url,
                             "ms": round((time.perf_counter() - started) * 1000),
                             "status": r.status_code, "html": r.text})
        if r.status_code >= 400:
            raise SupplierError(f"{self.merchant} answered {r.status_code} for {path}")
        return self._checked(r.text)

    def _get(self, path: str, **params) -> str:
        return self._fetch("GET", path, params=params)

    def _post(self, path: str, data: Mapping[str, str]) -> str:
        return self._fetch("POST", path, data=data)

    @staticmethod
    def _checked(html: str) -> str:
        low = html.lower()
        hit = next((s for s in HANDOFF_SIGNALS if s in low), None)
        if hit:
            raise HandoffNeeded(hit)
        return html

    # -- the port -------------------------------------------------------------
    def search(self, brief: Brief, destination: str) -> Sequence[Listing]:
        return (self._flights(brief, destination) if self.kind is Kind.FLIGHT
                else self._stays(brief, destination))

    def _flights(self, brief: Brief, destination: str) -> Sequence[Listing]:
        html = self._get("/search", to=destination, depart=brief.dates.start.isoformat(),
                         **{"from": brief.origin, "return": brief.dates.end.isoformat()})
        out = []
        for row in FLIGHT_ROW.findall(html):
            airline = (AIRLINE.search(row) or [None, ""])[1] if AIRLINE.search(row) else ""
            overnight = "overnight" in row.lower()
            when = TIMES.search(row)
            legs = STOPS.search(row)
            detail = " · ".join(x for x in [
                re.sub(r"\s+", " ", when.group(1)).replace("<sup>+1</sup>", " (+1 day)").strip() if when else "",
                re.sub(r"\s+", " ", legs.group(1)).strip() if legs else "",
                "overnight layover" if overnight else "",
            ] if x)
            for dest, ref, fare, fare_name, price in FARE_LINK.findall(row):
                out.append(Listing(
                    supplier=self.name, merchant=self.merchant, kind=Kind.FLIGHT, ref=ref,
                    destination=dest, advertised=Money.of(price), variant=fare,
                    label=f"{airline} {ref} · {fare_name}", detail=detail,
                    carry_on_included=(fare == "main"), overnight_layover=overnight,
                ))
        return tuple(out)

    def _stays(self, brief: Brief, destination: str) -> Sequence[Listing]:
        html = self._get("/search", city=destination, checkin=brief.dates.start.isoformat(),
                         checkout=brief.dates.end.isoformat(), guests=brief.travellers)
        out = []
        for card in HOTEL_CARD.findall(html):
            ref = HOTEL_REF.search(card)
            if not ref:
                continue
            cancel = CANCEL_BY.search(card)
            nights = NIGHTS_PRICE.search(card)
            name = HOTEL_NAME.search(card)
            rating, safety = RATING.search(card), SAFETY.search(card)
            out.append(Listing(
                supplier=self.name, merchant=self.merchant, kind=Kind.STAY, ref=ref.group(1),
                destination=destination,
                advertised=Money.of(nights.group(1)) if nights else Money.zero(),
                label=(name.group(1).strip() if name else ref.group(1)),
                private_room="Private room" in card,
                cancel_until=_date_near(cancel.group(1), int(cancel.group(2)), brief.dates.start) if cancel else None,
                rating=float(rating.group(1)) if rating else None,
                safety=float(safety.group(1)) if safety else None,
            ))
        return tuple(out)

    def quote(self, listing: Listing, brief: Brief) -> Offer:
        """Open the real checkout page and read the number that will actually be charged."""
        return (self._quote_flight(listing, brief) if listing.kind is Kind.FLIGHT
                else self._quote_stay(listing, brief))

    def _quote_flight(self, listing: Listing, brief: Brief) -> Offer:
        html = self._get("/checkout", to=listing.destination, flight=listing.ref, fare=listing.variant)
        total = FLIGHT_TOTAL.search(html)
        if not total:
            raise SupplierError(f"no total on the checkout page for {listing.ref}")
        amount = Money.of(total.group(1))
        extras: dict[str, bool] = {}
        # The page ticks some add-ons for us. We do not take any the owner did not ask for,
        # and we write down what we turned away so the screen can explain the difference.
        declined = {}
        for name, price, attrs, label in ADDON.findall(html):
            if name != "carry_on" and "checked" in attrs:
                # the label reads "TripGuard travel insurance · $39.00"; keep the name, drop the price
                pretty = (label or "").split("·")[0].strip() or name.replace("_", " ")
                declined[pretty] = str(Money.of(price))
        bag = CARRY_ON.search(html)
        carry_on = listing.carry_on_included
        if brief.carry_on and not carry_on and bag:
            # the advertised Basic fare excludes the bag the owner asked for: add it at its page price
            amount = amount + Money.of(bag.group(1))
            extras["carry_on"] = True
            carry_on = True
        return Offer(supplier=self.name, merchant=self.merchant, kind=Kind.FLIGHT, ref=listing.ref,
                     destination=listing.destination, total=amount, label=listing.label,
                     variant=listing.variant, source=self.last_url, detail=listing.detail,
                     carry_on_included=carry_on, overnight_layover=listing.overnight_layover,
                     extras=extras, declined=declined)

    def _quote_stay(self, listing: Listing, brief: Brief) -> Offer:
        wanted = self._rate_for(listing, brief)
        html = self._get("/checkout", city=listing.destination, stay=listing.ref, rate=wanted)
        totals = {name: DATA_TOTAL.search(attrs) for name, attrs in RATE_RADIO.findall(html)}
        if not totals:
            raise SupplierError(f"no rates on the checkout page for {listing.ref}")
        # A room may not offer the rate the owner wants (a dorm bed is non-refundable, full stop).
        # Report what this room really is and let the policy reject it; an adapter does not judge.
        rate = wanted if wanted in totals else ("flex" if "flex" in totals else next(iter(totals)))
        found = totals[rate]
        # The cancellation date belongs to the rate we picked, so read it from this checkout page.
        # The search card advertises the room's cheapest rate, which is often the non-refundable one.
        cancel = None
        if rate != "nonref":
            on_page = CANCEL_BY.search(html)
            cancel = (_date_near(on_page.group(1), int(on_page.group(2)), brief.dates.start)
                      if on_page else listing.cancel_until)
        return Offer(supplier=self.name, merchant=self.merchant, kind=Kind.STAY, ref=listing.ref,
                     destination=listing.destination, total=Money.of(found.group(1)),
                     label=listing.label, variant=rate, source=self.last_url,
                     detail=" · ".join(x for x in [
                         "Private room" if listing.private_room else "Shared dorm",
                         f"{brief.dates.nights} nights",
                         f"rated {listing.rating}/10" if listing.rating else "",
                         f"free cancellation until {cancel.day} {cancel:%b}" if cancel
                         else "non-refundable",
                     ] if x),
                     private_room=listing.private_room,
                     cancel_until=cancel, rating=listing.rating, safety=listing.safety, extras={})

    def _rate_for(self, listing: Listing, brief: Brief) -> str:
        """Pick the rate the owner asked for. The page pre-checks the non-refundable one; ignore that."""
        if listing.variant:
            return listing.variant
        return "flex" if brief.refundable_stay else "nonref"

    def required_fields(self) -> frozenset[str]:
        return (frozenset({"first_name", "last_name", "email", "date_of_birth", "gender"})
                if self.kind is Kind.FLIGHT else
                frozenset({"first_name", "last_name", "email", "phone"}))

    def book(self, offer: Offer, traveller: Mapping[str, str]) -> Booking:
        form = dict(traveller)
        if offer.kind is Kind.FLIGHT:
            form.update(to=offer.destination, flight=offer.ref,
                        fare="main" if offer.carry_on_included and not offer.extras.get("carry_on") else "basic")
            if offer.extras.get("carry_on"):
                form["carry_on"] = "on"
        else:
            form.update(city=offer.destination, stay=offer.ref,
                        rate="nonref" if offer.cancel_until is None else "flex")
        html = self._post("/book", form)
        if DECLINED.search(html):
            raise PaymentDeclined(f"{self.merchant} declined the card for {offer.total}")
        conf = CONFIRMATION.search(html) or CONF_CODE.search(html)
        if not conf:
            raise SupplierError(f"{self.merchant} did not return a confirmation")
        charged = CHARGED.search(html)
        return Booking(merchant=self.merchant, ref=offer.ref, confirmation=conf.group(1).strip(),
                       charged=Money.of(charged.group(1)) if charged else offer.total,
                       destination=offer.destination)

    def bookings(self) -> Sequence[Booking]:
        """What the merchant has on record for us, read from its own trips page."""
        html = self._get("/trips")
        out = []
        for item, conf, total in TRIP_ROW.findall(html):
            destination = item.split(":")[0] if ":" in item else ""
            ref = item.split(":")[1] if item.count(":") >= 1 else item
            out.append(Booking(merchant=self.merchant, ref=ref, confirmation=conf,
                               charged=Money.of(total), destination=destination))
        return tuple(out)


def flights(base_url: str, **kw) -> TestWorldSupplier:
    return TestWorldSupplier(base_url, Kind.FLIGHT, "SkyHarbor", **kw)


def stays(base_url: str, **kw) -> TestWorldSupplier:
    return TestWorldSupplier(base_url, Kind.STAY, "StayNest", **kw)
