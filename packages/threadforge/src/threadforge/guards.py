"""Upload size, XML-bomb, rate-limit (B34) and file-path guards of the HTTP server."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Sequence
from pathlib import Path
from threading import Lock

from threadforge._paths import FIXTURES_DIR

MAX_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MiB — measured reject above this
RATE_LIMIT_N = 20
RATE_LIMIT_WINDOW_S = 2.0

_HITS: dict[str, deque[float]] = defaultdict(deque)
_LOCK = Lock()


class GuardError(ValueError):
    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def reject_xml_bomb(data: bytes) -> None:
    """Reject DTD / entity expansion bombs before parse.

    Measured: presence of ``<!DOCTYPE`` or ``<!ENTITY`` (case-insensitive) in the
    leading 64 KiB, or payload larger than ``MAX_UPLOAD_BYTES``.
    """
    if len(data) > MAX_UPLOAD_BYTES:
        raise GuardError("upload_too_large", f"payload {len(data)} > {MAX_UPLOAD_BYTES}", 413)
    head = data[:65536].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise GuardError("xml_bomb", "DOCTYPE/ENTITY declaration refused", 400)


def check_upload_size(n: int) -> None:
    if n > MAX_UPLOAD_BYTES:
        raise GuardError("upload_too_large", f"content-length {n} > {MAX_UPLOAD_BYTES}", 413)


def rate_limit_hit(key: str, now: float | None = None) -> bool:
    """Return True if this hit is over the limit (should 429)."""
    t = now if now is not None else time.monotonic()
    with _LOCK:
        q = _HITS[key]
        cutoff = t - RATE_LIMIT_WINDOW_S
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= RATE_LIMIT_N:
            return True
        q.append(t)
        return False


def reset_rate_limits() -> None:
    with _LOCK:
        _HITS.clear()


#: How every IFC file starts (ISO 10303-21); an upload without it has to be XML.
IFC_SIGNATURE = b"ISO-10303-21;"

# Where a bare name such as ``sample_pid.xml`` is looked up, in this order.
_FIXTURE_FOLDERS = (
    FIXTURES_DIR,
    FIXTURES_DIR / "public",
    FIXTURES_DIR / "public" / "dexpi13" / "pids",
    FIXTURES_DIR / "public" / "dexpi13",
)


def _inside(path: Path, folders: Sequence[Path]) -> bool:
    return any(path.is_relative_to(folder.resolve()) for folder in folders)


def _resolved(path: Path, raw: object) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError) as exc:  # a loop of links, a NUL byte
        raise GuardError("bad_path", f"not a usable path: {raw!r}", 422) from exc


def _as_path(raw: object) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise GuardError("bad_path", f"not a usable path: {raw!r}", 422)
    return Path(raw)


def client_input_file(raw: object, uploads: Path) -> Path:
    """The file a client may have the server read: its upload or a bundled fixture.

    ``raw`` is the path ``POST /upload`` answered with, or the name of a bundled
    fixture. Links are followed before the check. A path outside those folders is
    refused whether or not anything is there, so the answer tells nothing about
    the server's other files.
    """
    given = _as_path(raw)
    allowed = (uploads, FIXTURES_DIR)
    candidates = [given] if given.is_absolute() else [folder / given for folder in _FIXTURE_FOLDERS]
    inside = [p for p in (_resolved(c, raw) for c in candidates) if _inside(p, allowed)]
    if not inside:
        raise GuardError(
            "path_not_allowed",
            "only an uploaded file (the path POST /upload returned) or the name of a bundled fixture can be read",
            403,
        )
    for path in inside:
        if path.is_file():
            return path
    raise GuardError("file_not_found", f"no uploaded file or bundled fixture {raw!r}", 404)


def client_output_dir(raw: object, own_folder: Path) -> Path:
    """The folder a client may have the server write to: its session's own, or one inside it."""
    path = _resolved(own_folder / _as_path(raw), raw)
    if not _inside(path, (own_folder,)):
        raise GuardError(
            "path_not_allowed",
            "files are written inside this key's own folder; give output_dir as a name relative to it",
            403,
        )
    return path
