"""Where judgement is allowed, and where it is not.

The model is asked two questions only: which listings are worth the cost of a real quote,
and how to say what happened in the owner's language. It is never asked whether something
is allowed. That answer comes from the policy gate, which the model cannot reach.

So a prompt injection can at worst waste money on quotes or write a silly sentence. It
cannot approve a payment, lift a cap, or book a non-refundable room.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional, Protocol, Sequence

from ..core.money import Money
from ..core.trip import Brief, TripOption
from .supplier import Listing


@dataclass(frozen=True)
class Shortlist:
    """The listings worth opening a checkout page for, and why."""

    refs: tuple[str, ...]
    why: str = ""


@dataclass(frozen=True)
class Summary:
    """What the agent will tell the owner."""

    headline: str
    detail: str = ""

    def __str__(self) -> str:
        return f"{self.headline}\n{self.detail}".strip()


class Brain(Protocol):
    def shortlist(self, brief: Brief, destination: str, listings: Sequence[Listing]) -> Shortlist:
        """Which of these are worth quoting? Quoting costs time and money."""

    def summarise(self, brief: Brief, outcome: "object") -> Summary:
        """Say what happened, in plain language, using only numbers that were quoted."""


def grounded(text: str, allowed: Sequence[Money]) -> tuple[str, ...]:
    """Amounts in `text` that were never quoted. A report may only use numbers we saw."""
    import re

    seen = {m.cents for m in allowed}
    seen |= {a + b for a in seen for b in seen} | {abs(a - b) for a in seen for b in seen}
    found = re.findall(r"\$\s?([\d,]+(?:\.\d{1,2})?)", text or "")
    out = []
    for raw in found:
        cents = Money.of(raw).cents
        if cents not in seen:
            out.append(f"${raw}")
    return tuple(out)
