"""Where the service's non-Python companions live, resolved from this package.

The vendored kit, its lock, the review UI and the kit's rule schema sit beside
the ``app`` package in the distribution directory (``packages/bim-manager-agent``
in the workspace, the build directory in the image). Every lookup goes through
``PACKAGE_ROOT`` so the layout is stated once, and none of it depends on the
current working directory or on where a repository root happens to be.

The workspace installs this distribution in editable mode, so ``app`` is imported
from the distribution directory and these paths exist.
"""
from __future__ import annotations

from pathlib import Path

#: The distribution directory: the parent of the ``app`` package.
PACKAGE_ROOT = Path(__file__).resolve().parent.parent

#: The pinned ``mep_coordination`` kit, mounted as ``app.blocks``.
VENDOR_DIR = PACKAGE_ROOT / "vendor" / "mep_coordination"

#: Per-file sha256 pin of ``VENDOR_DIR``; reported at ``/health``.
VENDOR_LOCK = PACKAGE_ROOT / "VENDOR.lock"

#: The kit's own clearance-rule JSON schema.
KIT_RULE_SCHEMA = VENDOR_DIR / "clearance_rule.schema.json"

#: The static review UI, served at ``/ui``.
UI_DIR = PACKAGE_ROOT / "ui" / "static"
