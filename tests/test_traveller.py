"""Personal details leave only on purpose."""
from __future__ import annotations

import pytest

from loop.core.traveller import MissingDetail, Traveller

OWNER = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com",
                  phone="+10000000000", date_of_birth="1998-01-01", gender="M", address="1 Market St")


def test_sends_exactly_what_was_asked_for():
    assert OWNER.minimal_for(frozenset({"first_name", "last_name", "email"})) == {
        "email": "owner@example.com", "first_name": "Vamsee", "last_name": "S"}


def test_the_airline_gets_a_birth_date_and_the_hotel_does_not():
    airline = OWNER.minimal_for(frozenset({"first_name", "last_name", "email", "date_of_birth"}))
    hotel = OWNER.minimal_for(frozenset({"first_name", "last_name", "email", "phone"}))
    assert "date_of_birth" in airline and "date_of_birth" not in hotel
    assert "phone" in hotel and "phone" not in airline
    assert "address" not in airline and "address" not in hotel


def test_a_missing_detail_is_raised_not_invented():
    sparse = Traveller(first_name="A", last_name="B", email="a@b.c")
    with pytest.raises(MissingDetail) as e:
        sparse.minimal_for(frozenset({"first_name", "date_of_birth"}))
    assert "date_of_birth" in str(e.value)


def test_a_merchant_cannot_ask_for_a_field_we_do_not_know():
    with pytest.raises(MissingDetail):
        OWNER.minimal_for(frozenset({"mothers_maiden_name"}))


def test_there_is_no_way_to_hand_over_everything():
    """A payload is always built from an explicit field list."""
    assert not hasattr(OWNER, "as_dict")
    assert set(OWNER.minimal_for(frozenset({"email"}))) == {"email"}
