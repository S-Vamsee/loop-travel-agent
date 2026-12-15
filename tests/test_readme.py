"""The README has to stay true, and the build is what keeps it that way.

A number typed into a README is a number that rots. These are the claims specific enough to
check cheaply: how big the project is, and that the saved dry-run files the README points a
reader at actually exist and say what the table says they say.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from count_lines import lines_in          # noqa: E402

README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_line_counts_are_not_far_out():
    """Within 5%: close enough to be honest, loose enough not to fail on every commit."""
    claimed = [int(n.replace(",", "")) for n in
               re.search(r"([\d,]+) lines of it, against ([\d,]+) lines of tests", README).groups()]
    for claim, real, what in zip(claimed, (lines_in("loop"), lines_in("tests")), ("code", "tests")):
        assert abs(claim - real) / real < 0.05, \
            f"the README says {claim:,} lines of {what}, there are {real:,}: run tools/count_lines.py"


@pytest.mark.parametrize("name", ["dryrun-baseline.json", "dryrun-thrifty.json", "dryrun-model.json"])
def test_the_results_the_readme_links_to_are_there(name):
    """A table that cites a file nobody can open is a table nobody can check."""
    assert f"]({name})" in README, f"the README should link {name}"
    assert (ROOT / name).exists(), f"{name} is linked from the README but not in the repository"


@pytest.mark.parametrize("name,brain,right", [("dryrun-baseline.json", "everything", 20),
                                              ("dryrun-thrifty.json", "thrifty", 5),
                                              ("dryrun-model.json", "model", 19)])
def test_the_saved_results_say_what_the_table_says(name, brain, right):
    saved = json.loads((ROOT / name).read_text(encoding="utf-8"))
    assert saved["brain"] == brain
    got = sum(1 for r in saved["results"] if r["correct"] is True)
    assert got == right, f"{name} scores {got}/20, the README's table says {right}/20"


def test_the_readme_admits_the_model_row_does_not_repeat():
    """The one row that cannot be reproduced must say so, or the table is a promise it can't keep."""
    assert "does not repeat" in README or "not repeat" in README


def test_the_test_count_in_the_readme_is_the_real_one():
    """The first thing anyone runs is the line in the README. It should not lie to them."""
    import subprocess
    claimed = int(re.search(r"# (\d+) passed", README).group(1))
    out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q"],
                         cwd=ROOT, capture_output=True, text=True, timeout=180).stdout
    # pytest.ini prints one "path: count" line per file here, not a total.
    real = sum(int(n) for n in re.findall(r"^\S+\.py: (\d+)$", out, re.M))
    assert abs(claimed - real) <= 4, \
        f"the README promises {claimed} passing tests; pytest collects {real}"
