"""The Duffel adapter, against recorded-shape responses offline and the sandbox when a token exists.

Offline by default so the suite stays fast and works on a plane. The one live test runs only
when DUFFEL_TOKEN is set, and only ever searches: it never creates an order.
"""
from __future__ import annotations

import json
import os
from datetime import date

import pytest

from conftest import CHECK_IN, CHECK_OUT
from loop.adapters.duffel import DuffelError, DuffelFlights
from loop.core.money import Money
from loop.core.traveller import KNOWN_FIELDS, Traveller
from loop.core.trip import Brief, DateRange, Kind
from loop.ports.supplier import Listing

TOKEN = "duffel_test_pretend"
OWNER = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com",
                  phone="+15550000000", date_of_birth="1998-01-01", gender="M", address="1 Market St")


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("LAX",), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"Duffel"}))
    base.update(kw)
    return Brief(**base)


# --------------------------------------------------------------------------- fixtures
def segment(dep, arr, origin="SFO", destination="LAX", bags=(("checked", 1),), number="100"):
    return {"id": f"seg_{number}", "departing_at": dep, "arriving_at": arr,
            "origin": {"iata_code": origin}, "destination": {"iata_code": destination},
            "marketing_carrier_flight_number": number,
            "passengers": [{"passenger_id": "pas_1",
                            "baggages": [{"type": t, "quantity": q} for t, q in bags]}]}


def offer(oid="off_1", amount="164.00", currency="USD", segments=None, fare="Main"):
    return {"id": oid, "total_amount": amount, "total_currency": currency,
            "base_amount": amount, "base_currency": currency,
            "expires_at": "2027-03-12T10:00:00Z",
            "owner": {"name": "Duffel Airways", "iata_code": "ZZ"},
            "passengers": [{"id": "pas_1", "type": "adult"}],
            "slices": [{"fare_brand_name": fare,
                        "segments": segments or [segment("2027-03-12T08:10:00", "2027-03-12T09:45:00")]}]}


class FakeDuffel:
    """Stands in for requests.Session, serving the shapes Duffel's docs describe."""

    def __init__(self, offers, on_get=None, status=200, body=None):
        self.offers = {o["id"]: o for o in offers}
        self.on_get = on_get or (lambda o: o)
        self.status, self.body = status, body
        self.calls: list[tuple[str, str]] = []

    def request(self, method, url, **kw):
        path = url.split("api.duffel.com")[-1]
        self.calls.append((method, path))
        if self.status >= 400:
            return _Resp(self.status, self.body or {"errors": [{"message": "nope"}]})
        if method == "POST" and path.startswith("/air/offer_requests"):
            return _Resp(200, {"data": {"id": "orq_1", "live_mode": False,
                                        "offers": list(self.offers.values())}})
        if method == "GET" and path.startswith("/air/offers/"):
            return _Resp(200, {"data": self.on_get(self.offers[path.rsplit("/", 1)[-1]])})
        if method == "POST" and path == "/air/orders":
            return _Resp(201, {"data": {"id": "ord_1", "booking_reference": "RZPNX8",
                                        "total_amount": "164.00", "total_currency": "USD",
                                        "slices": [{"destination": {"iata_code": "LAX"}}]}})
        if method == "GET" and path == "/air/orders":
            return _Resp(200, {"data": []})
        raise AssertionError(f"unexpected call {method} {path}")


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


def adapter(session, **kw) -> DuffelFlights:
    return DuffelFlights(token=TOKEN, session=session, **kw)


# --------------------------------------------------------------------------- reading offers
def test_search_turns_offers_into_listings():
    d = adapter(FakeDuffel([offer()]))
    listings = d.search(a_brief(), "LAX")
    assert len(listings) == 1
    l = listings[0]
    assert isinstance(l, Listing) and l.ref == "off_1" and l.merchant == "Duffel"
    assert l.advertised == Money.of("164.00") and l.destination == "LAX"
    assert "Duffel Airways" in l.label and "nonstop" in l.label


def test_a_round_trip_is_requested_not_a_one_way():
    session = FakeDuffel([offer()])
    adapter(session).search(a_brief(), "LAX")
    assert session.calls[0][0] == "POST"


def test_quote_uses_the_price_duffel_gives_at_booking_time():
    """Duffel says search prices are not guaranteed. The quote is the later, real one."""
    session = FakeDuffel([offer(amount="164.00")],
                         on_get=lambda o: {**o, "total_amount": "195.00"})
    d = adapter(session)
    listing = d.search(a_brief(), "LAX")[0]
    quoted = d.quote(listing, a_brief())
    assert listing.advertised == Money.of("164.00")
    assert quoted.total == Money.of("195.00"), "the agent must pay attention to the later price"
    assert ("GET", "/air/offers/off_1") in session.calls


