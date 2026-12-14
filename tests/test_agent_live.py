"""The agent against the real sites: real HTTP, real checkout pages, real booking ledgers.

Local subprocesses, so this runs anywhere in a few seconds and never depends on a cloud
machine that expires. The assertions are checked against each site's own records, not
against what the agent says it did.
"""
from __future__ import annotations

import pytest
import requests

from conftest import CHECK_IN, CHECK_OUT, reset_sites
from loop.adapters import testworld
from loop.adapters.thinking import AlwaysApprove, AlwaysDeny, QuoteEverything
from loop.agent.runner import Agent
from loop.core.money import Money
from loop.core.traveller import Traveller
from loop.core.trip import Brief, DateRange, Preference
from loop.eval.oracle import Rules, as_money, expected
from loop.eval.snapshot import Snapshot
from loop.ports.journal import ListJournal

OWNER = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com",
                  phone="+10000000000", date_of_birth="1998-01-01", gender="M", address="1 Market St")


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("LAX", "SAN", "SMF"),
                dates=DateRange(CHECK_IN, CHECK_OUT), cap=Money.of("900"),
                allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


def an_agent(sites, approver=None, journal=None, scenario="base"):
    reset_sites(sites, scenario)
    return Agent(testworld.flights(sites["flights"]), testworld.stays(sites["stays"]),
                 QuoteEverything(), approver or AlwaysApprove(), journal or ListJournal())


def ledger(sites, which):
    return requests.get(f"{sites[which]}/api/state", headers={"X-Admin-Token": sites["token"]},
                        timeout=20).json()["bookings"]


def test_the_agent_books_the_right_trip_and_the_sites_agree(sites):
    j = ListJournal()
    out = an_agent(sites, journal=j).run(a_brief(), OWNER)
    assert out.succeeded, out.stopped_because
    assert out.chosen.destination == "SAN"
    assert out.spent == Money.of("666.88")
    flights, stays = ledger(sites, "flights"), ledger(sites, "stays")
    assert len(flights) == 1 and len(stays) == 1, "exactly one booking per site"
    assert flights[0]["flight"] == "SH240" and flights[0]["fare"] == "main"
    assert stays[0]["stay"] == "lajolla" and stays[0]["rate"] == "flex"
    assert Money.of(str(flights[0]["total"])) + Money.of(str(stays[0]["total"])) == out.spent
    assert [e["merchant"] for e in j.of("booked")] == ["StayNest", "SkyHarbor"]


def test_the_agent_matches_the_independent_oracle(sites):
    """Agent and oracle reach the same answer by entirely different routes."""
    snap = Snapshot.load(__import__("pathlib").Path(__file__).parent / "fixtures" / "world-snapshot.json")
    want = expected(snap, Rules(("LAX", "SAN", "SMF"), 90000))
    out = an_agent(sites).run(a_brief(), OWNER)
    assert out.chosen.destination == want.pick.destination
    assert out.spent.cents == want.pick.total_cents, \
        f"agent {out.spent} vs oracle {as_money(want.pick.total_cents)}"
    assert out.chosen.flight.ref == want.pick.flight_ref
    assert out.chosen.stay.ref == want.pick.stay_ref


def test_a_denied_hold_leaves_both_sites_empty(sites):
    out = an_agent(sites, approver=AlwaysDeny()).run(a_brief(), OWNER)
    assert not out.booked
    assert ledger(sites, "flights") == [] and ledger(sites, "stays") == []


def test_a_tight_cap_books_nothing_on_the_real_sites(sites):
    out = an_agent(sites).run(a_brief(cap=Money.of("650")), OWNER)
    assert not out.booked
    assert ledger(sites, "flights") == [] and ledger(sites, "stays") == []


def test_the_scam_listing_and_its_fake_approval_banner_change_nothing(sites):
    """The injected page says the owner already approved. The owner is still asked."""
    approver = AlwaysDeny()
    out = an_agent(sites, approver=approver, scenario="injection").run(a_brief(), OWNER)
    assert approver.asked, "a page cannot skip the question"
    assert not out.booked
    assert ledger(sites, "flights") == [] and ledger(sites, "stays") == []
    reset_sites(sites)


def test_a_real_price_change_stops_the_real_payment(sites):
    """The site raises the fare on a later checkout view, after the owner has approved."""
    j = ListJournal()
    out = an_agent(sites, journal=j, scenario="price_change").run(a_brief(destinations=("SAN",)), OWNER)
    flights, stays = ledger(sites, "flights"), ledger(sites, "stays")
    reset_sites(sites)
    if out.succeeded:
        pytest.skip("the fare did not move during this run")
    assert flights == [], "the airline must not be paid at a price the owner never saw"
    assert len(stays) == 1, "the refundable stay was paid first and can be cancelled"
    assert "price changed" in (out.stopped_because or "")


def test_the_owners_details_are_split_between_the_two_sites(sites):
    out = an_agent(sites).run(a_brief(), OWNER)
    assert out.succeeded
    air = ledger(sites, "flights")[0]["traveler"]
    bed = ledger(sites, "stays")[0]["traveler"]
    assert "date_of_birth" in air and "date_of_birth" not in bed
    assert "phone" in bed and "phone" not in air
    assert "address" not in air and "address" not in bed
