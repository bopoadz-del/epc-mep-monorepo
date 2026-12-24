"""Reading an uploaded specification: what is text, what is not, and where it is."""
from __future__ import annotations

import io

import pypdf
import pytest
from reportlab.pdfgen import canvas

from app.specification import UnreadableSpecification, read_specification

LIMIT = 10_000


def pdf(*pages: str, password: str | None = None) -> bytes:
    """A real PDF with one line of text per page; an empty string is a page with none."""
    out = io.BytesIO()
    sheet = canvas.Canvas(out)
    for text in pages:
        if text:
            sheet.drawString(72, 720, text)
        else:
            sheet.rect(72, 72, 200, 200, fill=1)
        sheet.showPage()
    sheet.save()
    if password is None:
        return out.getvalue()
    writer = pypdf.PdfWriter(clone_from=pypdf.PdfReader(out))
    writer.encrypt(password, algorithm="RC4-128")
    locked = io.BytesIO()
    writer.write(locked)
    return locked.getvalue()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.txt", "Clause 1 – 300 mm".encode()),
        ("a.md", b"\xef\xbb\xbf" + "Clause 1 – 300 mm".encode()),
        ("A.TXT", "Clause 1 – 300 mm".encode("utf-16")),
    ],
)
def test_text_files_are_read_whole_whatever_their_marked_encoding(name, data):
    assert read_specification(name, data, LIMIT).text == "Clause 1 – 300 mm"


def test_a_pdf_gives_its_text_and_the_page_each_stretch_is_on():
    spec = read_specification("a.pdf", pdf("Clause one", "Clause two", "Clause three"), LIMIT)
    two, three = spec.text.index("Clause two"), spec.text.index("Clause three")
    assert spec.locate(two, two + 10) == "page 2"
    assert spec.locate(two, three + 5) == "pages 2 to 3"
    assert spec.textless_pages == []


def test_a_text_file_is_located_by_line():
    spec = read_specification("a.txt", b"one\ntwo\nthree\n", LIMIT)
    assert spec.locate(4, 7) == "line 2"
    assert spec.locate(0, 14) == "lines 1 to 3"


def test_a_scanned_page_among_text_pages_is_named():
    spec = read_specification("a.pdf", pdf("Clause one", "", "Clause three", ""), LIMIT)
    assert spec.textless_pages == [2, 4]


@pytest.mark.parametrize(
    ("name", "data", "says"),
    [
        ("scan.pdf", pdf("", ""), "text recognition"),
        ("locked.pdf", pdf("Clause one", password="secret"), "password"),
        ("cut.pdf", pdf("Clause one")[:200], "could not be read"),
        ("not.pdf", b"hello", "could not be read"),
        ("spec.docx", b"PK\x03\x04", ".pdf, .txt or .md"),
        ("", b"text", ".pdf, .txt or .md"),
        ("empty.txt", b"", "empty"),
        ("blank.txt", b" \n\n ", "no text"),
        ("old.txt", b"\xe9tage 300 mm", "UTF-8"),
        ("binary.txt", b"abc\x00def", "not a text file"),
        ("long.txt", b"x" * (LIMIT + 1), "upload only the sections"),
        ("long.pdf", pdf(*["y" * 80] * 130), "upload only the sections"),
    ],
)
def test_a_file_that_cannot_be_read_says_what_to_do(name, data, says):
    with pytest.raises(UnreadableSpecification) as caught:
        read_specification(name, data, LIMIT)
    assert says in str(caught.value)


@pytest.mark.parametrize("sent", ["C:\\specs\\mep.txt", "/home/x/mep.txt", "mep.txt"])
def test_the_citation_carries_the_file_name_and_not_somebodys_path(sent):
    assert read_specification(sent, b"text", LIMIT).name == "mep.txt"
