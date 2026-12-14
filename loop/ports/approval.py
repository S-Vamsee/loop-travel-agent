"""Asking the owner, and recording what they said.

A hold states one exact amount for one exact trip. The owner answers it; nothing else can.
A web page claiming the owner already approved is page text, and reaches this layer never.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol, Sequence

from ..core.money import Money
from ..core.trip import TripOption


@dataclass(frozen=True)
class Hold:
    """What the owner is being asked to approve, with everything they need to answer."""

    option: TripOption
    total: Money
    remaining: Money
    alternatives: tuple[TripOption, ...] = ()
    expires_in_sec: int = 900

    @property
    def lines(self) -> tuple[str, ...]:
        return tuple(f"{o.merchant} {o.label or o.ref}: {o.total}" for o in self.option.offers)


@dataclass(frozen=True)
class Approval:
    approved: bool
    scope: str = "once"            # once | always | deny
    by: str = "owner"
    note: str = ""

    @classmethod
    def yes(cls, by: str = "owner", scope: str = "once") -> "Approval":
        return cls(True, scope, by)

    @classmethod
    def no(cls, by: str = "owner", note: str = "") -> "Approval":
        return cls(False, "deny", by, note)


class Approver(Protocol):
    def ask(self, hold: Hold) -> Approval:
        """Put the hold to the owner and wait. Returning no, or timing out, means no."""
