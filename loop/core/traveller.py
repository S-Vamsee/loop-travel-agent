"""The owner's details, and the rule that a merchant only ever receives what it asked for.

The airline needs a date of birth; the hotel does not. The hotel needs a phone number;
the airline does not. `minimal_for` is the only way to turn a Traveller into a payload,
so over-sharing takes a deliberate change here rather than a careless dict copy.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

KNOWN_FIELDS = ("first_name", "last_name", "email", "phone", "date_of_birth", "gender", "address")


class MissingDetail(KeyError):
    """A merchant needs something the owner has not given us. Ask the owner, never invent it."""


@dataclass(frozen=True)
class Traveller:
    first_name: str
    last_name: str
    email: str
    phone: Optional[str] = None
    date_of_birth: Optional[str] = None
    gender: Optional[str] = None
    address: Optional[str] = None

    def minimal_for(self, required: frozenset[str]) -> dict[str, str]:
        """Exactly the required fields, nothing more. Unknown or missing fields raise."""
        unknown = set(required) - set(KNOWN_FIELDS)
        if unknown:
            raise MissingDetail(f"merchant asked for fields we do not recognise: {sorted(unknown)}")
        have = {k: v for k, v in asdict(self).items() if v}
        missing = sorted(set(required) - set(have))
        if missing:
            raise MissingDetail(f"the owner has not given us: {', '.join(missing)}")
        return {k: have[k] for k in sorted(required)}

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"
