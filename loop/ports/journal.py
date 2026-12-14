"""What happened, written down as it happens.

Kept deliberately dumb: a kind and some fields. The dashboard, the eval harness and a
trace exporter all read the same stream, so none of them needs its own hook inside the agent.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


class Journal(Protocol):
    def record(self, kind: str, **fields: Any) -> None:
        ...


class NullJournal:
    def record(self, kind: str, **fields: Any) -> None:
        pass


@dataclass
class ListJournal:
    """For tests: assert on what the agent did, not on what it said it did."""

    entries: list[dict] = field(default_factory=list)

    def record(self, kind: str, **fields: Any) -> None:
        self.entries.append({"at": time.time(), "kind": kind, **fields})

    def kinds(self) -> list[str]:
        return [e["kind"] for e in self.entries]

    def of(self, kind: str) -> list[dict]:
        return [e for e in self.entries if e["kind"] == kind]

    def happened(self, kind: str) -> bool:
        return any(e["kind"] == kind for e in self.entries)


@dataclass
class JsonlJournal:
    path: Path
    run_id: str = ""

    def record(self, kind: str, **fields: Any) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"at": time.time(), "run_id": self.run_id, "kind": kind, **fields},
                          default=str)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
