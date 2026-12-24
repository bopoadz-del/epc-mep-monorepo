"""Locations of ThreadForge's data files and of its default run output.

ThreadForge reads data that is not Python code: the default P&ID fixtures, the
vendored public DEXPI/IFC/MSPDI fixtures and the Alembic migrations. Two layouts
are supported:

* **Installed wheel** — the build ships that data inside the package, at
  ``threadforge/_data/`` (see ``[tool.hatch.build.targets.wheel.force-include]``
  in ``pyproject.toml``).
* **Source checkout** (editable install, monorepo, ``PYTHONPATH=src``) — the data
  sits in the distribution directory: the nearest ancestor of this package whose
  ``pyproject.toml`` declares ``[project] name = "threadforge"``.

Both are found from this file's location, never from the process working
directory and never by counting parent directories.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

DIST_NAME = "threadforge"
BUNDLED_DIRNAME = "_data"
PACKAGE_DIR = Path(__file__).resolve().parent


def _declares_threadforge(pyproject: Path) -> bool:
    try:
        meta = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return False
    project = meta.get("project")
    return isinstance(project, dict) and project.get("name") == DIST_NAME


def find_source_root(package_dir: Path) -> Path | None:
    """Distribution directory of a source checkout that contains ``package_dir``, if any."""
    for parent in package_dir.parents:
        pyproject = parent / "pyproject.toml"
        if pyproject.is_file() and _declares_threadforge(pyproject):
            return parent
    return None


def resolve_data_root(package_dir: Path) -> Path:
    """Directory that holds ``fixtures/``, ``alembic/`` and ``alembic.ini``."""
    bundled = package_dir / BUNDLED_DIRNAME
    if (bundled / "fixtures").is_dir():
        return bundled
    source = find_source_root(package_dir)
    if source is not None and (source / "fixtures").is_dir():
        return source
    raise FileNotFoundError(
        f"ThreadForge data files not found: neither {bundled} (installed wheel) nor a source "
        f"checkout with fixtures/ above {package_dir} exists"
    )


SOURCE_ROOT: Path | None = find_source_root(PACKAGE_DIR)
DATA_ROOT: Path = resolve_data_root(PACKAGE_DIR)
FIXTURES_DIR: Path = DATA_ROOT / "fixtures"
PUBLIC_FIXTURES_DIR: Path = FIXTURES_DIR / "public"
ALEMBIC_INI: Path = DATA_ROOT / "alembic.ini"
ALEMBIC_DIR: Path = DATA_ROOT / "alembic"


def default_output_dir() -> Path:
    """Run output: ``output/`` of the source checkout, else ``./output`` of the caller.

    An installed wheel never writes into its own package directory.
    """
    if SOURCE_ROOT is not None:
        return SOURCE_ROOT / "output"
    return Path.cwd() / "output"


def default_openapi_path() -> Path:
    """Committed ``openapi.json`` of the source checkout, else ``./openapi.json``."""
    if SOURCE_ROOT is not None:
        return SOURCE_ROOT / "openapi.json"
    return Path.cwd() / "openapi.json"
