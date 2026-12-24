"""Workspace smoke test: the shared library is importable and versioned from its pyproject."""

import tomllib
from pathlib import Path

import eng_common

COMMON_PYPROJECT = Path(__file__).resolve().parents[1] / "libs" / "common" / "pyproject.toml"


def test_eng_common_version_matches_pyproject() -> None:
    declared = tomllib.loads(COMMON_PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert isinstance(eng_common.__version__, str)
    assert eng_common.__version__
    assert eng_common.__version__ == declared
