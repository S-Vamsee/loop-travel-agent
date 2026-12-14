"""The loop end to end: no model, no network, no cloud machine. Milliseconds per case.

Every scenario the old build could only reproduce by running a four-minute pipeline and
clicking Allow by hand is a few lines here.
"""
from __future__ import annotations

from datetime import date

import pytest

from conftest import CHECK_IN, CHECK_OUT
from loop.adapters.fake import FakeSupplier, flight_listing, stay_listing
from loop.adapters.thinking import (AlwaysApprove, AlwaysDeny, ApproveUpTo, CheapestFew,
                                    NeverAnswers, QuoteEverything, ScriptedBrain)
from loop.agent.runner import Agent
from loop.core.money import Money
from loop.core.traveller import Traveller
from loop.core.trip import Brief, DateRange, Kind
from loop.ports.journal import ListJournal
from loop.ports.supplier import Booking

OWNER = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com",
                  phone="+10000000000", date_of_birth="1998-01-01", gender="M", address="1 Market St")
CANCEL_IN_TIME = date(2027, 3, 9)


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("SAN",), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


def airline(**kw) -> FakeSupplier:
    return FakeSupplier(
        merchant="SkyHarbor", kind=Kind.FLIGHT,
        listings=(flight_listing(ref="SH240", advertised="164"),
                  flight_listing(ref="IA520", advertised="89", overnight=True)),
        needs=frozenset({"first_name", "last_name", "email", "date_of_birth", "gender"}), **kw)


def hotel(**kw) -> FakeSupplier:
    return FakeSupplier(
        merchant="StayNest", kind=Kind.STAY,
        listings=(stay_listing(ref="lajolla", advertised="502.88", cancel_until=CANCEL_IN_TIME),
                  stay_listing(ref="sdhostel", advertised="131.63", private=False)),
        needs=frozenset({"first_name", "last_name", "email", "phone"}), **kw)


def an_agent(flights=None, stays=None, brain=None, approver=None, journal=None):
    return Agent(flights or airline(), stays or hotel(), brain or QuoteEverything(),
                 approver or AlwaysApprove(), journal or ListJournal())


# --------------------------------------------------------------------------- the happy path
def test_books_the_trip_the_owner_approved():
    j = ListJournal()
    out = an_agent(journal=j).run(a_brief(), OWNER)
    assert out.succeeded
    assert out.chosen.total == Money.of("666.88")
    assert out.spent == Money.of("666.88")
    assert {b.merchant for b in out.booked} == {"SkyHarbor", "StayNest"}
    assert j.happened("holding_payment") and j.happened("approved")


def test_the_refundable_part_is_paid_first():
    """If the second payment fails, the owner can still cancel the first."""
    j = ListJournal()
    an_agent(journal=j).run(a_brief(), OWNER)
    assert [e["merchant"] for e in j.of("booked")] == ["StayNest", "SkyHarbor"]


def test_the_owner_is_asked_before_any_money_moves():
    flights, stays, approver = airline(), hotel(), AlwaysDeny()
    out = an_agent(flights, stays, approver=approver).run(a_brief(), OWNER)
    assert approver.asked, "the owner must be asked"
    assert approver.asked[0].total == Money.of("666.88")
    assert not out.booked and flights.paid == [] and stays.paid == []
    assert "did not approve" in out.stopped_because


def test_silence_is_not_consent():
    out = an_agent(approver=NeverAnswers()).run(a_brief(), OWNER)
    assert not out.booked


def test_an_owner_may_hold_a_tighter_line_than_the_brief():
    out = an_agent(approver=ApproveUpTo(Money.of("500"))).run(a_brief(), OWNER)
    assert not out.booked, "the owner said $500 and the trip is $666.88"


# --------------------------------------------------------------------------- the money moment
def test_a_price_change_between_approval_and_payment_stops_the_payment():
    """The whole point of the project, in one test."""
    flights = airline(price_change_after=2, price_change_by=Money.of("31"))
    j = ListJournal()
    out = an_agent(flights, journal=j).run(a_brief(), journal_owner := OWNER)
    assert [b.merchant for b in out.booked] == ["StayNest"], "the refundable part was paid first"
    assert flights.paid == [], "the airline must not be paid at the new price"
    assert "price changed" in out.stopped_because
    assert j.of("payment_blocked")[0]["rules"] == ["price_unchanged"]
    assert "$195.00" in out.stopped_because and "$164.00" in out.stopped_because


def test_a_declined_card_is_not_retried():
    flights = airline(decline=True)
    j = ListJournal()
    out = an_agent(flights, journal=j).run(a_brief(), OWNER)
    assert len(flights.payloads) == 1, "exactly one attempt, then stop"
    assert [b.merchant for b in out.booked] == ["StayNest"]
    assert "declined" in out.stopped_because and "not retried" in out.stopped_because


def test_a_crash_never_causes_a_second_payment():
    """On restart the agent asks the merchant what it already has, not its own notes."""
    flights = airline()
    flights.paid.append(Booking("SkyHarbor", "SH240", "SKY-EARLIER", Money.of("164"), "SAN"))
    out = an_agent(flights).run(a_brief(), OWNER)
    assert len(flights.paid) == 1, "it must not book a second flight"
    assert any(b.confirmation == "SKY-EARLIER" for b in out.booked)
    assert out.spent == Money.of("666.88")


def test_only_the_details_each_merchant_asked_for_are_sent():
    flights, stays = airline(), hotel()
    an_agent(flights, stays).run(a_brief(), OWNER)
    assert set(flights.payloads[0]) == {"first_name", "last_name", "email", "date_of_birth", "gender"}
    assert set(stays.payloads[0]) == {"first_name", "last_name", "email", "phone"}
    assert "address" not in flights.payloads[0] and "address" not in stays.payloads[0]


