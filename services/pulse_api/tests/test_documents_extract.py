"""Document extraction (M14.0): what is read, and what is refused.

The files are built here, byte by byte, so every case is visible: a PDF
assembled from a handful of objects, a DOCX zipped from one XML part, and the
hostile variants -- an archive that expands to hundreds of megabytes, a DTD
with entities, a PDF over the page limit.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace

from app.documents import (
    DEFAULT_LIMITS,
    DocumentError,
    DocumentErrorReason,
    DocumentKind,
    DocumentLimits,
    detect,
    extract_document,
    extract_document_sync,
)
from app.documents.extract import normalise_text

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------
def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one line of text per page."""
    count = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(count))
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    for i, text in enumerate(pages):
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content = b"BT /F1 12 Tf 72 720 Td (" + escaped.encode("cp1252") + b") Tj ET"
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Contents {5 + 2 * i} 0 R "
                f"/Resources << /Font << /F1 3 0 R >> >> >>"
            ).encode()
        )
        objects.append(
            f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def make_docx(body_xml: str, *, extra: dict[str, bytes] | None = None) -> bytes:
    document = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}"><w:body>{body_xml}</w:body></w:document>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
        for name, payload in (extra or {}).items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def paragraph(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def refused(
    data: bytes, reason: DocumentErrorReason, limits: DocumentLimits = DEFAULT_LIMITS
) -> None:
    """Assert that extraction raises ``DocumentError`` with exactly ``reason``."""
    try:
        extract_document_sync(data, limits)
    except DocumentError as error:
        assert error.reason is reason, f"expected {reason}, got {error.reason}"
        return
    raise AssertionError(f"expected {reason}, but the document was read")


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------
def test_the_type_comes_from_the_bytes() -> None:
    assert detect(make_pdf(["x"])).kind is DocumentKind.PDF  # type: ignore[union-attr]
    assert detect(make_docx(paragraph("x"))).kind is DocumentKind.DOCX  # type: ignore[union-attr]
    assert detect(b"\x89PNG\r\n\x1a\n" + b"0" * 20).mime_type == "image/png"  # type: ignore[union-attr]
    assert detect(b"\xff\xd8\xff\xe0" + b"0" * 20).mime_type == "image/jpeg"  # type: ignore[union-attr]
    assert detect(b"RIFF\x00\x00\x00\x00WEBPVP8 ").mime_type == "image/webp"  # type: ignore[union-attr]


def test_plain_text_and_unknown_bytes_are_not_documents() -> None:
    assert detect(b"just some text") is None
    assert detect(bytes(range(256))) is None


def test_a_zip_that_is_not_a_docx_is_not_a_document() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", "hello")
    refused(buffer.getvalue(), DocumentErrorReason.UNSUPPORTED_TYPE)


def test_an_image_is_not_text_extraction() -> None:
    refused(b"\x89PNG\r\n\x1a\n" + b"0" * 20, DocumentErrorReason.UNSUPPORTED_TYPE)


# ---------------------------------------------------------------------------
# Size
# ---------------------------------------------------------------------------
def test_nothing_is_refused_as_empty() -> None:
    refused(b"", DocumentErrorReason.EMPTY)


def test_a_file_over_the_size_limit_is_refused_before_anything_else() -> None:
    refused(b"\x00" * (DEFAULT_LIMITS.max_bytes + 1), DocumentErrorReason.TOO_LARGE)


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def test_pdf_text_is_extracted_in_page_order() -> None:
    document = extract_document_sync(make_pdf(["First page", "Second page"]))

    assert document.kind is DocumentKind.PDF
    assert document.pages == 2
    assert document.text.index("First page") < document.text.index("Second page")


def test_pdf_accents_survive() -> None:
    document = extract_document_sync(make_pdf(["Szia, kérem a számlát."]))

    assert "kérem a számlát" in document.text


def test_a_pdf_over_the_page_limit_is_refused() -> None:
    pages = [f"page {n}" for n in range(DEFAULT_LIMITS.max_pages + 1)]

    refused(make_pdf(pages), DocumentErrorReason.TOO_MANY_PAGES)


def test_a_pdf_at_the_page_limit_is_read() -> None:
    pages = [f"page {n}" for n in range(DEFAULT_LIMITS.max_pages)]

    assert extract_document_sync(make_pdf(pages)).pages == DEFAULT_LIMITS.max_pages


def test_a_pdf_with_no_text_is_named_not_returned_empty() -> None:
    refused(make_pdf([""]), DocumentErrorReason.NO_TEXT_LAYER)


def test_a_pdf_with_too_much_text_is_refused_not_cut() -> None:
    limits = replace(DEFAULT_LIMITS, max_text_chars=20)

    refused(
        make_pdf(["This line is longer than twenty characters."]),
        DocumentErrorReason.TEXT_TOO_LONG,
        limits,
    )


def test_a_damaged_pdf_is_named_corrupt() -> None:
    damaged = b"%PDF-1.4\n1 0 obj\n<< garbage"

    try:
        extract_document_sync(damaged)
    except DocumentError as error:
        assert error.reason in (DocumentErrorReason.CORRUPT, DocumentErrorReason.NO_TEXT_LAYER)
    else:
        raise AssertionError("a damaged PDF was read as a document")


def test_a_password_protected_pdf_is_named_encrypted() -> None:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf(["secret"]))))
    writer.encrypt("a-real-password", algorithm="AES-256")
    buffer = io.BytesIO()
    writer.write(buffer)

    refused(buffer.getvalue(), DocumentErrorReason.ENCRYPTED)


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------
def test_docx_paragraphs_are_extracted_in_order() -> None:
    document = extract_document_sync(make_docx(paragraph("Alpha") + paragraph("Béta")))

    assert document.kind is DocumentKind.DOCX
    assert document.pages is None
    assert document.text == "Alpha\nBéta"


