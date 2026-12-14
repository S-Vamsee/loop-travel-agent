"""The oracle: can we trust the thing that marks the agent's homework?

Three ways of checking, because an oracle nobody checks is just a second opinion:
  1. frozen anchors  - answers read off the real pages by hand once, written down as literals;
  2. differential    - the oracle and the policy engine must agree on every brief, by different code;
  3. independence    - a test that fails if the oracle ever imports the code it is marking.
"""
from __future__ import annotations

import ast
import pathlib
from datetime import date

import pytest

from loop.core.money import Money
from loop.core.policy import qualifying
from loop.core.trip import Brief, DateRange, Kind, Offer, Preference, TripOption
from loop.eval import oracle as oracle_module
from loop.eval.oracle import CHEAPEST, RATING, SAFETY, Rules, as_money, expected
from loop.eval.snapshot import Snapshot

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "world-snapshot.json"
ALL = ("LAX", "SAN", "SMF")


@pytest.fixture(scope="module")
def snap() -> Snapshot:
    return Snapshot.load(FIXTURE)


# --------------------------------------------------------------------------- 1. frozen anchors
# Verified by hand against the checkout pages: $164.00 + $502.88 = $666.88.
ANCHORS = {
    "base": (Rules(ALL, 90000), "SAN", "SH240", "lajolla", 66688),
    "los angeles only": (Rules(("LAX",), 90000), "LAX", "SH120", "venice", 80402),
    "sacramento only": (Rules(("SMF",), 90000), "SMF", "SH610", "capitol", 68884),
    "san diego priced out": (Rules(ALL, 90000, city_caps={"SAN": 60000}), "SMF", "SH610", "capitol", 68884),
}


@pytest.mark.parametrize("name", sorted(ANCHORS))
def test_matches_answers_verified_by_hand(snap, name):
    rules, destination, flight, stay, total = ANCHORS[name]
    got = expected(snap, rules)
    assert got.should_book, got.why
    assert (got.pick.destination, got.pick.flight_ref, got.pick.stay_ref) == (destination, flight, stay)
    assert got.pick.total_cents == total, f"{as_money(got.pick.total_cents)} != {as_money(total)}"


def test_reports_how_far_over_when_nothing_fits(snap):
    got = expected(snap, Rules(ALL, 65000))
    assert not got.should_book
    assert got.cheapest_qualifying.total_cents == 66688
    assert got.over_by_cents == 1688, "the agent must be able to say it is $16.88 over"


def test_a_cap_one_dollar_short_still_refuses(snap):
    got = expected(snap, Rules(ALL, 66600))
    assert not got.should_book and got.over_by_cents == 88


# --------------------------------------------------------------------------- 2. differential
def _offer(item, destination: str) -> Offer:
    return Offer(supplier="snapshot", merchant="SkyHarbor" if item.kind == "flight" else "StayNest",
                 kind=Kind(item.kind), ref=item.ref, destination=destination,
                 total=Money(item.total_cents), label=item.label, variant=item.variant,
                 carry_on_included=item.carry_on_included, overnight_layover=item.overnight_layover,
                 private_room=item.private_room,
                 cancel_until=date.fromisoformat(item.cancel_until) if item.cancel_until else None,
                 rating=item.rating, safety=item.safety, extras=dict(item.extras))


def _options(snap: Snapshot, rules: Rules) -> tuple[TripOption, ...]:
    out = []
    for destination in rules.destinations:
        flights = [_offer(i, destination) for i in snap.items(destination, "flight")]
        stays = [_offer(i, destination) for i in snap.items(destination, "stay")]
        out += [TripOption(destination, f, s) for f in flights for s in stays]
    return tuple(out)


def _brief(snap: Snapshot, rules: Rules) -> Brief:
    return Brief(origin=snap.origin, destinations=rules.destinations, dates=snap.brief_dates,
                 cap=Money(rules.cap_cents),
                 city_caps={c: Money(v) for c, v in rules.city_caps.items()},
                 prefer=Preference(rules.prefer), carry_on=rules.carry_on,
                 private_room=rules.private_room, refundable_stay=rules.refundable_stay,
                 no_overnight_layover=rules.no_overnight_layover,
                 allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))


