"""How far the agent may go before it has to stop and say what it has.

A loop with a model in it can run forever: one more page, one more thought, one more
retry. The expensive failure is not a wrong answer, it is a run that never ends while
the meter runs. So the agent carries a budget, spends from it, and stops when it is out.

Stopping is not failing. A run that is cut short still answers, with everything it saw
up to that point, and says plainly that it stopped early. The one thing it must never do
is present a partial search as if it were the whole of it: that is what `cut_short` is
for, and `plain_report` says it out loud.

Nothing here reads a clock of its own. The clock is injected, so a test can prove the
time limit works without waiting three minutes for it.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass(frozen=True)
class Limits:
    """The four ways a run is allowed to end early. Zero or less means "no limit"."""

    max_steps: int = 200            # a step is one page load or one model call
    max_seconds: float = 240.0
    max_tokens: int = 120_000
    max_errors: int = 3             # consecutive failures from sites or model

    @staticmethod
    def generous() -> "Limits":
        return Limits(max_steps=0, max_seconds=0, max_tokens=0, max_errors=0)


@dataclass
class Budget:
    """What has been spent, and whether there is anything left.

    `check()` returns the reason to stop, or None. The agent asks before doing the next
    expensive thing, rather than being interrupted in the middle of one: a half-finished
    payment is worse than a slow run.
    """

    limits: Limits = field(default_factory=Limits)
    clock: Callable[[], float] = time.time
    steps: int = 0
    tokens: int = 0
    errors: int = 0
    started_at: float = 0.0
    spent_reason: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.started_at:
            self.started_at = self.clock()

    # -- spending -------------------------------------------------------------
    def step(self, what: str = "") -> None:
        self.steps += 1

    def charge_tokens(self, n: int) -> None:
        self.tokens += max(0, int(n))

    def failed(self) -> None:
        self.errors += 1

    def succeeded(self) -> None:
        """A run that recovers is not a run in trouble: only errors in a row count."""
        self.errors = 0

    # -- asking ---------------------------------------------------------------
    @property
    def elapsed(self) -> float:
        return self.clock() - self.started_at

    def check(self) -> Optional[str]:
        lim = self.limits
        if lim.max_steps > 0 and self.steps >= lim.max_steps:
            return f"stopped after {self.steps} steps, the limit for one run"
        if lim.max_seconds > 0 and self.elapsed >= lim.max_seconds:
            return f"stopped after {int(self.elapsed)} seconds, the time limit for one run"
        if lim.max_tokens > 0 and self.tokens >= lim.max_tokens:
            return f"stopped after {self.tokens:,} tokens, the thinking budget for one run"
        if lim.max_errors > 0 and self.errors >= lim.max_errors:
            return f"stopped after {self.errors} failures in a row"
        return None

    def spent(self) -> bool:
        """True once the budget is out. Records the reason the first time it runs out."""
        why = self.check()
        if why and not self.spent_reason:
            self.spent_reason = why
        return why is not None

    def as_dict(self) -> dict:
        return {"steps": self.steps, "tokens": self.tokens, "errors": self.errors,
                "seconds": round(self.elapsed, 2), "stopped_because": self.spent_reason}
