"""Receiving an uploaded model.

Every upload gets a directory of its own, and the files in it get names made
here. The client's file name is a label to show people. Used as a path it would
let a second ``model.ifc`` replace the first, which an earlier model version
still points at and re-opens for review and diff, and it would let a client
choose where on the disk its bytes go.

An upload is either whole and on disk, or refused and gone. Nothing half
received is left for a later step to find.
"""
from __future__ import annotations

import csv
import logging
import shutil
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import UploadFile

from app.api.errors import UnprocessableModel
from app.blocks.clash_triage import load_programme
from app.kit.systems import InvalidAliasTable, load_system_aliases
from eng_common.cad_formats import IFC_EXPORT_INSTRUCTION, proprietary_cad_format
from eng_common.hashing import file_sha256
from eng_common.ifc import IncompleteModel, require_whole_model

log = logging.getLogger(__name__)

#: One model is checked at a time. The check holds the text of the file, some 200 MB
#: for a model of 47 MB, and more at once would not be done any sooner.
_CHECKING = threading.Lock()

IFC_SUFFIX = ".ifc"
PROGRAMME_SUFFIX = ".csv"
ALIASES_SUFFIX = ".json"

#: As much of a client's file name as is worth keeping to show somebody.
MAX_LABEL = 255


@dataclass(frozen=True)
class StoredUpload:
    """A checked upload on disk, not yet referred to by any model version."""

    directory: Path
    ifc: Path
    ifc_sha256: str
    #: The client's name for the IFC, for display only.
    source_filename: str
    programme: Path | None = None
    aliases: Path | None = None

    def discard(self) -> None:
        _remove(self.directory)


def _remove(directory: Path) -> None:
    def report(_: Callable[..., Any], path: str, exc: BaseException) -> None:
        log.warning("could not remove %s of a refused upload: %s", path, exc)

    shutil.rmtree(directory, onexc=report)


def _label(filename: str) -> str:
    return "".join(c for c in filename if c.isprintable())[:MAX_LABEL]


def _write(upload: UploadFile, directory: Path, suffix: str) -> Path:
    target = directory / f"{uuid.uuid4().hex}{suffix}"
    with target.open("xb") as fh:
        shutil.copyfileobj(upload.file, fh)
    return target


def _given(upload: UploadFile | None, suffix: str, what: str) -> UploadFile | None:
    """The optional file, or ``None`` for an absent or empty form input."""
    if upload is None or not upload.filename:
        return None
    if not upload.filename.lower().endswith(suffix):
        raise UnprocessableModel(f"expected a {suffix} {what}", {"filename": upload.filename})
    return upload


def store_upload(
    root: Path,
    ifc: UploadFile,
    programme: UploadFile | None = None,
    aliases: UploadFile | None = None,
) -> StoredUpload:
    """Write an upload under ``root`` and check it, or refuse it and leave nothing."""
    filename = ifc.filename or ""
    if proprietary_cad_format(filename.lower()) is not None:
        raise UnprocessableModel(IFC_EXPORT_INSTRUCTION, {"filename": ifc.filename})
    if not filename.lower().endswith(IFC_SUFFIX):
        raise UnprocessableModel("expected a .ifc file", {"filename": ifc.filename})
    programme = _given(programme, PROGRAMME_SUFFIX, "programme")
    aliases = _given(aliases, ALIASES_SUFFIX, "system alias table")

    directory = root / uuid.uuid4().hex
    directory.mkdir(parents=True)
    try:
        model_path = _write(ifc, directory, IFC_SUFFIX)
        try:
            with _CHECKING:
                require_whole_model(model_path)
        except IncompleteModel as exc:
            raise UnprocessableModel(
                f"{str(exc).rstrip('.')}. Upload the complete IFC (STEP) export of the model.",
                {"filename": ifc.filename},
            ) from exc

        programme_path = None
        if programme is not None:
            programme_path = _write(programme, directory, PROGRAMME_SUFFIX)
            try:
                load_programme(programme_path)
            except (UnicodeDecodeError, csv.Error) as exc:
                raise UnprocessableModel(
                    f"the programme is not a readable CSV: {exc}. Save it as CSV (UTF-8).",
                    {"filename": programme.filename},
                ) from exc

        aliases_path = None
        if aliases is not None:
            aliases_path = _write(aliases, directory, ALIASES_SUFFIX)
            try:
                load_system_aliases(aliases_path)
            except (UnicodeDecodeError, InvalidAliasTable) as exc:
                reason = str(exc).removeprefix(f"{aliases_path}: ")
                raise UnprocessableModel(
                    f"the system alias table cannot be used: {reason}", {"filename": aliases.filename}
                ) from exc

        return StoredUpload(
            directory=directory,
            ifc=model_path,
            ifc_sha256=file_sha256(model_path),
            source_filename=_label(filename),
            programme=programme_path,
            aliases=aliases_path,
        )
    except BaseException:
        _remove(directory)
        raise
