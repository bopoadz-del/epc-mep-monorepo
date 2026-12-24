"""eng_common.hashing: streaming sha256 equals hashlib over the whole file."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from eng_common.hashing import CHUNK_SIZE, file_sha256


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_empty_file_is_the_sha256_of_no_bytes(tmp_path: Path) -> None:
    path = _write(tmp_path, "empty.bin", b"")
    assert file_sha256(path) == hashlib.sha256(b"").hexdigest()
    assert file_sha256(path) == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


@pytest.mark.parametrize("chunk_size", [1, 3, 7, 10, 11, 64, CHUNK_SIZE])
def test_digest_does_not_depend_on_chunk_size(tmp_path: Path, chunk_size: int) -> None:
    data = b"ISO-10303-21;HEADER;ENDSEC;"  # 27 bytes: not a multiple of most chunk sizes
    path = _write(tmp_path, "small.ifc", data)
    assert file_sha256(path, chunk_size=chunk_size) == hashlib.sha256(data).hexdigest()


def test_multi_chunk_file_at_the_default_chunk_size(tmp_path: Path) -> None:
    data = os.urandom(2 * CHUNK_SIZE + 12345)  # two full chunks and a partial third
    path = _write(tmp_path, "big.bin", data)
    expected = hashlib.sha256(data).hexdigest()
    assert file_sha256(path) == expected
    assert file_sha256(str(path)) == expected  # str and PathLike both accepted


def test_exact_multiple_of_the_chunk_size(tmp_path: Path) -> None:
    data = bytes(range(256)) * 4  # 1024 bytes
    path = _write(tmp_path, "exact.bin", data)
    assert file_sha256(path, chunk_size=256) == hashlib.sha256(data).hexdigest()


def test_one_byte_changes_the_digest(tmp_path: Path) -> None:
    a = _write(tmp_path, "a.bin", b"x" * 5000)
    b = _write(tmp_path, "b.bin", b"x" * 4999 + b"y")
    assert file_sha256(a, chunk_size=1000) != file_sha256(b, chunk_size=1000)


@pytest.mark.parametrize("chunk_size", [0, -1])
def test_non_positive_chunk_size_is_refused(tmp_path: Path, chunk_size: int) -> None:
    path = _write(tmp_path, "f.bin", b"data")
    with pytest.raises(ValueError, match="chunk_size"):
        file_sha256(path, chunk_size=chunk_size)


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        file_sha256(tmp_path / "missing.ifc")
