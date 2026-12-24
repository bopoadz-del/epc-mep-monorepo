"""Audit every locked dependency against the PyPI advisory service.

    uv run python scripts/audit.py

Exports the whole workspace (all members, all extras) from ``uv.lock`` and runs
pip-audit over it. Any advisory fails the run, with one exception: an advisory
listed in ``NO_FIX_YET`` passes while no fixed release exists. The day a fix is
published the entry stops excusing anything and the run fails until the lock is
upgraded and the entry removed. An entry the audit no longer reports fails too,
so the list cannot go stale.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

#: Advisory id -> why the workspace is not exposed. Only for advisories without
#: a fixed release; see the module docstring.
NO_FIX_YET: dict[str, str] = {
    "CVE-2026-137940": (
        "pillow (needed by reportlab): ImageMath crashes when dividing a crafted 32-bit image by -1. "
        "Nothing here calls ImageMath or opens an uploaded image; the PDF exporters draw text and lines only."
    ),
}


def advisories(report: dict[str, Any]) -> list[dict[str, Any]]:
    """One record per advisory of a pip-audit JSON report."""
    return [
        {
            "package": f"{dep['name']} {dep['version']}",
            "ids": [vuln["id"], *vuln.get("aliases", [])],
            "fixed_in": vuln.get("fix_versions", []),
        }
        for dep in report["dependencies"]
        for vuln in dep.get("vulns", [])
    ]


def judge(found: list[dict[str, Any]], excused: dict[str, str]) -> tuple[list[str], list[str]]:
    """Split the advisories into (problems, notes). No problems means the audit passes."""
    problems: list[str] = []
    notes: list[str] = []
    used: set[str] = set()
    for adv in found:
        label = f"{adv['package']}: {', '.join(adv['ids'])}"
        listed = [i for i in adv["ids"] if i in excused]
        used.update(listed)
        if adv["fixed_in"]:
            problems.append(f"{label} is fixed in {', '.join(adv['fixed_in'])}: upgrade the lock")
        elif listed:
            notes.append(f"{label} has no fixed release. {excused[listed[0]]}")
        else:
            problems.append(f"{label} has no fixed release and is not assessed in NO_FIX_YET")
    problems += [f"{i} is listed in NO_FIX_YET but no longer reported: remove it" for i in excused if i not in used]
    return problems, notes


def run_audit() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        requirements = Path(tmp) / "requirements.txt"
        subprocess.run(
            ["uv", "export", "--quiet", "--frozen", "--all-packages", "--all-extras", "--no-hashes",
             "--no-emit-workspace", "--format", "requirements-txt", "-o", str(requirements)],
            cwd=ROOT, check=True,
        )
        # pip-audit exits 1 when it finds advisories; the report says which.
        proc = subprocess.run(
            [sys.executable, "-m", "pip_audit", "-r", str(requirements), "--disable-pip", "--no-deps",
             "--progress-spinner", "off", "--format", "json"],
            cwd=ROOT, capture_output=True, text=True,
        )
    if proc.returncode not in (0, 1) or not proc.stdout.strip():
        raise RuntimeError(f"pip-audit did not run (exit {proc.returncode}): {proc.stderr.strip()[-2000:]}")
    report: dict[str, Any] = json.loads(proc.stdout)
    return report


def main() -> int:
    report = run_audit()
    skipped = [f"{d['name']}: {d['skip_reason']}" for d in report["dependencies"] if "skip_reason" in d]
    problems, notes = judge(advisories(report), NO_FIX_YET)
    problems += [f"not audited: {s}" for s in skipped]
    print(f"audited {len(report['dependencies'])} locked distributions")
    for note in notes:
        print(f"NOTE {note}")
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
