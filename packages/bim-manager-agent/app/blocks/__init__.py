"""``app.blocks`` is the vendored ``mep_coordination`` kit, mounted in place.

The kit's own modules import each other as ``app.blocks.geometry_engine`` and
``app.blocks.ifc_loader``. Rather than rewrite those imports -- which would mean
editing vendored files, which VENDOR.lock exists to forbid -- this package
points its ``__path__`` at the pinned directory. Import machinery then resolves
``app.blocks.X`` to ``vendor/mep_coordination/X.py`` verbatim.

The pin is enforced separately by ``scripts/vendor_kit.py --check`` in CI, so a
block cannot be quietly edited here: it is changed upstream in the kit repository
and re-pinned, or it is not changed at all.

Two functions are replaced at import, in the open and without touching the pinned
files. The kit's distance between two meshes looks only at their vertices and
overstates the gap beside any long straight run; ``app/kit/distance.py`` says why
and measures the surfaces. The pinned file still decides what the distance means.
The kit's check that a file is whole looks for the end mark in the last 4 KB only,
so it calls a model with a long digital signature behind the mark cut short. It
gives way to the check an upload has already passed.
"""
from __future__ import annotations

from app.paths import VENDOR_DIR

if not VENDOR_DIR.is_dir():  # pragma: no cover - a broken checkout, not a code path
    raise ImportError(
        f"vendored kit missing at {VENDOR_DIR}. "
        "Run: python scripts/vendor_kit.py --sync --repo <upstream kit repository>"
    )

__path__ = [str(VENDOR_DIR)]

from app.blocks import geometry_engine, ifc_loader  # noqa: E402 -- resolvable only once __path__ is set
from app.kit.distance import surface_distance  # noqa: E402
from eng_common.ifc import require_whole_model  # noqa: E402

geometry_engine._min_distance = surface_distance
ifc_loader.require_whole = require_whole_model
