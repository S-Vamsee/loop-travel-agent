"""Money as integer minor units. No float ever touches an amount.

The old code carried prices as floats and compared them with `abs(a - b) > 0.005`.
That is how $443.11 and $443.12 happened. Here an amount is an int of cents, so
equality is exact and a cent cannot be invented by arithmetic.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

_AMOUNT = re.compile(r"-?\$?\s*([\d,]+(?:\.\d{1,2})?)")


@dataclass(frozen=True, order=True)
class Money:
    """An exact amount in cents. Construct with Money.of() or Money.parse()."""

    cents: int

    def __post_init__(self) -> None:
        if not isinstance(self.cents, int) or isinstance(self.cents, bool):
            raise TypeError(f"Money takes whole cents as int, got {self.cents!r}")

    # -- construction ---------------------------------------------------------
    @classmethod
    def of(cls, amount: "int | str | Decimal | Money") -> "Money":
        """Money.of('502.88') -> $502.88. Floats are refused on purpose."""
        if isinstance(amount, Money):
            return amount
        if isinstance(amount, float):
            raise TypeError("refusing a float amount; pass a str like '502.88' or a Decimal")
        d = Decimal(amount) if not isinstance(amount, str) else Decimal(amount.replace(",", "").replace("$", "").strip())
        return cls(int(d.scaleb(2).quantize(Decimal(1), rounding=ROUND_HALF_UP)))

    @classmethod
    def parse(cls, text: str) -> "Money":
        """Pull the first amount out of page text: 'Total $1,234.56 due' -> $1234.56."""
        m = _AMOUNT.search(text or "")
        if not m:
            raise ValueError(f"no amount found in {text!r}")
        value = cls.of(m.group(1))
        return -value if text[: m.start()].rstrip().endswith("-") or m.group(0).lstrip().startswith("-") else value

    @classmethod
    def zero(cls) -> "Money":
        return cls(0)

    # -- arithmetic -----------------------------------------------------------
    def __add__(self, other: "Money") -> "Money":
        return Money(self.cents + self._cents(other))

    def __sub__(self, other: "Money") -> "Money":
        return Money(self.cents - self._cents(other))

    def __mul__(self, n: int) -> "Money":
        if not isinstance(n, int) or isinstance(n, bool):
            raise TypeError("money can only be multiplied by a whole number")
        return Money(self.cents * n)

    __rmul__ = __mul__

    def __neg__(self) -> "Money":
        return Money(-self.cents)

    @staticmethod
    def _cents(other: "Money") -> int:
        if not isinstance(other, Money):
            raise TypeError(f"expected Money, got {type(other).__name__}")
        return other.cents

    # -- reading --------------------------------------------------------------
    @property
    def decimal(self) -> Decimal:
        return (Decimal(self.cents) / 100).quantize(Decimal("0.01"))

    def __str__(self) -> str:
        return f"-${-self.decimal:,.2f}" if self.cents < 0 else f"${self.decimal:,.2f}"

    def __repr__(self) -> str:
        return f"Money.of('{self.decimal}')"


ZERO = Money(0)
