#!/usr/bin/env python3
"""ThreadForge end-to-end demo (no network) - writes artefacts under output/.

The sequence lives in the installed package (``threadforge.demo``) so that the
``threadforge demo`` CLI works from a wheel as well as from a source checkout.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from threadforge.demo import run  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ThreadForge end-to-end demo")
    parser.add_argument("--output", type=Path, default=None, help="artefact directory (default: output/)")
    args = parser.parse_args(argv)
    run(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
