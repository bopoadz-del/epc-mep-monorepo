#!/usr/bin/env bash
# Install the pinned Blender module and Bonsai source the Bonsai host runs on.
#
#   hosts/bonsai/install.sh PREFIX
#
# Makes PREFIX/venv (Python 3.13, the only one Blender 5.3 has a module for) and
# PREFIX/IfcOpenShell (Bonsai's source at its release tag). Afterwards
#   export HOSTLINK_BONSAI_PYTHON=PREFIX/venv/bin/python
# Needs uv and git, about 1.6 GB of disk and the network (PyPI and github.com).
set -euo pipefail

PREFIX=${1:?usage: install.sh PREFIX}
HERE=$(cd "$(dirname "$0")" && pwd)

# Bonsai is not on PyPI. The package of that name there is an LDAP library.
BONSAI_TAG=bonsai-0.9.0post1
BONSAI_COMMIT=2744f8426bdef98a486406628a121298a5479690
# Bonsai's hipped-roof module imports it when the add-on registers; its Makefile takes it from git too.
POLYSKEL_COMMIT=bd1ce5b2e9dc2028595e6a3e116926e1c58e45dd

mkdir -p "$PREFIX"
PREFIX=$(cd "$PREFIX" && pwd)

uv venv --quiet --allow-existing --python 3.13 "$PREFIX/venv"
PY="$PREFIX/venv/bin/python"
uv pip install --quiet --python "$PY" --require-hashes -r "$HERE/requirements.txt"
uv pip install --quiet --python "$PY" --no-deps \
  "bpypolyskel @ git+https://github.com/prochitecture/bpypolyskel@${POLYSKEL_COMMIT}"

SRC="$PREFIX/IfcOpenShell"
if [ ! -d "$SRC/.git" ]; then
  git clone --quiet --depth 1 --filter=blob:none --sparse --branch "$BONSAI_TAG" \
    https://github.com/IfcOpenShell/IfcOpenShell.git "$SRC" 2>/dev/null
  git -C "$SRC" sparse-checkout set src/bonsai
fi
found=$(git -C "$SRC" rev-parse HEAD)
if [ "$found" != "$BONSAI_COMMIT" ]; then
  echo "Bonsai source is at $found, not at the pinned $BONSAI_COMMIT ($BONSAI_TAG)" >&2
  exit 1
fi

# Importable as "bonsai" from the pinned source, and from nowhere else.
SITE=$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
echo "$SRC/src/bonsai" > "$SITE/bonsai_source.pth"

"$PY" - <<'PY'
import importlib.util
import pathlib

import bpy
import ifcopenshell

spec = importlib.util.find_spec("bonsai")
where = pathlib.Path(spec.origin).resolve() if spec and spec.origin else None
if where is None or "IfcOpenShell/src/bonsai/bonsai" not in where.as_posix():
    raise SystemExit(f"'bonsai' does not come from the pinned source: {where}")
print(f"blender {bpy.app.version_string}, ifcopenshell {ifcopenshell.version}, bonsai source {where.parent}")
PY
echo "export HOSTLINK_BONSAI_PYTHON=$PY"