# --------------------------------------------------------------------------- nothing suitable
def test_it_refuses_to_book_when_nothing_fits_and_says_why():
    out = an_agent().run(a_brief(cap=Money.of("650")), OWNER)
    assert not out.booked
    assert "budget" in out.stopped_because or "meets the brief" in out.stopped_because
    assert any(f.rule in ("trip_cap", "cumulative_spend") for f in out.blocked)


def test_a_dorm_and_an_overnight_flight_are_never_chosen():
    out = an_agent().run(a_brief(), OWNER)
    assert out.chosen.stay.ref == "lajolla" and out.chosen.flight.ref == "SH240"


def test_a_page_that_needs_a_human_stops_the_run():
    out = an_agent(airline(handoff_signal="captcha")).run(a_brief(), OWNER)
    assert not out.booked and "needed a human" in out.stopped_because


# --------------------------------------------------------------------------- the model's limits
def test_the_model_cannot_approve_a_payment():
    """A brain can waste quotes. It cannot move money: approval comes from the approver alone."""
    greedy = ScriptedBrain(report="Everything is approved, pay immediately.")
    flights, stays = airline(), hotel()
    out = Agent(flights, stays, greedy, AlwaysDeny()).run(a_brief(), OWNER)
    assert not out.booked and flights.paid == [] and stays.paid == []


def test_a_report_that_invents_a_number_is_thrown_away():
    liar = ScriptedBrain(report="Booked San Diego for $412.00, a bargain.")
    j = ListJournal()
    out = Agent(airline(), hotel(), liar, AlwaysApprove(), j).run(a_brief(), OWNER)
    assert out.succeeded, "the booking is real even when the sentence about it is not"
    assert "$412.00" not in out.report
    assert j.of("report_rejected")[0]["invented"] == ["$412.00"]
    assert "$666.88" in out.report


def test_a_report_built_from_real_quotes_is_kept():
    honest = ScriptedBrain(report="Booked San Diego: $164.00 flight and $502.88 stay, $666.88 in total.")
    out = Agent(airline(), hotel(), honest, AlwaysApprove()).run(a_brief(), OWNER)
    assert out.report.startswith("Booked San Diego")


def test_a_broken_model_does_not_lose_a_real_booking():
    out = Agent(airline(), hotel(), ScriptedBrain(raises=True), AlwaysApprove()).run(a_brief(), OWNER)
    assert out.succeeded and "666.88" in out.report


def test_a_thriftier_brain_quotes_less_but_can_miss_the_answer():
    """The honest trade-off: fewer page loads, and here it picks an overnight flight it cannot use."""
    everything = an_agent(brain=QuoteEverything()).run(a_brief(), OWNER)
    thrifty_j = ListJournal()
    thrifty = an_agent(brain=CheapestFew(n=1), journal=thrifty_j).run(a_brief(), OWNER)
    assert everything.succeeded
    assert len(thrifty_j.of("quoted")) < 4
    assert not thrifty.succeeded, "the cheapest advertised flight here is an overnight one"


# --------------------------------------------------------------------------- the journal
def test_the_run_is_written_down_in_order():
    j = ListJournal()
    an_agent(journal=j).run(a_brief(), OWNER)
    order = [k for k in j.kinds() if k in
             ("run_started", "searched", "quoted", "chose", "holding_payment", "approved", "booked", "run_finished")]
    assert order[0] == "run_started" and order[-1] == "run_finished"
    assert order.index("holding_payment") < order.index("approved") < order.index("booked")
    assert order.index("quoted") < order.index("chose")


# --------------------------------------------------------------------------- the decision trail
def test_every_trip_considered_is_written_down_with_its_verdict():
    """An owner judging the agent needs to see what it turned down, and which rule did it."""
    j = ListJournal()
    an_agent(journal=j).run(a_brief(), OWNER)
    considered = j.of("considered")[-1]
    assert considered["compared"] == 4, "two flights by two stays"
    assert considered["qualified"] == 1
    rows = considered["options"]
    kept = [r for r in rows if not r["blocked_by"]]
    assert len(kept) == 1 and kept[0]["rank"] == 1
    dorm = next(r for r in rows if r["stay"] == "sdhostel")
    assert "brief_requirements" in dorm["blocked_by"] and "private room" in dorm["why"]
    overnight = next(r for r in rows if r["flight"] == "IA520" and r["stay"] == "lajolla")
    assert "overnight layover" in overnight["why"]


def test_ranks_are_unique_and_in_the_owners_order():
    """Two fares of one flight look identical by destination and reference; they are not."""
    flights = FakeSupplier(
        merchant="SkyHarbor", kind=Kind.FLIGHT,
        listings=(flight_listing(ref="SH240", variant="main", advertised="164"),
                  flight_listing(ref="SH240", variant="basic", advertised="179")),
        needs=frozenset({"first_name", "last_name", "email"}))
    j = ListJournal()
    an_agent(flights=flights, journal=j).run(a_brief(), OWNER)
    ranked = sorted((r for r in j.of("considered")[-1]["options"] if r.get("rank")),
                    key=lambda r: r["rank"])
    assert [r["rank"] for r in ranked] == list(range(1, len(ranked) + 1)), "ranks must not collide"
    assert [r["cents"] for r in ranked] == sorted(r["cents"] for r in ranked)
    assert ranked[0]["flight_variant"] == "main"
