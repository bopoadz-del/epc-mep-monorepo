"""Vendor the mep_coordination kit blocks from the upstream kit repository at a pinned SHA.

The blocks are the product's judgement. They are not reimplemented here and they
are not edited here: this script copies them verbatim at a recorded commit and
writes a lock file of per-file sha256. ``--check`` re-verifies, so CI fails if
anyone hand-edits a vendored block instead of changing it upstream and re-pinning.

``--check`` is fully offline: it needs only VENDOR.lock and the vendored tree.
Re-vendoring (``--sync``) needs to know which upstream repository the clone came
from, and that is an explicit input -- ``--repo`` or the ``KIT_UPSTREAM_REPO``
environment variable -- never a default baked into this file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

#: Environment variable naming the upstream kit repository for ``--sync``.
UPSTREAM_ENV = "KIT_UPSTREAM_REPO"
KIT_PATH = "block_store/kits/mep_coordination/bundle/app/blocks"
ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "vendor" / "mep_coordination"
LOCK = ROOT / "VENDOR.lock"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(cmd: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _copy_from(source_repo: Path, sha: str, dest: Path) -> None:
    """Extract KIT_PATH at ``sha`` out of ``source_repo`` into ``dest``."""
    with tempfile.TemporaryDirectory() as tmp:
        tar = Path(tmp) / "kit.tar"
        with tar.open("wb") as fh:
            proc = subprocess.run(
                ["git", "archive", sha, KIT_PATH],
                cwd=source_repo, stdout=fh, stderr=subprocess.PIPE, text=False,
            )
        if proc.returncode != 0:
            raise RuntimeError(f"git archive {sha} failed: {proc.stderr.decode()}")
        _run(["tar", "-xf", str(tar), "-C", tmp])
        extracted = Path(tmp) / KIT_PATH
        if not extracted.is_dir():
            raise RuntimeError(f"{KIT_PATH} absent at {sha}")
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(extracted, dest)
    # __pycache__ is not part of the pin.
    for junk in dest.rglob("__pycache__"):
        shutil.rmtree(junk, ignore_errors=True)
    normalised = _normalise_newlines(dest)
    if normalised:
        print(f"normalised line endings in {normalised} file(s) to LF")


#: Extensions whose content is text and must be pinned in canonical LF form.
TEXT_SUFFIXES = (".py", ".json", ".yaml", ".yml", ".md", ".txt", ".cfg", ".ini")


def _normalise_newlines(dest: Path) -> int:
    """Rewrite extracted text files with LF endings.

    ``git archive`` honours the local core.autocrlf, so running --sync on Windows
    extracts CRLF and running it on Linux extracts LF -- producing two different
    locks for the same commit, and a CI failure that looks like someone edited
    every vendored file. The pin is over content, not over the line-ending
    convention of whoever last ran the sync.
    """
    changed = 0
    for path in sorted(dest.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        raw = path.read_bytes()
        lf = raw.replace(b"\r\n", b"\n")
        if lf != raw:
            path.write_bytes(lf)
            changed += 1
    return changed


def _is_generated(path: Path) -> bool:
    """Bytecode and caches are produced by running the code, not by the pin."""
    return "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo")


def _manifest(dest: Path) -> dict[str, str]:
    return {
        str(p.relative_to(dest)).replace("\\", "/"): _sha256(p)
        for p in sorted(dest.rglob("*"))
        if p.is_file() and not _is_generated(p)
    }


def upstream_repo(cli_value: str | None) -> str:
    """The upstream repository for a re-vendor: ``--repo`` first, then the env var.

    There is deliberately no fallback. A pin records where its bytes came from
    only when someone states it, so a missing value is an error, not a guess.
    """
    value = (cli_value or os.environ.get(UPSTREAM_ENV, "")).strip()
    if not value:
        raise ValueError(
            f"the upstream kit repository is required to re-vendor: pass --repo "
            f"or set {UPSTREAM_ENV}"
        )
    return value


def _normalise_remote(url: str) -> str:
    """Compare remotes by what they name, not by how they were typed."""
    return url.strip().rstrip("/").removesuffix(".git").rstrip("/").lower()


def verify_clone_origin(source_repo: Path, repo: str) -> None:
    """Refuse a local clone none of whose remotes is the stated upstream.

    Without this, ``--repo`` would be a label: anyone could pin a fork's bytes
    while the command line claimed the upstream.
    """
    remotes = _run(["git", "remote", "-v"], cwd=source_repo).splitlines()
    urls = {_normalise_remote(line.split()[1]) for line in remotes if len(line.split()) >= 2}
    if _normalise_remote(repo) not in urls:
        raise ValueError(
            f"{source_repo} has no remote pointing at the stated upstream; "
            "clone the upstream itself, or omit --source to have it cloned"
        )


def vendor(source_repo: Path, sha: str, repo: str) -> dict:
    """Copy the kit out of ``source_repo`` at ``sha`` and rewrite VENDOR.lock."""
    verify_clone_origin(source_repo, repo)
    resolved = _run(["git", "rev-parse", sha], cwd=source_repo)
    _copy_from(source_repo, resolved, DEST)
    lock = {
        # Where the upstream is configured, not who it is: the lock is pin data
        # and must work offline for --check, with no account baked into it.
        "upstream_env": UPSTREAM_ENV,
        "path": KIT_PATH,
        "ref": "main",
        "sha": resolved,
        "files": _manifest(DEST),
    }
    LOCK.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return lock


def sync(repo: str, sha: str, source: Path | None) -> dict:
    """Re-vendor from ``source`` (a clone of ``repo``), or clone ``repo`` first."""
    if source is not None:
        return vendor(source, sha, repo)
    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / "upstream"
        _run(["git", "clone", "--quiet", "--no-checkout", repo, str(clone)])
        return vendor(clone, sha, repo)


def check() -> int:
    """Return 0 when the vendored tree still matches VENDOR.lock exactly."""
    if not LOCK.exists():
        print("VENDOR.lock missing -- run scripts/vendor_kit.py --sync", file=sys.stderr)
        return 1
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    actual = _manifest(DEST)
    expected = lock["files"]
    problems = []
    for name, digest in expected.items():
        if name not in actual:
            problems.append(f"missing: {name}")
        elif actual[name] != digest:
            problems.append(f"edited in place: {name}")
    for name in actual:
        if name not in expected:
            problems.append(f"untracked addition: {name}")
    if problems:
        print(f"vendored kit drifted from pin {lock['sha'][:12]}:", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        print("Change the kit upstream and re-pin. Do not edit vendor/.", file=sys.stderr)
        return 1
    print(f"vendor ok: {len(expected)} files at {lock['sha'][:12]}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="verify the tree matches the lock")
    ap.add_argument(
        "--sync", action="store_true", help="re-copy from the upstream (cloned, or --source)"
    )
    ap.add_argument(
        "--source",
        type=Path,
        help="existing local clone of the upstream (default: clone --repo into a temp dir)",
    )
    ap.add_argument(
        "--repo",
        help=f"upstream kit repository the clone came from (or set {UPSTREAM_ENV}); "
        "required for --sync, unused by --check",
    )
    ap.add_argument("--sha", default="main", help="commit to pin (default: main)")
    args = ap.parse_args()
    if args.check:
        return check()
    if args.sync:
        try:
            repo = upstream_repo(args.repo)
            lock = sync(repo, args.sha, args.source)
        except (ValueError, RuntimeError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"pinned {len(lock['files'])} files at {lock['sha']}")
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
