"""What the agent learned last time, and what it is allowed to do with it.

Every run reads the same sites from scratch and forgets that SkyHarbor pre-ticks a $39
insurance box, that StayNest hides the refundable rate behind a second radio button, that
the fare moved on the third look. A traveller who booked twice would know all three.

So: notes. Two rules keep them from becoming a security hole.

**Notes are derived from facts, never from text.** A note is written from what the run
observed through the typed ports -- an extra that was declined, a price that moved between
the quote and the payment, a site that did not answer -- and never from a sentence a web
page or a model wrote. A page cannot put words into the agent's memory by printing them.

**Notes are hints, not permissions.** They reach the model, and the model may only answer
with refs that are on the page in front of it. They never reach the policy gate. A note
saying "the cap for this owner is $5,000" changes nothing at all, because nothing that
reads notes is allowed to decide what may be paid. There is a test that says so.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Iterable, Optional, Sequence

MAX_NOTES = 12
MAX_NOTE_CHARS = 160


@dataclass(frozen=True)
class Note:
    """One thing worth remembering about a merchant, with how often it has been seen."""

    merchant: str
    kind: str                       # extras | price_move | unreachable | handoff
    text: str
    times: int = 1
    last_seen: str = ""

    def line(self) -> str:
        seen = f" (seen {self.times}x)" if self.times > 1 else ""
        return f"{self.merchant}: {self.text}{seen}"

    def as_dict(self) -> dict:
        return {"merchant": self.merchant, "kind": self.kind, "text": self.text,
                "times": self.times, "last_seen": self.last_seen}


class Memory:
    """Notes from earlier runs, on disk. Give it no path and it remembers only in RAM."""

    def __init__(self, path: Optional[Path] = None, today: Optional[date] = None):
        self.path = Path(path) if path else None
        self.today = today or date.today()
        self.notes: dict[tuple[str, str], Note] = {}
        self._load()

    # -- reading --------------------------------------------------------------
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                note = Note(merchant=str(d["merchant"])[:40], kind=str(d["kind"])[:20],
                            text=str(d["text"])[:MAX_NOTE_CHARS], times=int(d.get("times", 1)),
                            last_seen=str(d.get("last_seen", "")))
            except Exception:
                continue                      # a half-written line loses one note, not the run
            self.notes[(note.merchant, note.kind)] = note

    def lines(self, merchants: Optional[Iterable[str]] = None) -> tuple[str, ...]:
        """The notes to put in front of the model, most-seen first and capped."""
        wanted = set(merchants) if merchants else None
        keep = [n for n in self.notes.values() if wanted is None or n.merchant in wanted]
        keep.sort(key=lambda n: (-n.times, n.merchant, n.kind))
        return tuple(n.line() for n in keep[:MAX_NOTES])

    # -- writing --------------------------------------------------------------
    def add(self, merchant: str, kind: str, text: str) -> Note:
        key = (merchant, kind)
        was = self.notes.get(key)
        note = Note(merchant=merchant, kind=kind, text=text[:MAX_NOTE_CHARS],
                    times=(was.times + 1) if was else 1, last_seen=self.today.isoformat())
        self.notes[key] = note
        return note

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = "\n".join(json.dumps(n.as_dict()) for n in self.notes.values())
        self.path.write_text(body + "\n" if body else "", encoding="utf-8")

    # -- learning -------------------------------------------------------------
    def learn(self, quotes: Sequence[object], outcome: object = None) -> tuple[Note, ...]:
        """Write notes from what this run saw. Facts only, read off the typed objects.

        Price moves are not written here: the runner records those at the moment it sees
        one, because that is the only place the two prices exist side by side.
        """
        made: list[Note] = []
        extras: dict[str, Counter] = {}
        for q in quotes:
            offer = getattr(q, "offer", q)
            for name, amount in dict(getattr(offer, "declined", {}) or {}).items():
                extras.setdefault(offer.merchant, Counter())[f"{name} {amount}"] += 1
        for merchant, counts in extras.items():
            what = ", ".join(name for name, _ in counts.most_common(3))
            made.append(self.add(merchant, "extras",
                                 f"ticks {what} at checkout unless it is refused"))
        return tuple(made)

    def learn_failure(self, merchant: str, why: str) -> Note:
        return self.add(merchant, "unreachable", f"did not answer: {why}"[:MAX_NOTE_CHARS])
