"""The contract every supplier must honour: our test sites today, Duffel tomorrow.

Add a supplier to SUPPLIERS and it has to pass all of this before the agent may use it.
That is how a new booking source stops being a rewrite and becomes an afternoon.
"""
from __future__ import annotations

from datetime import date

import pytest

from conftest import CHECK_IN, CHECK_OUT
from loop.adapters.fake import FakeSupplier, flight_listing, stay_listing
from loop.core.money import Money
from loop.core.traveller import KNOWN_FIELDS, Traveller
from loop.core.trip import Brief, DateRange, Kind
from loop.ports.supplier import Booking, HandoffNeeded, Listing, PaymentDeclined, already_booked

TRAVELLER = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com",
                      phone="+10000000000", date_of_birth="1998-01-01", gender="M", address="1 Market St")


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("SAN",), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


def fake_flights(**kw) -> FakeSupplier:
    return FakeSupplier(merchant="SkyHarbor", kind=Kind.FLIGHT,
                        listings=(flight_listing(), flight_listing(ref="SH310", advertised="149", carry_on=False)),
                        needs=frozenset({"first_name", "last_name", "email", "date_of_birth"}), **kw)


def fake_stays(**kw) -> FakeSupplier:
    return FakeSupplier(merchant="StayNest", kind=Kind.STAY,
                        listings=(stay_listing(cancel_until=date(2027, 3, 9)),),
                        needs=frozenset({"first_name", "last_name", "email", "phone"}), **kw)


SUPPLIERS = [pytest.param(fake_flights, id="fake-flights"), pytest.param(fake_stays, id="fake-stays")]


@pytest.fixture(params=SUPPLIERS)
def supplier(request):
    return request.param()


# --------------------------------------------------------------------------- the contract
def test_search_returns_listings_for_the_destination(supplier):
    listings = supplier.search(a_brief(), "SAN")
    assert listings, "a supplier must return something for a destination it serves"
    assert all(isinstance(l, Listing) and l.destination == "SAN" for l in listings)
    assert all(l.merchant == supplier.merchant and l.kind is supplier.kind for l in listings)


def test_search_is_empty_for_a_destination_it_does_not_serve(supplier):
    assert supplier.search(a_brief(destinations=("ZZZ",)), "ZZZ") == ()


def test_listing_keys_are_unique(supplier):
    keys = [l.key for l in supplier.search(a_brief(), "SAN")]
    assert len(keys) == len(set(keys))


def test_quote_describes_the_same_thing_as_the_listing(supplier):
    listing = supplier.search(a_brief(), "SAN")[0]
    offer = supplier.quote(listing, a_brief())
    assert (offer.merchant, offer.ref, offer.destination, offer.kind) == \
           (listing.merchant, listing.ref, listing.destination, listing.kind)


def test_quote_is_the_price_that_will_be_charged(supplier):
    """The advertised price is a claim; the quote is the commitment."""
    listing = supplier.search(a_brief(), "SAN")[0]
    offer = supplier.quote(listing, a_brief())
    booking = supplier.book(offer, TRAVELLER.minimal_for(supplier.required_fields()))
    assert booking.charged == offer.total


def test_required_fields_are_real_fields_and_not_everything(supplier):
    needs = supplier.required_fields()
    assert needs and set(needs) <= set(KNOWN_FIELDS)
    assert "address" not in needs or supplier.kind is not Kind.FLIGHT


def test_a_booking_is_visible_to_the_merchant_afterwards(supplier):
    """Crash recovery asks the merchant, never our own notes."""
    assert already_booked(supplier) is None
    offer = supplier.quote(supplier.search(a_brief(), "SAN")[0], a_brief())
    made = supplier.book(offer, TRAVELLER.minimal_for(supplier.required_fields()))
    found = already_booked(supplier, destination="SAN")
    assert isinstance(found, Booking) and found.confirmation == made.confirmation


def test_a_decline_leaves_no_booking_behind(supplier):
    s = type(supplier)(merchant=supplier.merchant, kind=supplier.kind, listings=supplier.listings,
                       needs=supplier.required_fields(), decline=True)
    offer = s.quote(s.search(a_brief(), "SAN")[0], a_brief())
    with pytest.raises(PaymentDeclined):
        s.book(offer, TRAVELLER.minimal_for(s.required_fields()))
    assert s.bookings() == ()


def test_a_page_needing_a_human_is_raised_not_guessed_at(supplier):
    s = type(supplier)(merchant=supplier.merchant, kind=supplier.kind, listings=supplier.listings,
                       needs=supplier.required_fields(), handoff_signal="captcha")
    with pytest.raises(HandoffNeeded) as e:
        s.quote(s.search(a_brief(), "SAN")[0], a_brief())
    assert e.value.signal == "captcha"


# --------------------------------------------------------------------------- the premise
def test_checkout_fees_make_the_advertised_price_a_lie():
    s = fake_flights(checkout_fees=Money.of("70"))
    listing = s.search(a_brief(), "SAN")[0]
    offer = s.quote(listing, a_brief())
    assert listing.advertised == Money.of("164")
    assert offer.total == Money.of("234"), "the whole project exists because of this gap"


def test_a_price_can_change_between_two_looks():
    s = fake_flights(price_change_after=2, price_change_by=Money.of("31"))
    listing = s.search(a_brief(), "SAN")[0]
    assert s.quote(listing, a_brief()).total == Money.of("164")
    assert s.quote(listing, a_brief()).total == Money.of("195")


def test_only_the_required_details_reach_the_merchant():
    s = fake_stays()
    offer = s.quote(s.search(a_brief(), "SAN")[0], a_brief())
    s.book(offer, TRAVELLER.minimal_for(s.required_fields()))
    sent = set(s.payloads[0])
    assert sent == {"first_name", "last_name", "email", "phone"}
    assert "date_of_birth" not in sent and "address" not in sent
