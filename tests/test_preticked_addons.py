"""The page ticks add-ons for you. Loop does not pay for them, and now it says so.

This is the gap that made the console look wrong: SkyHarbor's checkout pre-ticks $39 of
travel insurance, so a person reading the page sees $203.00 while the agent approves
$164.00. Both numbers are right. The screen has to explain which is which.
"""
from __future__ import annotations

import pytest
import requests

from conftest import CHECK_IN, CHECK_OUT, reset_sites
from loop.adapters import testworld
from loop.core.money import Money
from loop.core.traveller import Traveller
from loop.core.trip import Brief, DateRange

OWNER = Traveller(first_name="V", last_name="S", email="o@example.com", phone="+15550000000",
                  date_of_birth="1998-01-01", gender="M")


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("SAN",), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


@pytest.fixture
def flights(sites):
    reset_sites(sites)
    return testworld.flights(sites["flights"])


def one(listings, ref, variant):
    return next(l for l in listings if l.ref == ref and l.variant == variant)


def test_the_page_tries_to_sell_insurance_and_loop_declines_it(flights):
    offer = flights.quote(one(flights.search(a_brief(), "SAN"), "SH240", "main"), a_brief())
    assert offer.total == Money.of("164.00"), "the fare, without the pre-ticked extra"
    assert offer.declined, "the refusal has to be visible, or the screen looks wrong"
    name, price = next(iter(offer.declined.items()))
    assert name == "TripGuard travel insurance" and price == "$39.00"
    assert "$" not in name, "the name is the thing, the price is the price"


def test_the_site_charges_only_what_loop_approved(flights, sites):
    """The real test: what the merchant's own ledger says it took."""
    offer = flights.quote(one(flights.search(a_brief(), "SAN"), "SH240", "main"), a_brief())
    flights.book(offer, OWNER.minimal_for(flights.required_fields()))
    ledger = requests.get(f"{sites['flights']}/api/state",
                          headers={"X-Admin-Token": sites["token"]}, timeout=20).json()["bookings"]
    assert len(ledger) == 1
    assert Money.of(str(ledger[0]["total"])) == Money.of("164.00"), "no $39 insurance was charged"
    assert not ledger[0].get("extras", {}).get("insurance")
    reset_sites(sites)


def test_a_declined_extra_is_not_treated_as_an_accepted_one(flights):
    """Refusing an add-on must not trip the guard that exists to catch accepted ones."""
    from loop.core.policy import Action, Request, evaluate
    from loop.core.trip import TripOption
    offer = flights.quote(one(flights.search(a_brief(), "SAN"), "SH240", "main"), a_brief())
    stay = testworld.stays.__self__ if False else None          # not needed; flight alone is enough
    verdict = evaluate(Request(Action.REQUEST_APPROVAL, a_brief(), offer=offer))
    assert "brief_requirements" not in verdict.rules, verdict.reason
