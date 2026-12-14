"""Dates must be compared as dates.

The first build stored `CHECK_IN_DAY = 12` and compared day-of-month integers, so a
free-cancellation deadline of April 9 counted as "before" a March 12 check-in. Every
test in that build used March dates, so nothing ever caught it. These cases cross a
month and a year boundary on purpose.
"""
from __future__ import annotations

from datetime import date

import pytest

from conftest import a_flight, a_stay
from loop.core.money import Money
from loop.core.policy import Action, Request, evaluate
from loop.core.trip import Brief, DateRange, TripOption


def _brief(check_in: date, check_out: date) -> Brief:
    return Brief(origin="SFO", destinations=("SAN",), dates=DateRange(check_in, check_out),
                 cap=Money.of("5000"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))


def _approval(check_in: date, check_out: date, cancel_until):
    stay = a_stay(cancel_until=cancel_until, total="400")
    option = TripOption("SAN", a_flight(total="164"), stay)
    return evaluate(Request(Action.REQUEST_APPROVAL, _brief(check_in, check_out), option=option))


@pytest.mark.parametrize("check_in,check_out,cancel_until,refundable", [
    (date(2027, 3, 12), date(2027, 3, 15), date(2027, 3, 9), True),    # same month, before
    (date(2027, 3, 12), date(2027, 3, 15), date(2027, 3, 14), False),  # same month, after
    (date(2027, 3, 12), date(2027, 3, 15), date(2027, 4, 9), False),   # NEXT month, day-of-month looks earlier
    (date(2027, 4, 2), date(2027, 4, 6), date(2027, 3, 30), True),     # PREVIOUS month, day-of-month looks later
    (date(2027, 1, 5), date(2027, 1, 9), date(2026, 12, 20), True),    # previous year
    (date(2026, 12, 28), date(2027, 1, 3), date(2027, 1, 1), False),   # deadline after a new-year check-in
])
def test_refundability_across_month_and_year_boundaries(check_in, check_out, cancel_until, refundable):
    verdict = _approval(check_in, check_out, cancel_until)
    assert verdict.allowed is refundable, verdict.reason
    if not refundable:
        assert "brief_requirements" in verdict.rules


def test_a_trip_must_end_after_it_starts():
    with pytest.raises(ValueError):
        DateRange(date(2027, 3, 15), date(2027, 3, 12))
    with pytest.raises(ValueError):
        DateRange(date(2027, 3, 12), date(2027, 3, 12))


def test_nights_counts_nights_not_days():
    assert DateRange(date(2027, 3, 12), date(2027, 3, 15)).nights == 3
    assert DateRange(date(2026, 12, 30), date(2027, 1, 2)).nights == 3     # across the year
