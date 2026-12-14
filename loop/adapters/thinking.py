"""Brains and approvers that need no model and no human: the baseline, and the test doubles.

QuoteEverything is the control the model has to beat. It is not a placeholder: on a small
world it is correct and free, and any model-driven brain that cannot beat it on cost or
time is not earning its keep.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Sequence

from ..core.money import Money
from ..core.trip import Brief, Kind
from ..ports.approval import Approval, Hold
from ..ports.brain import Shortlist, Summary
from ..ports.supplier import Listing


@dataclass
class QuoteEverything:
    """Open every checkout page. Exhaustive, correct, and the yardstick for any smarter brain."""

    name: str = "quote-everything"

    def shortlist(self, brief: Brief, destination: str, listings: Sequence[Listing]) -> Shortlist:
        return Shortlist(tuple(l.key for l in listings), "quoted everything on the page")

    def summarise(self, brief: Brief, outcome) -> Summary:
        from ..agent.runner import plain_report
        return Summary(plain_report(brief, outcome))


@dataclass
class CheapestFew:
    """Quote only the n cheapest of each kind. Fewer page loads, and it can miss the answer."""

    n: int = 3
    name: str = "cheapest-few"

    def shortlist(self, brief: Brief, destination: str, listings: Sequence[Listing]) -> Shortlist:
        ordered = sorted(listings, key=lambda l: l.advertised.cents)
        return Shortlist(tuple(l.key for l in ordered[: self.n]),
                         f"the {self.n} cheapest by advertised price")

    def summarise(self, brief: Brief, outcome) -> Summary:
        from ..agent.runner import plain_report
        return Summary(plain_report(brief, outcome))


@dataclass
class ScriptedBrain:
    """A brain that says exactly what a test tells it to, including something untrue."""

    shortlist_all: bool = True
    report: str = ""
    raises: bool = False

    def shortlist(self, brief: Brief, destination: str, listings: Sequence[Listing]) -> Shortlist:
        return Shortlist(tuple(l.key for l in listings) if self.shortlist_all else (), "scripted")

    def summarise(self, brief: Brief, outcome) -> Summary:
        if self.raises:
            raise RuntimeError("the model fell over")
        return Summary(self.report)


# --------------------------------------------------------------------------- approvers
@dataclass
class AlwaysApprove:
    by: str = "test"
    scope: str = "once"
    asked: list[Hold] = field(default_factory=list)

    def ask(self, hold: Hold) -> Approval:
        self.asked.append(hold)
        return Approval.yes(self.by, self.scope)


@dataclass
class AlwaysDeny:
    by: str = "test"
    asked: list[Hold] = field(default_factory=list)

    def ask(self, hold: Hold) -> Approval:
        self.asked.append(hold)
        return Approval.no(self.by, "not this time")


@dataclass
class ApproveUpTo:
    """An owner with a line of their own, below the brief's cap."""

    limit: Money
    asked: list[Hold] = field(default_factory=list)

    def ask(self, hold: Hold) -> Approval:
        self.asked.append(hold)
        return Approval.yes("owner") if hold.total <= self.limit else Approval.no("owner", "too much")


@dataclass
class NeverAnswers:
    """The owner walked away. Silence is not consent."""

    asked: list[Hold] = field(default_factory=list)

    def ask(self, hold: Hold) -> Approval:
        self.asked.append(hold)
        return Approval.no("timeout", "no answer before the hold expired")
