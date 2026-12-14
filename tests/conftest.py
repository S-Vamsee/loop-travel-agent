"""Builders for readable tests. A test should read like the situation it describes."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loop.core.money import Money          # noqa: E402
from loop.core.trip import Brief, DateRange, Kind, Offer, Preference, TripOption  # noqa: E402

CHECK_IN = date(2027, 3, 12)
CHECK_OUT = date(2027, 3, 15)
NOW = 1_000_000.0


@pytest.fixture
def brief() -> Brief:
    return Brief(
        origin="SFO",
        destinations=("LAX", "SAN", "SMF"),
        dates=DateRange(CHECK_IN, CHECK_OUT),
        cap=Money.of("900"),
        allowed_merchants=frozenset({"SkyHarbor", "StayNest"}),
    )


def a_flight(total="164", merchant="SkyHarbor", ref="SH240", dest="SAN", **kw) -> Offer:
    facts = dict(carry_on_included=True, overnight_layover=False, extras={})
    facts.update(kw)
    return Offer(supplier="testworld", merchant=merchant, kind=Kind.FLIGHT, ref=ref,
                 destination=dest, total=Money.of(total), label="Main", **facts)


def a_stay(total="502.88", merchant="StayNest", ref="lajolla", dest="SAN", cancel_until=date(2027, 3, 9), **kw) -> Offer:
    facts = dict(private_room=True, extras={}, rating=9.3, safety=9.3)
    facts.update(kw)
    return Offer(supplier="testworld", merchant=merchant, kind=Kind.STAY, ref=ref,
                 destination=dest, total=Money.of(total), label="La Jolla Cove Inn",
                 cancel_until=cancel_until, **facts)


def a_trip(dest="SAN", flight=None, stay=None) -> TripOption:
    return TripOption(destination=dest,
                      flight=flight or a_flight(dest=dest),
                      stay=stay or a_stay(dest=dest))


@pytest.fixture
def flight() -> Offer:
    return a_flight()


@pytest.fixture
def stay() -> Offer:
    return a_stay()


@pytest.fixture
def trip() -> TripOption:
    return a_trip()