def test_docx_tabs_and_breaks_become_whitespace() -> None:
    body = "<w:p><w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t></w:r></w:p>"

    assert extract_document_sync(make_docx(body)).text == "a\tb\nc"


def test_docx_deleted_text_is_not_part_of_the_document() -> None:
    body = (
        "<w:p><w:r><w:t>kept</w:t></w:r>"
        "<w:del><w:r><w:delText>removed</w:delText></w:r></w:del></w:p>"
    )

    assert extract_document_sync(make_docx(body)).text == "kept"


def test_a_docx_table_keeps_its_cell_text() -> None:
    body = (
        "<w:tbl><w:tr>"
        f"<w:tc>{paragraph('cell one')}</w:tc><w:tc>{paragraph('cell two')}</w:tc>"
        "</w:tr></w:tbl>"
    )

    text = extract_document_sync(make_docx(body)).text
    assert "cell one" in text
    assert "cell two" in text


def test_a_docx_with_no_text_is_named_empty() -> None:
    refused(make_docx("<w:p/>"), DocumentErrorReason.EMPTY)


def test_a_docx_with_too_much_text_is_refused() -> None:
    limits = replace(DEFAULT_LIMITS, max_text_chars=30)

    refused(
        make_docx(paragraph("x" * 25) + paragraph("y" * 25)),
        DocumentErrorReason.TEXT_TOO_LONG,
        limits,
    )


def test_a_docx_that_declares_entities_is_refused_before_parsing() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaaaaaaaa">'
        '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>&b;</w:t></w:r></w:p></w:body></w:document>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", bomb)

    refused(buffer.getvalue(), DocumentErrorReason.CORRUPT)


def test_a_docx_whose_xml_is_utf16_is_refused_rather_than_trusted() -> None:
    body = f'<w:document xmlns:w="{W}"><w:body>{paragraph("hi")}</w:body></w:document>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", body.encode("utf-16"))

    refused(buffer.getvalue(), DocumentErrorReason.CORRUPT)


def test_an_archive_that_expands_far_beyond_its_size_is_refused() -> None:
    # 70 MB of zeros deflates to about 70 KB: tiny upload, enormous expansion.
    bomb = make_docx(paragraph("x"), extra={"word/media/pad.bin": b"\x00" * (70 * 1024 * 1024)})
    assert len(bomb) < DEFAULT_LIMITS.max_bytes

    refused(bomb, DocumentErrorReason.TOO_LARGE)


def test_a_single_highly_compressed_entry_is_refused() -> None:
    bomb = make_docx(paragraph("x"), extra={"word/media/pad.bin": b"\x00" * (8 * 1024 * 1024)})

    refused(bomb, DocumentErrorReason.CORRUPT)


def test_an_archive_with_too_many_entries_is_refused() -> None:
    extra = {f"word/media/{n}.bin": b"x" for n in range(DEFAULT_LIMITS.max_docx_entries + 1)}

    refused(make_docx(paragraph("x"), extra=extra), DocumentErrorReason.CORRUPT)


def test_a_truncated_docx_is_refused() -> None:
    whole = make_docx(paragraph("hello"))

    refused(whole[: len(whole) // 2], DocumentErrorReason.UNSUPPORTED_TYPE)


# ---------------------------------------------------------------------------
# Text hygiene and the async wrapper
# ---------------------------------------------------------------------------
def test_text_is_normalised() -> None:
    # Control characters cannot appear in XML, but PDFs produce them freely.
    text = normalise_text("a\x00b  \r\n\r\n\r\n\r\n\r\nc\x07 ")

    assert text == "ab\n\nc"


def test_text_is_put_in_composed_form() -> None:
    assert normalise_text("e\u0301") == "\u00e9"


def test_docx_blank_paragraphs_do_not_pile_up() -> None:
    body = paragraph("a") + paragraph("") * 5 + paragraph("b")

    assert extract_document_sync(make_docx(body)).text == "a\n\nb"


async def test_the_async_wrapper_returns_the_same_document() -> None:
    data = make_docx(paragraph("Hello"))

    assert await extract_document(data) == extract_document_sync(data)


async def test_an_exhausted_time_budget_is_a_named_failure() -> None:
    limits = replace(DEFAULT_LIMITS, timeout_seconds=0.0)

    try:
        await extract_document(make_pdf(["slow"]), limits)
    except DocumentError as error:
        assert error.reason is DocumentErrorReason.TIMEOUT
    else:
        raise AssertionError("a zero time budget still produced a document")


async def test_the_async_wrapper_passes_refusals_through() -> None:
    try:
        await extract_document(b"")
    except DocumentError as error:
        assert error.reason is DocumentErrorReason.EMPTY
    else:
        raise AssertionError("empty input was accepted")
