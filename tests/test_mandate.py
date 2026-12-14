"""The approval itself: what it covers, how long it lasts, what it cannot be stretched to."""
from __future__ import annotations

from conftest import CHECK_IN, NOW, a_flight, a_stay
from loop.core.mandate import Mandate
from loop.core.money import Money


def _m(offers, **kw) -> Mandate:
    return Mandate.for_offers(tuple(offers), now=NOW, check_in=CHECK_IN, **kw)


def test_binds_to_exact_merchant_item_and_price():
    flight = a_flight(total="164")
    m = _m([flight])
    assert m.commitment_for(flight).total == Money.of("164")
    assert m.commitment_for(a_flight(ref="SH999")) is None      # different flight, not covered
    assert m.commitment_for(a_flight(merchant="OtherAir")) is None


def test_expiry_is_testable_without_waiting():
    m = _m([a_flight()], ttl_sec=900)
    assert not m.expired(NOW + 899)
    assert m.expired(NOW + 901)


def test_total_is_the_sum_of_what_was_approved():
    assert _m([a_flight(total="164"), a_stay(total="502.88")]).total == Money.of("666.88")


def test_fingerprint_changes_when_anything_changes():
    base = _m([a_flight(total="164")])
    assert base.fingerprint == _m([a_flight(total="164")]).fingerprint
    assert base.fingerprint != _m([a_flight(total="164.01")]).fingerprint
    assert base.fingerprint != _m([a_flight(ref="SH999")]).fingerprint


def test_refundability_is_judged_against_check_in():
    from datetime import date
    m = _m([a_stay(cancel_until=date(2027, 3, 9)), a_flight()])
    assert m.commitment_for(a_stay()).refundable is True
    assert m.commitment_for(a_flight()).refundable is False
    late = _m([a_stay(cancel_until=date(2027, 3, 20))])
    assert late.commitments[0].refundable is False


def test_paying_marks_only_that_merchant():
    m = _m([a_flight(), a_stay()])
    assert len(m.unpaid()) == 2
    m.mark_paid("StayNest")
    assert [c.merchant for c in m.unpaid()] == ["SkyHarbor"]
