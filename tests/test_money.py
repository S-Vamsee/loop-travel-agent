"""Money is exact or it is not money."""
from decimal import Decimal

import pytest

from loop.core.money import Money


def test_parses_strings_and_page_text():
    assert Money.of("502.88").cents == 50288
    assert Money.of("1,234.56") == Money(123456)
    assert Money.parse("Total $1,234.56 due at check-in") == Money.of("1234.56")
    assert Money.parse("$164") == Money.of("164")


def test_refuses_floats_so_a_cent_cannot_be_invented():
    with pytest.raises(TypeError):
        Money.of(502.88)
    with pytest.raises(TypeError):
        Money(502.88)


def test_the_old_rounding_bug_cannot_recur():
    """Three nights at 147.70 + tax: the float build produced 443.11 and 443.12 from the same inputs."""
    nightly = Money.of("147.70")
    assert nightly * 3 == Money.of("443.10")
    assert sum((nightly for _ in range(3)), Money.zero()) == nightly * 3


def test_arithmetic_is_closed_and_typed():
    assert Money.of("164") + Money.of("502.88") == Money.of("666.88")
    assert Money.of("900") - Money.of("666.88") == Money.of("233.12")
    with pytest.raises(TypeError):
        Money.of("164") + 164
    with pytest.raises(TypeError):
        Money.of("164") * 1.5


def test_half_up_rounding_matches_a_checkout_page():
    assert Money.of(Decimal("0.005")) == Money(1)
    assert Money.of("147.705") == Money.of("147.71")


def test_display():
    assert str(Money.of("1234.5")) == "$1,234.50"
    assert str(-Money.of("12")) == "-$12.00"
