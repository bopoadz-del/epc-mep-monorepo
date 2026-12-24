"""Reading an uploaded specification into text that can be quoted and located.

The text layer of the file is all this reads. Nothing is guessed at: a page with
no text is reported as a page that was not read, and a file with none at all is
refused with what to do about it, because "no clearance rules found" said about a
scanned document would be a false statement about the project.
"""
from __future__ import annotations

import codecs
import hashlib
import io
import logging
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath

import pypdf

log = logging.getLogger(__name__)

TEXT_SUFFIXES = (".txt", ".md")
PDF_SUFFIX = ".pdf"
PAGE_BREAK = "\n\n"


class UnreadableSpecification(ValueError):
    """The file cannot be read as a specification. The message says what to do."""


@dataclass
class Specification:
    """A document's text, its identity, and where in it a stretch of text lies."""

    name: str
    sha256: str
    text: str
    #: Offset in ``text`` where each PDF page starts. Empty for a plain text file.
    page_starts: list[int] = field(default_factory=list)
    #: PDF pages that hold no text, by page number.
    textless_pages: list[int] = field(default_factory=list)

    def locate(self, start: int, end: int) -> str:
        """The pages, or lines, that ``text[start:end]`` covers."""
        if self.page_starts:
            unit = "page"
            first = bisect_right(self.page_starts, start)
            last = bisect_right(self.page_starts, max(start, end - 1))
        else:
            unit = "line"
            first = self.text.count("\n", 0, start) + 1
            last = self.text.count("\n", 0, max(start, end - 1)) + 1
        return f"{unit} {first}" if first == last else f"{unit}s {first} to {last}"


def read_specification(filename: str, data: bytes, max_chars: int) -> Specification:
    """Read ``data`` as the kind of file its name says it is."""
    # A client may send a whole path; the citation should carry the file's name.
    name = PurePosixPath(PureWindowsPath(filename).name).name
    lower = name.lower()
    if not data:
        raise UnreadableSpecification("the file is empty; upload the specification again")
    digest = hashlib.sha256(data).hexdigest()
    if lower.endswith(TEXT_SUFFIXES):
        spec = Specification(name=name, sha256=digest, text=_decode(data))
        _within(len(spec.text), max_chars)
    elif lower.endswith(PDF_SUFFIX):
        spec = _read_pdf(name, digest, data, max_chars)
    else:
        raise UnreadableSpecification(
            "expected a .pdf, .txt or .md file; export the specification to one of those"
        )
    if not spec.text.strip():
        raise UnreadableSpecification(
            "this PDF has no text in it, only pictures of pages; run text recognition (OCR) "
            "on it, or upload the original document exported to PDF"
            if spec.page_starts
            else "the file holds no text; upload the specification again"
        )
    return spec


def _within(length: int, max_chars: int) -> None:
    if length > max_chars:
        raise UnreadableSpecification(
            f"the document holds more than {max_chars:,} characters of text; upload only the "
            "sections that state separations and clearances"
        )


def _decode(data: bytes) -> str:
    """UTF-8, or UTF-16 where the file says so itself.

    An unmarked file in an older encoding is refused rather than guessed at: a
    wrong guess changes characters, and a citation has to be verbatim.
    """
    utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        text = data.decode("utf-16" if utf16 else "utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UnreadableSpecification(
            "the file is not readable as text; save it as plain text with UTF-8 encoding"
        ) from exc
    if "\x00" in text:
        raise UnreadableSpecification(
            "the file is not a text file, whatever its name says; upload the specification itself"
        )
    return text


def _read_pdf(name: str, digest: str, data: bytes, max_chars: int) -> Specification:
    pages: list[str] = []
    length = 0
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UnreadableSpecification(
                "the PDF is protected with a password; upload a copy without one"
            )
        for page in reader.pages:
            text = _storable(page.extract_text())
            length += len(text)
            _within(length, max_chars)
            pages.append(text)
    except UnreadableSpecification:
        raise
    except Exception as exc:
        # A damaged PDF fails inside the parser in whatever way its damage
        # dictates, so no list of exception types is complete. The cause is
        # logged; the person who uploaded it needs to know what to do.
        log.warning("could not read the PDF %s: %s", digest, exc, exc_info=True)
        raise UnreadableSpecification(
            "the PDF could not be read, it may be damaged or cut short; export it again, "
            "or upload the text as a .txt file"
        ) from exc

    starts, offset = [], 0
    for text in pages:
        starts.append(offset)
        offset += len(text) + len(PAGE_BREAK)
    return Specification(
        name=name,
        sha256=digest,
        text=PAGE_BREAK.join(pages),
        page_starts=starts,
        textless_pages=[n for n, text in enumerate(pages, start=1) if not text.strip()],
    )


def _storable(text: str) -> str:
    """Drop what a broken font table can put in extracted text and no database
    or request body can carry: NUL characters and lone surrogates."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


__all__ = ["Specification", "UnreadableSpecification", "read_specification"]
