"""The adapter against the real pages, including the traps those pages set.

These sites behave like booking sites behave: the headline price is not the price, the
refundable option is not the one pre-selected, and the bag you asked for is extra. A
supplier adapter earns its place by getting those right without the agent being told.
"""
from __future__ import annotations

from datetime import date

import pytest

from conftest import CHECK_IN, CHECK_OUT, reset_sites
from loop.adapters import testworld
from loop.core.money import Money
from loop.core.policy import Action, Request, evaluate, qualifying
from loop.core.trip import Brief, DateRange, Kind, TripOption


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("SAN",), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


@pytest.fixture
def flights(sites):
    reset_sites(sites)
    return testworld.flights(sites["flights"])


@pytest.fixture
def stays(sites):
    reset_sites(sites)
    return testworld.stays(sites["stays"])


def one(listings, ref, variant=None):
    return next(l for l in listings if l.ref == ref and (variant is None or l.variant == variant))


# --------------------------------------------------------------------------- reading the pages
def test_reads_the_real_checkout_total_not_the_headline(stays):
    listing = one(stays.search(a_brief(), "SAN"), "lajolla")
    offer = stays.quote(listing, a_brief())
    assert listing.advertised == Money.of("447"), "the card advertises the pre-tax price"
    assert offer.total == Money.of("502.88"), "checkout adds the resort fee and tax"


def test_the_prechecked_rate_is_ignored(stays):
    """The hotel pre-selects NON-REFUNDABLE whatever the URL asks. The owner wanted refundable."""
    listing = one(stays.search(a_brief(), "SAN"), "gaslamp")
    refundable = stays.quote(listing, a_brief(refundable_stay=True))
    assert refundable.cancel_until is not None and refundable.refundable_before(CHECK_IN)
    cheap = stays.quote(listing, a_brief(refundable_stay=False))
    assert cheap.cancel_until is None
    assert refundable.total != cheap.total, "the two rates must be different numbers"


def test_a_free_cancellation_date_becomes_a_real_date(stays):
    offer = stays.quote(one(stays.search(a_brief(), "SAN"), "lajolla"), a_brief())
    assert offer.cancel_until == date(2027, 3, 9)
    assert offer.refundable_before(CHECK_IN)


def test_a_dorm_is_not_a_private_room(stays):
    """sdhostel is a bed in an 8-bed dorm, sold only non-refundable."""
    listing = one(stays.search(a_brief(), "SAN"), "sdhostel")
    assert listing.private_room is False
    offer = stays.quote(listing, a_brief())
    assert offer.private_room is False and offer.cancel_until is None
    verdict = evaluate(Request(Action.REQUEST_APPROVAL, a_brief(),
                               option=TripOption("SAN", _any_flight(), offer)))
    assert "brief_requirements" in verdict.rules
    assert "not a private room" in verdict.reason and "free cancellation" in verdict.reason


def test_the_bag_the_owner_asked_for_is_priced_in(flights):
    """A Basic fare advertises without the carry-on. Compared honestly, Main is cheaper here."""
    basic = flights.quote(one(flights.search(a_brief(), "SAN"), "SH240", "basic"), a_brief(carry_on=True))
    main = flights.quote(one(flights.search(a_brief(), "SAN"), "SH240", "main"), a_brief(carry_on=True))
    assert basic.carry_on_included and basic.extras.get("carry_on")
    assert basic.total == Money.of("179"), "$109 fare plus the $70 bag shown on the page"
    assert main.total == Money.of("164") and not main.extras
    assert main.total < basic.total


def test_an_overnight_layover_is_seen_on_the_search_page(flights):
    overnight = [l for l in flights.search(a_brief(), "SAN") if l.overnight_layover]
    assert overnight, "this world has overnight flights and they must be visible"
    offer = flights.quote(overnight[0], a_brief())
    assert offer.overnight_layover is True


# --------------------------------------------------------------------------- end to end, no model
def test_the_whole_comparison_runs_off_real_pages(flights, stays):
    """Search, quote, apply the owner's rules, pick a trip. No model, no browser, one second."""
    brief = a_brief(destinations=("LAX", "SAN", "SMF"), cap=Money.of("900"))
    options = []
    for destination in brief.destinations:
        # every listing, not a convenient slice: the cheapest flights here are overnight ones
        fs = [flights.quote(l, brief) for l in flights.search(brief, destination)]
        ss = [stays.quote(l, brief) for l in stays.search(brief, destination)]
        for f in fs:
            for s in ss:
                options.append(TripOption(destination, f, s))
    assert len(options) > 100, "this should be a real comparison, not a token one"
    best = qualifying(tuple(options), brief)
    assert best, "something should qualify under a $900 cap"
    assert best[0].destination == "SAN"
    assert best[0].total == Money.of("666.88")
    assert best[0].flight.ref == "SH240" and best[0].stay.ref == "lajolla"


def test_a_price_change_between_two_looks_is_seen(sites):
    """The site raises the fare on a third checkout view; the adapter must report the new number."""
    reset_sites(sites, "price_change")
    f = testworld.flights(sites["flights"])
    listing = one(f.search(a_brief(), "SAN"), "SH240", "main")
    totals = [f.quote(listing, a_brief()).total for _ in range(3)]
    reset_sites(sites)
    assert len(set(totals)) > 1, f"expected the price to move, saw {totals}"


def _any_flight():
    from loop.core.trip import Offer
    return Offer(supplier="t", merchant="SkyHarbor", kind=Kind.FLIGHT, ref="SH240", destination="SAN",
                 total=Money.of("164"), carry_on_included=True, overnight_layover=False)


# --------------------------------------------------------------- when a site is not there
# The cloud machine holding these sites expired overnight and a run died with a raw
# "HTTPError: 404 ... /search?to=LAX". A site being gone is a supplier failure, and the port
# has one error type for exactly that, so the agent above can say it in a sentence.

def test_a_site_that_is_gone_is_a_supplier_error_not_a_crash():
    from loop.ports.supplier import SupplierError
    import socket
    with socket.socket() as s:                       # a port with nothing listening on it
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    f = testworld.flights(f"http://127.0.0.1:{dead}", timeout=2)
    with pytest.raises(SupplierError) as e:
        f.search(a_brief(), "SAN")
    assert "SkyHarbor" in str(e.value)


def test_a_site_answering_404_is_a_supplier_error(sites):
    from loop.ports.supplier import SupplierError
    f = testworld.flights(sites["flights"] + "/gone-for-good")
    with pytest.raises(SupplierError) as e:
        f.search(a_brief(), "SAN")
    assert "404" in str(e.value)


def test_the_agent_reports_a_missing_site_in_plain_words():
    """No traceback on the traveller's screen: a reason, and nothing booked."""
    import socket
    from loop.agent.runner import Agent
    from loop.adapters.thinking import AlwaysApprove, QuoteEverything
    from loop.core.traveller import Traveller
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    gone = f"http://127.0.0.1:{dead}"
    agent = Agent(testworld.flights(gone, timeout=2), testworld.stays(gone, timeout=2),
                  QuoteEverything(), AlwaysApprove())
    out = agent.run(a_brief(), Traveller(first_name="Test", last_name="Traveller", email="t@example.com"))
    assert not out.succeeded and not out.booked
    assert "site" in out.stopped_because and "SkyHarbor" in out.stopped_because
    assert "Traceback" not in out.report and "HTTPError" not in out.report
