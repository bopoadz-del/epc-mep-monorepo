"""Content hashing of files.

One streaming implementation for every package: a model, a fixture or an
artefact is identified by the sha256 of its bytes, never by its name or mtime.
The file is read in fixed-size chunks, so a 50 MB IFC costs one chunk of
memory rather than the whole file.
"""

from __future__ import annotations

import hashlib
import os

#: Read size per chunk. 1 MiB: large enough that the syscall count is noise on a
#: model-sized file, small enough that hashing never holds the file in memory.
CHUNK_SIZE: int = 1024 * 1024


def file_sha256(path: str | os.PathLike[str], chunk_size: int = CHUNK_SIZE) -> str:
    """Hex sha256 of the file's bytes, read in ``chunk_size`` chunks.

    The digest does not depend on ``chunk_size``; the argument only bounds
    memory. Raises ``ValueError`` for a non-positive chunk size and the usual
    ``OSError`` subclasses for a path that cannot be read.
    """
    if chunk_size <= 0:
        raise ValueError(f"chunk_size must be positive, got {chunk_size}")
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk_size), b""):
            digest.update(block)
    return digest.hexdigest()


__all__ = ["CHUNK_SIZE", "file_sha256"]