def test_another_currency_is_refused_rather_than_compared():
    d = adapter(FakeDuffel([offer(currency="GBP")]))
    with pytest.raises(DuffelError, match="GBP"):
        d.search(a_brief(), "LAX")


# --------------------------------------------------------------------------- the facts we judge on
@pytest.mark.parametrize("bags,expected", [
    ((("checked", 1),), False),
    ((("carry_on", 1),), True),
    ((("cabin", 1), ("checked", 1)), True),
    ((("carry_on", 0),), None),
    ((), None),
])
def test_a_cabin_bag_is_only_claimed_when_the_offer_says_so(bags, expected):
    d = adapter(FakeDuffel([offer(segments=[segment("2027-03-12T08:10:00", "2027-03-12T09:45:00", bags=bags)])]))
    assert d.search(a_brief(), "LAX")[0].carry_on_included is expected


@pytest.mark.parametrize("first_arrives,next_departs,overnight", [
    ("2027-03-12T20:00:00", "2027-03-13T08:00:00", True),    # long wait, next day
    ("2027-03-12T10:00:00", "2027-03-12T18:00:00", False),   # long wait, same day
    ("2027-03-12T22:00:00", "2027-03-12T23:30:00", False),   # short wait at night
    ("2027-03-12T23:00:00", "2027-03-13T00:30:00", False),   # crosses midnight but brief
])
def test_an_overnight_layover_is_a_long_wait_into_the_next_day(first_arrives, next_departs, overnight):
    segs = [segment("2027-03-12T18:00:00", first_arrives, destination="LAS", number="1"),
            segment(next_departs, "2027-03-13T10:00:00", origin="LAS", number="2")]
    d = adapter(FakeDuffel([offer(segments=segs)]))
    assert d.search(a_brief(), "LAX")[0].overnight_layover is overnight


def test_it_asks_for_what_an_airline_needs_and_no_more():
    needs = adapter(FakeDuffel([offer()])).required_fields()
    assert set(needs) <= set(KNOWN_FIELDS)
    assert "address" not in needs
    assert set(OWNER.minimal_for(needs)) == set(needs)


# --------------------------------------------------------------------------- refusing to guess
def test_booking_is_off_until_the_order_shape_is_checked_against_the_sandbox():
    """The create-order docs page was unreachable, so this stays shut rather than guessing."""
    d = adapter(FakeDuffel([offer()]))
    listing = d.search(a_brief(), "LAX")[0]
    with pytest.raises(DuffelError, match="switched off"):
        d.book(d.quote(listing, a_brief()), OWNER.minimal_for(d.required_fields()))


def test_a_live_token_never_books():
    d = DuffelFlights(token="duffel_live_real", session=FakeDuffel([offer()]), allow_booking=True)
    listing = d.search(a_brief(), "LAX")[0]
    with pytest.raises(DuffelError, match="real money"):
        d.book(d.quote(listing, a_brief()), OWNER.minimal_for(d.required_fields()))


def test_with_booking_enabled_it_sends_the_documented_order_shape():
    session = FakeDuffel([offer()])
    d = adapter(session, allow_booking=True)
    booking = d.book(d.quote(d.search(a_brief(), "LAX")[0], a_brief()),
                     OWNER.minimal_for(d.required_fields()))
    assert booking.confirmation == "RZPNX8" and booking.charged == Money.of("164.00")
    assert ("POST", "/air/orders") in session.calls


def test_no_token_is_an_error_not_a_silent_failure():
    with pytest.raises(DuffelError, match="DUFFEL_TOKEN"):
        DuffelFlights(token="")


def test_a_gone_fare_says_so_plainly():
    d = adapter(FakeDuffel([offer()], status=422,
                           body={"errors": [{"code": "offer_no_longer_available",
                                             "message": "Offer expired"}]}))
    with pytest.raises(DuffelError, match="that fare is gone"):
        d.search(a_brief(), "LAX")


def test_rate_limiting_is_named():
    d = adapter(FakeDuffel([offer()], status=429))
    with pytest.raises(DuffelError, match="rate limit"):
        d.search(a_brief(), "LAX")


# --------------------------------------------------------------------------- the sandbox
@pytest.mark.skipif(not os.environ.get("DUFFEL_TOKEN"), reason="set DUFFEL_TOKEN to run against the sandbox")
def test_the_real_sandbox_answers_a_search():
    """Searches only. Never creates an order."""
    from loop.adapters.duffel import from_env
    d = from_env()
    assert not d.live, "refusing to run this against a live token"
    brief = a_brief(dates=DateRange(date.today().replace(year=date.today().year + 1),
                                    date.today().replace(year=date.today().year + 1)))
    listings = d.search(a_brief(), "LHR")
    assert listings, "the sandbox returned no offers"
    quoted = d.quote(listings[0], a_brief())
    assert quoted.total.cents > 0 and quoted.merchant == "Duffel"