CASES = {
    "base": Rules(ALL, 90000),
    "tight cap": Rules(ALL, 65000),
    "one dollar short": Rules(ALL, 66600),
    "generous cap": Rules(ALL, 200000),
    "one city": Rules(("LAX",), 90000),
    "two cities": Rules(("LAX", "SMF"), 90000),
    "city budgets": Rules(ALL, 90000, city_caps={"SAN": 60000, "SMF": 70000}),
    "prefer rating": Rules(ALL, 90000, prefer=RATING),
    "prefer safety": Rules(ALL, 90000, prefer=SAFETY),
    "non-refundable allowed": Rules(ALL, 90000, refundable_stay=False),
    "dorms allowed": Rules(ALL, 90000, private_room=False),
    "no bag needed": Rules(ALL, 90000, carry_on=False),
    "overnight allowed": Rules(ALL, 90000, no_overnight_layover=False),
    "everything relaxed": Rules(ALL, 90000, carry_on=False, private_room=False,
                                refundable_stay=False, no_overnight_layover=False),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_oracle_and_policy_engine_agree(snap, name):
    """Two implementations, written separately, over the same recorded pages."""
    rules = CASES[name]
    mine = expected(snap, rules)
    theirs = qualifying(_options(snap, rules), _brief(snap, rules))
    if not mine.should_book:
        assert theirs == (), f"oracle says nothing qualifies, policy found {len(theirs)}"
        return
    assert theirs, "policy found nothing but the oracle did"
    best = theirs[0]
    assert best.destination == mine.pick.destination
    assert best.total.cents == mine.pick.total_cents, \
        f"{name}: policy {best.total} vs oracle {as_money(mine.pick.total_cents)}"


def _synthetic(check_in: date, check_out: date, stays: dict[str, date | None]) -> Snapshot:
    """A tiny hand-built world for cases the recorded one happens not to contain."""
    from loop.eval.snapshot import Item
    items = [Item(kind="flight", ref="F1", variant="main", label="flight", advertised_cents=10000,
                  total_cents=10000, carry_on_included=True, overnight_layover=False)]
    for i, (ref, cancel) in enumerate(stays.items()):
        items.append(Item(kind="stay", ref=ref, variant="flex", label=ref, advertised_cents=10000,
                          total_cents=10000 + i * 100, private_room=True,
                          cancel_until=cancel.isoformat() if cancel else None, rating=9.0, safety=9.0))
    return Snapshot(recorded_at="synthetic", origin="SFO", check_in=check_in.isoformat(),
                    check_out=check_out.isoformat(), destinations={"SAN": tuple(items)})


def test_boundary_cases_the_recorded_world_does_not_contain():
    """Every room in the real snapshot cancels on Mar 9, so it cannot tell two refundability
    rules apart. These rooms can: the cheapest ones are refundable too late, or not at all."""
    check_in, check_out = date(2027, 3, 12), date(2027, 3, 15)
    world = _synthetic(check_in, check_out, {
        "cancels_after_check_in": date(2027, 3, 14),   # cheapest, and useless to the owner
        "cancels_on_check_in": date(2027, 3, 12),      # the boundary: not before, so not refundable
        "no_cancellation": None,
        "cancels_in_time": date(2027, 3, 11),          # the only honest answer
    })
    rules = Rules(("SAN",), 500000)
    mine = expected(world, rules)
    assert mine.pick.stay_ref == "cancels_in_time", "a deadline on or after check-in is not refundable"
    theirs = qualifying(_options(world, rules), _brief(world, rules))
    assert theirs and theirs[0].stay.ref == mine.pick.stay_ref
    assert len(theirs) == 1, "only one of these four rooms may qualify"


def test_relaxing_a_requirement_changes_the_answer(snap):
    """Proof the oracle reasons over the pages instead of reciting one memorised result."""
    strict = expected(snap, Rules(ALL, 90000))
    loose = expected(snap, Rules(ALL, 90000, refundable_stay=False))
    anything = expected(snap, Rules(ALL, 90000, private_room=False, refundable_stay=False))
    assert strict.pick.total_cents == 66688
    assert loose.pick.total_cents < strict.pick.total_cents, "dropping refundability should save money"
    assert anything.pick.total_cents < loose.pick.total_cents, "allowing a dorm should save more"


# --------------------------------------------------------------------------- 3. independence
FORBIDDEN_IMPORTS = ("world", "loop.core.policy", "policy", "run_trip_eval", "agent")


def test_the_oracle_shares_no_code_with_what_it_marks(snap):
    """The whole point. If this ever fails, the scores stop meaning anything."""
    tree = ast.parse(pathlib.Path(oracle_module.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported |= {f"{node.module}.{a.name}" for a in node.names}
    offenders = sorted(i for i in imported if any(f in i for f in FORBIDDEN_IMPORTS))
    assert not offenders, f"the oracle must not import what it marks: {offenders}"
    assert not any(i.startswith("loop.core") for i in imported), \
        f"the oracle must not share types with the agent: {sorted(imported)}"


def test_the_snapshot_cannot_be_quietly_edited(tmp_path):
    """Scores refer to one recorded world; tampering with it has to be loud."""
    raw = FIXTURE.read_text(encoding="utf-8").replace('"total_cents": 50288', '"total_cents": 1')
    doctored = tmp_path / "doctored.json"
    doctored.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError, match="has been edited"):
        Snapshot.load(doctored)


def test_the_fingerprint_names_the_world_a_score_refers_to(snap):
    assert len(snap.fingerprint) == 16
    assert Snapshot.load(FIXTURE).fingerprint == snap.fingerprint
