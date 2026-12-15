"""The claim this project is built on, checked like any other test.

    python tools/premise_check.py dryrun-baseline.json dryrun-thrifty.json

Reading the real checkout page has to beat guessing from the advertised price. If it ever
stops beating it, either the test world has gone soft or the premise is wrong -- and either
way nobody should find that out from a README. So CI fails here instead.
"""
from __future__ import annotations

import json
import pathlib
import sys


def right(path: str) -> int:
    results = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))["results"]
    return sum(1 for r in results if r["correct"] is True)


def main(argv: list[str]) -> int:
    reading, guessing = right(argv[1]), right(argv[2])
    total = len(json.loads(pathlib.Path(argv[1]).read_text(encoding="utf-8"))["results"])
    print(f"reading the checkout page: {reading}/{total} · "
          f"guessing from the advertised price: {guessing}/{total}")
    if guessing >= reading:
        print("FAIL: the advertised price is no longer a trap. Check the world, or the claim.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
