"""How big this project is, counted rather than remembered: python tools/count_lines.py

The README quotes these two numbers. They drifted once, because they were typed in by hand
and then code was added. Now they come from here, and tests/test_readme.py fails the build
if the README wanders far from what this prints.
"""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def lines_in(folder: str) -> int:
    return sum(1 for f in (ROOT / folder).rglob("*.py")
               for _ in f.open(encoding="utf-8"))


def main() -> None:
    loop, tests = lines_in("loop"), lines_in("tests")
    print(f"loop   {loop:>6,} lines  ({len(list((ROOT / 'loop').rglob('*.py')))} files)")
    print(f"tests  {tests:>6,} lines  ({len(list((ROOT / 'tests').rglob('*.py')))} files)")
    print(f"ratio  {tests / loop:.2f} lines of test per line of code")


if __name__ == "__main__":
    main()
