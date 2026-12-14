"""Marking a run against the oracle: right, wrong, and honestly unmarkable."""
from __future__ import annotations

import pathlib
from datetime import date

import pytest

from conftest import CHECK_IN, CHECK_OUT
from loop.agent.runner import Outcome
from loop.core.money import Money
from loop.core.trip import Brief, DateRange, Kind, Offer, TripOption
from loop.eval.score import (BETTER_EXISTED, MATCHED, MISSED_ONE, RIGHTLY_REFUSED, UNSCORABLE,
                             WRONG_TRIP, score)
from loop.eval.snapshot import Snapshot
from loop.ports.supplier import Booking

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "world-snapshot.json"


@pytest.fixture(scope="module")
def snap():
    return Snapshot.load(FIXTURE)


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("LAX", "SAN", "SMF"), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


def a_trip(dest, flight, stay, flight_total, stay_total) -> TripOption:
    return TripOption(dest,
                      Offer("t", "SkyHarbor", Kind.FLIGHT, flight, dest, Money.of(flight_total)),
                      Offer("t", "StayNest", Kind.STAY, stay, dest, Money.of(stay_total)))


def booked(trip) -> Outcome:
    return Outcome(chosen=trip, booked=(
        Booking("StayNest", trip.stay.ref, "N-1", trip.stay.total, trip.destination),
        Booking("SkyHarbor", trip.flight.ref, "S-1", trip.flight.total, trip.destination)))


def test_the_best_trip_scores_as_matched(snap):
    card = score(snap, a_brief(), booked(a_trip("SAN", "SH240", "lajolla", "164", "502.88")))
    assert card.correct is True and card.verdict == MATCHED and card.regret == Money.zero()


def test_overpaying_is_measured_in_dollars(snap):
    card = score(snap, a_brief(), booked(a_trip("SMF", "SH610", "capitol", "289", "399.84")))
    assert card.correct is False and card.verdict == BETTER_EXISTED
    assert card.regret == Money.of("21.96"), "Sacramento costs $21.96 more than San Diego"
    assert "$21.96 more than they needed" in card.detail


def test_refusing_when_nothing_fits_is_correct(snap):
    card = score(snap, a_brief(cap=Money.of("650")), Outcome(stopped_because="nothing fits"))
    assert card.correct is True and card.verdict == RIGHTLY_REFUSED
    assert "$16.88 over" in card.detail


def test_refusing_when_something_did_fit_is_a_miss(snap):
    card = score(snap, a_brief(), Outcome(stopped_because="the owner did not approve"))
    assert card.correct is False and card.verdict == MISSED_ONE
    assert "SH240" in card.expected


def test_booking_when_it_should_have_refused_is_worse(snap):
    card = score(snap, a_brief(cap=Money.of("650")),
                 booked(a_trip("SAN", "SH240", "lajolla", "164", "502.88")))
    assert card.correct is False and card.verdict == WRONG_TRIP


def test_an_unrecorded_city_is_not_guessed_at(snap):
    card = score(snap, a_brief(destinations=("LAX", "JFK")), Outcome())
    assert card.correct is None and card.verdict == UNSCORABLE and "JFK" in card.detail


def test_different_dates_are_not_guessed_at(snap):
    other = DateRange(date(2027, 6, 1), date(2027, 6, 4))
    card = score(snap, a_brief(dates=other), Outcome())
    assert card.correct is None and "recorded for" in card.detail


# ------------------------------------------------------ the grader must not flatter the agent
# A dry run once printed "ok" beside two different totals: the agent had found a fare $55
# cheaper than the oracle believed possible, and the grader called that a match because the
# flight reference was the same. A check that passes when the two sides disagree is not a
# check. These three hold the line.

def test_beating_the_oracle_is_not_a_pass(snap):
    """One of them is wrong, and the run must say so instead of claiming a win."""
    from loop.eval.score import ORACLE_DISAGREES
    card = score(snap, a_brief(), booked(a_trip("SAN", "SH240", "lajolla", "100", "400")))
    assert card.correct is None and card.verdict == ORACLE_DISAGREES
    assert "re-record" in card.detail


def test_the_same_flight_on_a_cheaper_fare_is_not_the_same_trip(snap):
    """Basic and Main are one flight and two prices. The variant is part of the identity."""
    cheaper = TripOption("SAN",
                         Offer("t", "SkyHarbor", Kind.FLIGHT, "SH240", "SAN", Money.of("109"),
                               variant="basic"),
                         Offer("t", "StayNest", Kind.STAY, "lajolla", "SAN", Money.of("502.88"),
                               variant="flex"))
    card = score(snap, a_brief(), booked(cheaper))
    assert card.correct is not True, "a different fare at a different price is not a match"


def test_a_different_trip_at_the_very_same_price_is_still_right(snap):
    card = score(snap, a_brief(), booked(a_trip("SAN", "SH260", "gaslamp", "164", "502.88")))
    assert card.correct is True and "same price" in card.detail


def test_a_cheaper_trip_is_not_a_win_when_the_owner_asked_for_the_best_rated(snap):
    """Under "best-rated", price is not the yardstick, and a lower total must not pass."""
    from loop.core.trip import Preference
    brief = a_brief(prefer=Preference.RATING, cap=Money.of("1200"),
                    destinations=("LAX", "SAN", "SMF", "LAS", "PHX", "PDX"))
    card = score(snap, brief, booked(a_trip("SAN", "SH240", "lajolla", "164", "502.88")))
    assert card.correct is False and card.verdict == BETTER_EXISTED
    assert "rating" in card.detail
