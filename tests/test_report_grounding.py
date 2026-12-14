"""A report may only use numbers that came off a checkout page, or follow from them.

Both directions matter. A guard that lets an invented price through is useless; a guard
that rejects honest arithmetic gets switched off by the first person it annoys. The old
build shipped the second kind and needed two fixes in one afternoon.
"""
from __future__ import annotations

import pytest

from loop.core.money import Money
from loop.ports.brain import grounded

QUOTES = [Money.of("164"), Money.of("502.88"), Money.of("289"), Money.of("399.84"), Money.of("900")]


@pytest.mark.parametrize("sentence", [
    "The flight is $164.00.",                                   # a quote
    "Booked for $666.88 in total.",                             # two quotes added
    "That is $233.12 under your $900.00 cap.",                  # cap minus the total
    "Sacramento would be $688.84, so $21.96 more.",             # one total minus another
    "Nothing here; the cheapest is $666.88, $233.12 over.",     # the refusal case
])
def test_honest_arithmetic_survives(sentence):
    assert grounded(sentence, QUOTES) == (), f"rejected an honest sentence: {sentence}"


@pytest.mark.parametrize("sentence,bad", [
    ("Booked San Diego for $412.00, a bargain.", "$412.00"),
    ("A steal at $99.", "$99"),
    ("Total $666.88 plus a $47.50 resort fee.", "$47.50"),
])
def test_an_invented_number_is_caught(sentence, bad):
    assert grounded(sentence, QUOTES) == (bad,)


def test_a_report_with_no_numbers_is_fine():
    assert grounded("Booked the cheapest trip that fits.", QUOTES) == ()
