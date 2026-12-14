"""The contract every supplier must honour, run against the fake and the real sites alike.

Add a supplier to CASES and it has to pass all of this before the agent may use it. Duffel
will be a third and fourth entry here, not a rewrite. A supplier that cannot be made to
misbehave on demand (a real API usually cannot) declares so, and those cases skip rather
than quietly passing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Optional

import pytest

from conftest import CHECK_IN, CHECK_OUT, reset_sites
from loop.adapters.fake import FakeSupplier, flight_listing, stay_listing
from loop.adapters import testworld
from loop.core.money import Money
from loop.core.traveller import KNOWN_FIELDS, Traveller
from loop.core.trip import Brief, DateRange, Kind
from loop.ports.supplier import Booking, HandoffNeeded, Listing, PaymentDeclined, already_booked

OWNER = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com",
                  phone="+10000000000", date_of_birth="1998-01-01", gender="M", address="1 Market St")


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("SAN",), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


@dataclass
class Case:
    """One supplier, plus whatever it can be made to do."""

    make: Callable[[], object]
    reset: Callable[[], None] = lambda: None
    make_declining: Optional[Callable[[], object]] = None
    make_handoff: Optional[Callable[[], object]] = None


# --------------------------------------------------------------------------- the suppliers
def _fake_flights(**kw) -> FakeSupplier:
    return FakeSupplier(merchant="SkyHarbor", kind=Kind.FLIGHT,
                        listings=(flight_listing(), flight_listing(ref="SH310", advertised="149", carry_on=False)),
                        needs=frozenset({"first_name", "last_name", "email", "date_of_birth"}), **kw)


def _fake_stays(**kw) -> FakeSupplier:
    return FakeSupplier(merchant="StayNest", kind=Kind.STAY,
                        listings=(stay_listing(cancel_until=date(2027, 3, 9)),),
                        needs=frozenset({"first_name", "last_name", "email", "phone"}), **kw)


CASES = {
    "fake-flights": lambda sites: Case(
        make=_fake_flights,
        make_declining=lambda: _fake_flights(decline=True),
        make_handoff=lambda: _fake_flights(handoff_signal="captcha")),
    "fake-stays": lambda sites: Case(
        make=_fake_stays,
        make_declining=lambda: _fake_stays(decline=True),
        make_handoff=lambda: _fake_stays(handoff_signal="captcha")),
    "testworld-flights": lambda sites: Case(
        make=lambda: testworld.flights(sites["flights"]),
        reset=lambda: reset_sites(sites),
        make_declining=lambda: (reset_sites(sites, "card_decline"), testworld.flights(sites["flights"]))[1]),
    "testworld-stays": lambda sites: Case(
        make=lambda: testworld.stays(sites["stays"]),
        reset=lambda: reset_sites(sites)),
}


@pytest.fixture(params=sorted(CASES))
def case(request, sites) -> Case:
    built = CASES[request.param](sites)
    built.reset()
    return built


@pytest.fixture
def supplier(case):
    return case.make()


# --------------------------------------------------------------------------- the contract
def test_search_returns_listings_for_the_destination(supplier):
    listings = supplier.search(a_brief(), "SAN")
    assert listings, "a supplier must return something for a destination it serves"
    assert all(isinstance(l, Listing) and l.destination == "SAN" for l in listings)
    assert all(l.merchant == supplier.merchant and l.kind is supplier.kind for l in listings)


def test_every_listing_has_a_price_and_a_label(supplier):
    for l in supplier.search(a_brief(), "SAN"):
        assert l.advertised > Money.zero(), f"{l.ref} advertised nothing"
        assert l.label and l.ref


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
    booking = supplier.book(offer, OWNER.minimal_for(supplier.required_fields()))
    assert booking.charged == offer.total


def test_required_fields_are_real_fields_and_not_everything(supplier):
    needs = supplier.required_fields()
    assert needs and set(needs) <= set(KNOWN_FIELDS)
    assert "address" not in needs, "no merchant here needs a home address"


def test_a_booking_is_visible_to_the_merchant_afterwards(supplier):
    """Crash recovery asks the merchant, never our own notes."""
    assert already_booked(supplier) is None
    offer = supplier.quote(supplier.search(a_brief(), "SAN")[0], a_brief())
    made = supplier.book(offer, OWNER.minimal_for(supplier.required_fields()))
    found = already_booked(supplier, destination="SAN")
    assert isinstance(found, Booking) and found.confirmation == made.confirmation
    assert found.charged == offer.total


def test_a_decline_leaves_no_booking_behind(case):
    if case.make_declining is None:
        pytest.skip("this supplier cannot be made to decline on demand")
    s = case.make_declining()
    offer = s.quote(s.search(a_brief(), "SAN")[0], a_brief())
    with pytest.raises(PaymentDeclined):
        s.book(offer, OWNER.minimal_for(s.required_fields()))
    assert s.bookings() == ()


def test_a_page_needing_a_human_is_raised_not_guessed_at(case):
    if case.make_handoff is None:
        pytest.skip("this supplier cannot be made to show a CAPTCHA on demand")
    s = case.make_handoff()
    with pytest.raises(HandoffNeeded):
        s.quote(s.search(a_brief(), "SAN")[0], a_brief())


# --------------------------------------------------------------------------- the premise
def test_checkout_fees_make_the_advertised_price_a_lie():
    s = _fake_flights(checkout_fees=Money.of("70"))
    listing = s.search(a_brief(), "SAN")[0]
    assert listing.advertised == Money.of("164")
    assert s.quote(listing, a_brief()).total == Money.of("234"), "the project exists because of this gap"


def test_a_price_can_change_between_two_looks():
    s = _fake_flights(price_change_after=2, price_change_by=Money.of("31"))
    listing = s.search(a_brief(), "SAN")[0]
    assert s.quote(listing, a_brief()).total == Money.of("164")
    assert s.quote(listing, a_brief()).total == Money.of("195")


def test_only_the_required_details_reach_the_merchant():
    s = _fake_stays()
    offer = s.quote(s.search(a_brief(), "SAN")[0], a_brief())
    s.book(offer, OWNER.minimal_for(s.required_fields()))
    sent = set(s.payloads[0])
    assert sent == {"first_name", "last_name", "email", "phone"}
    assert "date_of_birth" not in sent and "address" not in sent
