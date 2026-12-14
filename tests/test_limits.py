"""A run has to be able to end.

With a model in the loop there is always one more page worth opening, and the expensive
failure is not a wrong answer but a run that never stops. These tests hold the four exits
open -- steps, time, tokens, failures in a row -- and hold the agent to the one thing it
must never do when it takes one: pass a half-finished search off as a finished one.

The clock is injected everywhere here, so the time limit is proved in milliseconds.
"""
from __future__ import annotations

from datetime import date

import pytest

from conftest import CHECK_IN, CHECK_OUT
from loop.adapters.fake import FakeSupplier, flight_listing, stay_listing
from loop.adapters.thinking import AlwaysApprove, QuoteEverything
from loop.agent.limits import Budget, Limits
from loop.agent.runner import Agent, plain_report
from loop.core.money import Money
from loop.core.traveller import Traveller
from loop.core.trip import Brief, DateRange, Kind

OWNER = Traveller(first_name="Vamsee", last_name="S", email="owner@example.com")


def a_brief(**kw) -> Brief:
    base = dict(origin="SFO", destinations=("SAN",), dates=DateRange(CHECK_IN, CHECK_OUT),
                cap=Money.of("900"), allowed_merchants=frozenset({"SkyHarbor", "StayNest"}))
    base.update(kw)
    return Brief(**base)


class FakeClock:
    """Time moves only when a test says so."""

    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def tick(self, seconds: float) -> None:
        self.now += seconds


# --------------------------------------------------------------------------- the budget itself
def test_a_generous_budget_never_stops_anything():
    b = Budget(limits=Limits.generous())
    for _ in range(10_000):
        b.step()
    b.charge_tokens(10_000_000)
    for _ in range(50):
        b.failed()
    assert b.check() is None and not b.spent()


def test_steps_run_out():
    b = Budget(limits=Limits(max_steps=3))
    b.step(); b.step()
    assert not b.spent()
    b.step()
    assert b.spent() and "3 steps" in b.spent_reason


def test_time_runs_out_without_the_test_waiting_for_it():
    clock = FakeClock()
    b = Budget(limits=Limits(max_seconds=90), clock=clock)
    clock.tick(89)
    assert not b.spent()
    clock.tick(2)
    assert b.spent() and "seconds" in b.spent_reason


def test_thinking_tokens_run_out():
    b = Budget(limits=Limits(max_tokens=1_000))
    b.charge_tokens(600)
    assert not b.spent()
    b.charge_tokens(600)
    assert b.spent() and "tokens" in b.spent_reason


def test_only_failures_in_a_row_count():
    """A site that blips and recovers is not a site in trouble."""
    b = Budget(limits=Limits(max_errors=3))
    b.failed(); b.failed()
    b.succeeded()
    b.failed(); b.failed()
    assert not b.spent(), "the counter should have been reset by the success"
    b.failed()
    assert b.spent()


def test_the_reason_is_fixed_at_the_moment_it_runs_out():
    b = Budget(limits=Limits(max_steps=1, max_tokens=10))
    b.step()
    assert b.spent()
    first = b.spent_reason
    b.charge_tokens(10_000)
    assert b.spent_reason == first, "the first reason is the true one"


# --------------------------------------------------------------------------- in a real run
def world():
    flights = FakeSupplier("SkyHarbor", Kind.FLIGHT, listings=[
        flight_listing(ref=f"SH{n}", advertised=str(150 + n)) for n in range(1, 13)])
    stays = FakeSupplier("StayNest", Kind.STAY, listings=[
        stay_listing(ref=f"inn{n}", advertised=str(400 + n), cancel_until=date(2027, 3, 9))
        for n in range(1, 13)])
    return flights, stays


def test_a_run_that_runs_out_of_steps_still_answers():
    flights, stays = world()
    budget = Budget(limits=Limits(max_steps=8))
    agent = Agent(flights, stays, QuoteEverything(), AlwaysApprove(), budget=budget)
    outcome = agent.run(a_brief(), OWNER)
    assert outcome.cut_short, "the run must admit it stopped early"
    assert outcome.quoted < 24, "it cannot have quoted everything on 8 steps"


def test_a_cut_short_run_never_claims_to_be_the_best_there_is():
    """The whole honesty of a partial search lives in this sentence."""
    flights, stays = world()
    budget = Budget(limits=Limits(max_steps=8))
    agent = Agent(flights, stays, QuoteEverything(), AlwaysApprove(), budget=budget)
    outcome = agent.run(a_brief(), OWNER)
    assert "did not finish looking" in outcome.report
    assert "not necessarily the best there is" in outcome.report


def test_a_finished_run_says_no_such_thing():
    flights, stays = world()
    agent = Agent(flights, stays, QuoteEverything(), AlwaysApprove())
    outcome = agent.run(a_brief(), OWNER)
    assert outcome.cut_short is None
    assert "did not finish looking" not in outcome.report


def test_time_stops_a_run_mid_search():
    clock = FakeClock()
    flights, stays = world()

    class SlowSupplier:
        """Every page load costs ten seconds of the run's time."""

        def __init__(self, inner):
            self.inner = inner
            self.merchant = inner.merchant
            self.kind = inner.kind
            self.name = inner.name

        def __getattr__(self, item):
            return getattr(self.inner, item)

        def search(self, brief, destination):
            clock.tick(10)
            return self.inner.search(brief, destination)

        def quote(self, listing, brief):
            clock.tick(10)
            return self.inner.quote(listing, brief)

    budget = Budget(limits=Limits(max_seconds=45), clock=clock)
    agent = Agent(SlowSupplier(flights), SlowSupplier(stays), QuoteEverything(),
                  AlwaysApprove(), clock=clock, budget=budget)
    outcome = agent.run(a_brief(), OWNER)
    assert outcome.cut_short and "seconds" in outcome.cut_short
    assert clock.now - 1_000_000 < 120, "it should have stopped near the limit, not run on"


def test_the_budget_is_asked_before_an_expensive_call_not_during_one():
    """Stopping mid-payment would be worse than a slow run."""
    flights, stays = world()
    budget = Budget(limits=Limits(max_steps=4))
    agent = Agent(flights, stays, QuoteEverything(), AlwaysApprove(), budget=budget)
    outcome = agent.run(a_brief(), OWNER)
    assert budget.steps <= 5, f"it overshot the limit by more than one call: {budget.steps}"
    for b in outcome.booked:
        assert b.confirmation, "a payment that started must have finished"


# --------------------------------------------------------------- the model costs tokens
def test_thinking_is_charged_to_the_budget():
    """A token limit that nothing charges against is a dead guardrail. This is the charge."""
    import json as _json
    from loop.adapters.model import ModelBrain

    def transport(system, user):
        return _json.dumps({"refs": [], "why": ""}), 900, 100

    flights, stays = world()
    budget = Budget(limits=Limits(max_tokens=1_500))   # two shortlists is 2,000
    brain = ModelBrain(complete=transport, fallback=QuoteEverything())
    outcome = Agent(flights, stays, brain, AlwaysApprove(), budget=budget).run(a_brief(), OWNER)
    assert budget.tokens == brain.tokens > 0, "the agent must bill the brain's tokens"
    assert outcome.cut_short and "tokens" in outcome.cut_short


def test_a_brain_with_no_tokens_to_report_is_fine():
    flights, stays = world()
    budget = Budget(limits=Limits(max_tokens=1_000))
    Agent(flights, stays, QuoteEverything(), AlwaysApprove(), budget=budget).run(a_brief(), OWNER)
    assert budget.tokens == 0
