#!/usr/bin/env python3
"""Generate, and check, the reference tables in the root README.md.

Each table is produced from the thing it describes, never typed by hand:

* HTTP endpoints of each service: method + path + summary from the committed
  ``openapi.json`` of that package.
* ThreadForge CLI subcommands: parsed from the real ``threadforge --help`` output.
* ThreadForge MCP tools: a ``tools/list`` request sent to the real
  ``threadforge-mcp`` stdio server, i.e. the server's own registry.

The README holds each table between ``<!-- generated:NAME -->`` and
``<!-- /generated:NAME -->`` markers.

    uv run python scripts/readme_reference.py            # print the tables
    uv run python scripts/readme_reference.py --write    # rewrite them in README.md
    uv run python scripts/readme_reference.py --check    # exit 1 if README.md is stale

``--check`` also compares, per service, the set of endpoints listed in README.md
with the set in ``openapi.json`` in both directions and prints the differences.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"

SPECS = {
    "threadforge-endpoints": ROOT / "packages" / "threadforge" / "openapi.json",
    "mep-judge-endpoints": ROOT / "packages" / "bim-manager-agent" / "openapi.json",
}
HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
ROW_ENDPOINT = re.compile(r"^\|\s*`(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)`\s*\|\s*`([^`]+)`\s*\|")


def _block(name: str) -> re.Pattern[str]:
    return re.compile(
        rf"(<!-- generated:{re.escape(name)} -->\n)(.*?)(<!-- /generated:{re.escape(name)} -->)",
        re.DOTALL,
    )


def spec_endpoints(spec: Path) -> list[tuple[str, str, str]]:
    data = json.loads(spec.read_text(encoding="utf-8"))
    rows: list[tuple[str, str, str]] = []
    for path, ops in data["paths"].items():
        for method, op in ops.items():
            if method in HTTP_METHODS:
                rows.append((method.upper(), path, str(op.get("summary") or op.get("operationId") or "")))
    return sorted(rows, key=lambda r: (r[1], HTTP_METHODS.index(r[0].lower())))


def endpoints_table(spec: Path) -> str:
    lines = ["| Method | Path | Summary |", "| --- | --- | --- |"]
    lines += [f"| `{m}` | `{p}` | {s} |" for m, p, s in spec_endpoints(spec)]
    return "\n".join(lines) + "\n"


def _executable(name: str) -> str:
    """The console script from the active environment (``uv run`` puts it first on PATH)."""
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"{name} not found on PATH: run this script with `uv run` after `uv sync`")
    return found


def cli_subcommands() -> list[tuple[str, str]]:
    out = subprocess.run([_executable("threadforge"), "--help"], check=True, capture_output=True, text=True).stdout
    choices = re.search(r"\{([a-z0-9,-]+)\}", out)
    if choices is None:
        raise SystemExit("threadforge --help printed no subcommand list")
    names = choices.group(1).split(",")
    helps: dict[str, str] = {}
    for line in out.splitlines():
        m = re.match(r"^ {4}(\S+)\s{2,}(.+)$", line)
        if m and m.group(1) in names:
            helps[m.group(1)] = m.group(2).strip()
    missing = [n for n in names if n not in helps]
    if missing:
        raise SystemExit(f"threadforge --help gave no help text for {missing}")
    return [(n, helps[n]) for n in names]


def cli_table() -> str:
    lines = ["| Command | Purpose |", "| --- | --- |"]
    lines += [f"| `threadforge {n}` | {h} |" for n, h in cli_subcommands()]
    return "\n".join(lines) + "\n"


def mcp_tools() -> list[tuple[str, str]]:
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
    proc = subprocess.run(
        [_executable("threadforge-mcp")], input=request, check=True, capture_output=True, text=True, timeout=120
    )
    reply = json.loads(proc.stdout.strip().splitlines()[0])
    if "result" not in reply:
        raise SystemExit(f"threadforge-mcp tools/list failed: {reply}")
    return [(t["name"], t["description"]) for t in reply["result"]["tools"]]


def mcp_table() -> str:
    lines = ["| Tool | Description |", "| --- | --- |"]
    lines += [f"| `{n}` | {d} |" for n, d in mcp_tools()]
    return "\n".join(lines) + "\n"


def generated() -> dict[str, str]:
    blocks = {name: endpoints_table(spec) for name, spec in SPECS.items()}
    blocks["threadforge-cli"] = cli_table()
    blocks["threadforge-mcp-tools"] = mcp_table()
    return blocks


def render(text: str, blocks: dict[str, str]) -> str:
    for name, body in blocks.items():
        match = _block(name).search(text)
        if match is None:
            raise SystemExit(f"README.md has no <!-- generated:{name} --> block")
        text = text[: match.start(2)] + body + text[match.end(2) :]
    return text


def readme_endpoints(text: str, name: str) -> set[tuple[str, str]]:
    match = _block(name).search(text)
    if match is None:
        raise SystemExit(f"README.md has no <!-- generated:{name} --> block")
    found: set[tuple[str, str]] = set()
    for line in match.group(2).splitlines():
        row = ROW_ENDPOINT.match(line)
        if row:
            found.add((row.group(1), row.group(2)))
    return found


def check(text: str, blocks: dict[str, str]) -> int:
    failures = 0
    for name, spec in SPECS.items():
        in_spec = {(m, p) for m, p, _ in spec_endpoints(spec)}
        in_readme = readme_endpoints(text, name)
        only_spec = sorted(in_spec - in_readme)
        only_readme = sorted(in_readme - in_spec)
        rel = spec.relative_to(ROOT)
        print(f"{name}: {rel} has {len(in_spec)} endpoints, README.md lists {len(in_readme)}")
        print(f"  in {rel} but not in README.md: {only_spec or 'none'}")
        print(f"  in README.md but not in {rel}: {only_readme or 'none'}")
        failures += len(only_spec) + len(only_readme)
    for name, body in blocks.items():
        match = _block(name).search(text)
        current = match.group(2) if match else None
        state = "up to date" if current == body else "STALE"
        print(f"block {name}: {state}")
        failures += current != body
    print("README reference check: " + ("PASS" if failures == 0 else f"FAIL ({failures})"))
    return 0 if failures == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="rewrite the generated blocks in README.md")
    mode.add_argument("--check", action="store_true", help="fail if README.md differs from the sources")
    args = parser.parse_args()
    blocks = generated()
    if args.write:
        README.write_text(render(README.read_text(encoding="utf-8"), blocks), encoding="utf-8")
        print(f"wrote {len(blocks)} blocks to {README.relative_to(ROOT)}")
        return 0
    if args.check:
        return check(README.read_text(encoding="utf-8"), blocks)
    for name, body in blocks.items():
        sys.stdout.write(f"<!-- generated:{name} -->\n{body}<!-- /generated:{name} -->\n\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
