"""scripts/audit.py: what an advisory does to the verdict."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("audit", Path(__file__).parents[1] / "scripts" / "audit.py")
assert SPEC is not None and SPEC.loader is not None
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def _report(*vulns: tuple[str, list[str], list[str]]) -> dict:
    return {
        "dependencies": [
            {"name": "clean", "version": "1.0", "vulns": []},
            {
                "name": "lib",
                "version": "2.0",
                "vulns": [{"id": i, "aliases": a, "fix_versions": f} for i, a, f in vulns],
            },
        ]
    }


@pytest.mark.parametrize(
    ("vulns", "excused", "problems", "notes"),
    [
        ([], {}, 0, 0),
        ([("GHSA-1", [], [])], {}, 1, 0),
        ([("GHSA-1", ["CVE-1"], [])], {"CVE-1": "not reachable"}, 0, 1),
        ([("GHSA-1", ["CVE-1"], ["2.1"])], {"CVE-1": "not reachable"}, 1, 0),
        ([("GHSA-1", [], ["2.1"]), ("GHSA-2", [], [])], {"GHSA-2": "not reachable"}, 1, 1),
        ([], {"CVE-1": "not reachable"}, 1, 0),
    ],
    ids=["clean", "unassessed", "assessed-no-fix", "fix-published", "one-of-each", "stale-entry"],
)
def test_only_an_assessed_advisory_without_a_fix_passes(vulns, excused, problems, notes) -> None:
    found_problems, found_notes = audit.judge(audit.advisories(_report(*vulns)), excused)
    assert (len(found_problems), len(found_notes)) == (problems, notes)
