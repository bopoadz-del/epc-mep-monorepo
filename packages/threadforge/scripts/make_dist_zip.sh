#!/usr/bin/env bash
# Zip of this package's committed tree (HEAD), wherever it sits in the repository.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX="$(git -C "$ROOT" rev-parse --show-prefix)"
mkdir -p "$ROOT/dist"
git -C "$ROOT" archive --format=zip --prefix=threadforge/ -o "$ROOT/dist/threadforge-drop2.zip" "HEAD:${PREFIX}"
echo "Wrote $ROOT/dist/threadforge-drop2.zip"
