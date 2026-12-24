"""Do the tests catch the failures they claim to? The runner both packages use.

A green suite proves the tests pass. It does not prove they would fail if the
code were wrong, and a test that cannot fail is a comment with a runtime cost.

Each probe breaks one property in the source, runs the tests that are supposed to
notice, and requires them to go red. A probe whose tests stay green is a
*survivor*: a hole in the suite, reported by name. A control is a change that
breaks nothing; one that goes red means the runner is broken.
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Probe:
    name: str
    #: Relative to the package.
    target: str
    find: str
    replace: str
    tests: list[str]
    breaks: str


class _Bench:
    def __init__(self, root: Path) -> None:
        self.root = root
        #: Written while a mutation is applied, removed when it is restored. If a run
        #: is killed mid-probe -- a timeout, a Ctrl-C -- the finally clause never runs
        #: and a sabotaged module is left on disk. The marker turns that into a
        #: refusal to start.
        self.in_flight = root / ".mutation_in_flight"

    def restore_from_marker(self) -> str | None:
        """Undo a mutation left behind by a killed run. Returns what it repaired."""
        if not self.in_flight.exists():
            return None
        payload = json.loads(self.in_flight.read_text(encoding="utf-8"))
        (self.root / payload["target"]).write_text(payload["source"], encoding="utf-8", newline="\n")
        self.in_flight.unlink()
        return f"{payload['probe']} in {payload['target']}"

    def tests_stay_green(self, probe: Probe, source: str) -> tuple[bool, str]:
        path = self.root / probe.target
        self.in_flight.write_text(
            json.dumps({"probe": probe.name, "target": probe.target, "source": source}), encoding="utf-8"
        )
        path.write_text(source.replace(probe.find, probe.replace, 1), encoding="utf-8")
        try:
            result = subprocess.run(
                [sys.executable, "-m", "pytest", *probe.tests, "-q", "-x", "-p", "no:cacheprovider"],
                cwd=str(self.root),
                capture_output=True,
                text=True,
            )
        finally:
            path.write_text(source, encoding="utf-8")
            self.in_flight.unlink(missing_ok=True)
        # 1 is "tests ran and some failed". Anything else is not a verdict on the tests.
        if result.returncode not in (0, 1):
            raise RuntimeError(f"{probe.name}: pytest could not run\n{result.stdout[-1500:]}{result.stderr[-1500:]}")
        return result.returncode == 0, result.stdout[-400:]


def run(root: Path, probes: Sequence[Probe], controls: Collection[str] = ()) -> int:
    """Run every probe against the package at ``root``; 0 when all were caught."""
    bench = _Bench(root)
    repaired = bench.restore_from_marker()
    if repaired:
        print(f"RECOVERED a mutation left by a killed run: {repaired}")
        print("         Re-run to get a clean result.")
        return 1

    survivors, controls_failed, killed = [], [], 0
    for probe in probes:
        source = (root / probe.target).read_text(encoding="utf-8")
        if source.count(probe.find) == 0:
            print(f"SKIP  {probe.name}: anchor not found in {probe.target}")
            survivors.append(f"{probe.name} (anchor missing -- probe is stale)")
            continue
        green, tail = bench.tests_stay_green(probe, source)
        if probe.name in controls:
            if green:
                print(f"OK    {probe.name} (control: suite still green, as expected)")
            else:
                controls_failed.append(probe.name)
                print(f"BAD   {probe.name}: control probe turned the suite red\n{tail}")
        elif green:
            survivors.append(probe.name)
            print(f"ALIVE {probe.name}: tests stayed green.\n      Undetected: {probe.breaks}")
        else:
            killed += 1
            print(f"KILL  {probe.name}: caught. ({probe.breaks})")

    print(f"\n{killed}/{sum(p.name not in controls for p in probes)} mutants killed; {len(survivors)} survived.")
    if survivors:
        print("Survivors are holes in the suite:")
        for name in survivors:
            print(f"  - {name}")
    if controls_failed:
        print(f"Control probes misbehaved: {controls_failed}")
    return 1 if survivors or controls_failed else 0
