"""What a session was asked, tried, refused, approved and wrote, in the order it happened.

Append-only: an entry is turned into text when it is added, and reading gives back
copies. Nothing a caller holds can change what was recorded. With a path, every
entry is also written as one line of a local file as it is added.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class Record:
    def __init__(self, path: str | Path | None = None):
        self._lines: list[str] = []
        self._path = Path(path) if path else None
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)

    def add(self, what: str, **fields: Any) -> dict[str, Any]:
        entry = {"seq": len(self._lines) + 1, "at": datetime.now(UTC).isoformat(), "what": what, **fields}
        line = json.dumps(entry, sort_keys=True, default=str)
        self._lines.append(line)
        if self._path is not None:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return json.loads(line)  # type: ignore[no-any-return]

    def entries(self, what: str | None = None) -> list[dict[str, Any]]:
        found = [json.loads(line) for line in self._lines]
        return [e for e in found if what is None or e["what"] == what]

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self.entries())

    def __len__(self) -> int:
        return len(self._lines)
