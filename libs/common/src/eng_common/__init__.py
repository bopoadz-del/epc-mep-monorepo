"""Shared engineering library for the monorepo packages.

Modules (import them directly; nothing is re-exported here):

- ``eng_common.hashing``     -- streaming sha256 of a file.
- ``eng_common.ifc``         -- open an IFC model; world-coordinate AABB of a product.
- ``eng_common.cad_formats`` -- proprietary CAD formats both services refuse, and the
  IFC export instruction that goes with the refusal.
- ``eng_common.pipe_sizes``  -- bore designations, NPS -> OD (ASME B36.10M), NPS -> DN.
"""

from importlib.metadata import version

__version__: str = version("eng-common")

__all__ = ["__version__"]
