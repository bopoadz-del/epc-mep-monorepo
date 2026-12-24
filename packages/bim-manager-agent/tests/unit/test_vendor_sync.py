"""Re-vendoring needs a stated upstream; checking the pin needs nothing but the lock.

The upstream repository is an input, never a default baked into the script, so
these tests build a throwaway upstream as a local git repository and re-vendor
from it. No network is touched.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import scripts.vendor_kit as vk

#: The committed pin and tree, captured before any test points the module elsewhere.
COMMITTED_LOCK = vk.LOCK
COMMITTED_DEST = vk.DEST


def _git(*args: str, cwd: Path) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


@pytest.fixture
def upstream(tmp_path: Path) -> Path:
    """A git repository carrying the vendored kit at KIT_PATH on branch main."""
    repo = tmp_path / "upstream"
    kit = repo / vk.KIT_PATH
    kit.parent.mkdir(parents=True)
    shutil.copytree(COMMITTED_DEST, kit, ignore=shutil.ignore_patterns("__pycache__"))
    _git("init", "--quiet", "--initial-branch=main", cwd=repo)
    _git("add", "-A", cwd=repo)
    _git("commit", "--quiet", "-m", "kit", cwd=repo)
    return repo


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    dest = tmp_path / "vendored" / "mep_coordination"
    lock = tmp_path / "vendored" / "VENDOR.lock"
    dest.parent.mkdir(parents=True)
    monkeypatch.setattr(vk, "DEST", dest)
    monkeypatch.setattr(vk, "LOCK", lock)
    monkeypatch.delenv(vk.UPSTREAM_ENV, raising=False)
    return dest, lock


def test_the_upstream_has_no_default(monkeypatch):
    monkeypatch.delenv(vk.UPSTREAM_ENV, raising=False)
    with pytest.raises(ValueError, match=vk.UPSTREAM_ENV):
        vk.upstream_repo(None)


def test_the_flag_wins_over_the_environment(monkeypatch):
    monkeypatch.setenv(vk.UPSTREAM_ENV, "https://example.invalid/from-env")
    assert vk.upstream_repo("https://example.invalid/from-flag") == "https://example.invalid/from-flag"
    assert vk.upstream_repo(None) == "https://example.invalid/from-env"


def test_sync_without_an_upstream_refuses_and_writes_nothing(isolated, monkeypatch, capsys):
    dest, lock = isolated
    monkeypatch.setattr("sys.argv", ["vendor_kit.py", "--sync"])
    assert vk.main() == 2
    assert vk.UPSTREAM_ENV in capsys.readouterr().err
    assert not lock.exists() and not dest.exists()


def test_sync_clones_the_stated_upstream_and_pins_it(isolated, upstream, monkeypatch):
    dest, lock = isolated
    monkeypatch.setenv(vk.UPSTREAM_ENV, str(upstream))
    monkeypatch.setattr("sys.argv", ["vendor_kit.py", "--sync"])
    assert vk.main() == 0

    pinned = json.loads(lock.read_text(encoding="utf-8"))
    assert pinned["sha"] == _git("rev-parse", "main", cwd=upstream)
    assert pinned["upstream_env"] == vk.UPSTREAM_ENV
    assert "repo" not in pinned, "the lock must not record an account-specific location"
    # Same bytes in, same hashes out: the re-pin matches the committed pin.
    assert pinned["files"] == json.loads(COMMITTED_LOCK.read_text(encoding="utf-8"))["files"]
    # And the offline check accepts what was just written.
    assert vk.check() == 0
    assert sorted(p.name for p in dest.iterdir()) == sorted(pinned["files"])


def test_a_local_clone_of_a_different_repository_is_refused(isolated, upstream, tmp_path):
    dest, lock = isolated
    with pytest.raises(ValueError, match="no remote pointing at the stated upstream"):
        vk.sync("https://example.invalid/some-other-kit", "main", upstream)
    assert not lock.exists()


def test_a_local_clone_of_the_stated_repository_is_accepted(isolated, upstream, tmp_path):
    dest, lock = isolated
    clone = tmp_path / "clone"
    _git("clone", "--quiet", str(upstream), str(clone), cwd=tmp_path)
    pinned = vk.sync(str(upstream) + "/", "main", clone)
    assert pinned["sha"] == _git("rev-parse", "main", cwd=upstream)
    assert vk.check() == 0
