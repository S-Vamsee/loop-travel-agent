"""Choosing a trip: the owner's preference decides, and close calls go back to the owner."""
from __future__ import annotations

from datetime import date

from conftest import CHECK_IN, CHECK_OUT, NOW, a_flight, a_stay, a_trip
from loop.core.money import Money
from loop.core.policy import near_ties, qualifying
from loop.core.trip import Brief, DateRange, Preference

SAN = a_trip("SAN", a_flight(dest="SAN", total="164"), a_stay(dest="SAN", total="502.88", rating=9.3, safety=9.3))
SMF = a_trip("SMF", a_flight(dest="SMF", ref="SH610", total="289"),
             a_stay(dest="SMF", ref="capitol", total="399.84", rating=8.7, safety=9.1))
LAX = a_trip("LAX", a_flight(dest="LAX", ref="SH120", total="148"),
             a_stay(dest="LAX", ref="venice", total="656.02", rating=9.1, safety=8.8))
ALL = (LAX, SAN, SMF)


def _brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("LAX", "SAN", "SMF"), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


def test_cheapest_wins_by_default():
    best = qualifying(ALL, _brief(), now=NOW)[0]
    assert best.destination == "SAN" and best.total == Money.of("666.88")


def test_preference_changes_the_answer():
    """The headline weakness of the first build: it always returned the same trip."""
    by_price = qualifying(ALL, _brief(prefer=Preference.CHEAPEST), now=NOW)[0]
    by_rating = qualifying(ALL, _brief(prefer=Preference.RATING), now=NOW)[0]
    by_safety = qualifying(ALL, _brief(prefer=Preference.SAFETY), now=NOW)[0]
    assert (by_price.destination, by_rating.destination, by_safety.destination) == ("SAN", "SAN", "SAN")
    cheaper_but_worse = a_trip("LAX", a_flight(dest="LAX", ref="SH120", total="100"),
                               a_stay(dest="LAX", ref="venice", total="300", rating=7.0, safety=6.0))
    options = (cheaper_but_worse, SAN)
    assert qualifying(options, _brief(prefer=Preference.CHEAPEST), now=NOW)[0].destination == "LAX"
    assert qualifying(options, _brief(prefer=Preference.RATING), now=NOW)[0].destination == "SAN"


def test_a_city_budget_rules_a_city_out():
    brief = _brief(city_caps={"SAN": Money.of("600")})
    picked = qualifying(ALL, brief, now=NOW)
    assert "SAN" not in [o.destination for o in picked]
    assert picked[0].destination == "SMF"


def test_nothing_qualifies_when_the_cap_is_too_low():
    assert qualifying(ALL, _brief(cap=Money.of("650")), now=NOW) == ()


def test_close_alternatives_are_surfaced_not_decided():
    ties = near_ties(SAN, ALL, within=Money.of("30"))
    assert [t.destination for t in ties] == ["SMF"]          # $688.84 is $21.96 away
    assert "LAX" not in [t.destination for t in ties]        # $804.02 is not close


def test_a_non_refundable_stay_never_qualifies():
    risky = a_trip("SAN", a_flight(dest="SAN"), a_stay(dest="SAN", cancel_until=None, total="400"))
    assert qualifying((risky,), _brief(), now=NOW) == ()


def test_one_alternative_per_city_and_the_best_of_them():
    """Six cities meant the same city appeared three times. A list is not a choice."""
    from loop.core.policy import near_ties
    chosen = a_trip("SAN")
    others = (a_trip("SAN"),
              a_trip("PDX", stay=a_stay(total="523", dest="PDX", ref="rosequarter")),
              a_trip("PDX", stay=a_stay(total="529", dest="PDX", ref="forestpark")),
              a_trip("PDX", stay=a_stay(total="531", dest="PDX", ref="pearlloft")),
              a_trip("SMF", stay=a_stay(total="524.84", dest="SMF", ref="capitol")))
    near = near_ties(chosen, others, Money.of("40"))
    assert [o.destination for o in near] == ["PDX", "SMF"], "one per city, cheapest first"
    assert near[0].stay.ref == "rosequarter", "and the best one in that city"
