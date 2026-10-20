"""Reading text out of PDF and DOCX files.

**The type comes from the content.** A file called ``invoice.pdf`` that is
really a zip is a zip; the name is the sender's claim, the bytes are the fact.

**Nothing is run.** PDF text comes from the text layer only; DOCX is read as
XML. No macro, script, link, embedded object or external reference is
followed, and DOCX is refused outright if its XML declares a DTD -- a word
processor never needs one, and entity expansion is how XML parsers get bombed.

**Limits are checked before the work they guard.** Size first, then the page
count, then the archive's declared expansion, and only then the text itself.

**Extraction is CPU work on untrusted data**, so :func:`extract_document`
runs it off the event loop with a time budget. A thread cannot be killed: on a
timeout the caller is released at once and the worker finishes on its own,
bounded by the page and size limits.
"""

from __future__ import annotations

import asyncio
import io
import re
import unicodedata
import xml.etree.ElementTree as ET  # noqa: S405, RUF100 - DTDs are refused before parsing
import zipfile
from dataclasses import dataclass

from app.documents.contracts import (
    DEFAULT_LIMITS,
    DetectedType,
    DocumentKind,
    DocumentLimits,
    ExtractedDocument,
)
from app.documents.errors import DocumentError, DocumentErrorReason

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_DOCX_BODY = "word/document.xml"

_IMAGE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TRAILING_SPACE = re.compile(r"[ \t]+\n")
_BLANK_RUNS = re.compile(r"\n{3,}")


def detect(data: bytes) -> DetectedType | None:
    """What this file is, from its bytes; ``None`` when Pulse cannot read it."""
    # A PDF's header may be preceded by a little junk (the spec allows 1 KiB).
    if b"%PDF-" in data[:1024]:
        return DetectedType(DocumentKind.PDF, "application/pdf")
    for signature, mime in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return DetectedType(DocumentKind.IMAGE, mime)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return DetectedType(DocumentKind.IMAGE, "image/webp")
    if data.startswith(b"PK\x03\x04") and _is_docx(data):
        return DetectedType(
            DocumentKind.DOCX,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    return None


def _is_docx(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _DOCX_BODY in archive.namelist()
    except (zipfile.BadZipFile, OSError, ValueError):
        return False


async def extract_document(
    data: bytes, limits: DocumentLimits = DEFAULT_LIMITS
) -> ExtractedDocument:
    """Extract text off the event loop, within ``limits.timeout_seconds``."""
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(extract_document_sync, data, limits),
            timeout=limits.timeout_seconds,
        )
    except TimeoutError as exc:
        raise DocumentError(DocumentErrorReason.TIMEOUT, "extraction timed out") from exc


def extract_document_sync(
    data: bytes, limits: DocumentLimits = DEFAULT_LIMITS
) -> ExtractedDocument:
    """Extract text from a PDF or DOCX, or raise :class:`DocumentError`."""
    if not data:
        raise DocumentError(DocumentErrorReason.EMPTY)
    if len(data) > limits.max_bytes:
        raise DocumentError(DocumentErrorReason.TOO_LARGE, f"{len(data)} bytes")

    detected = detect(data)
    if detected is None:
        raise DocumentError(DocumentErrorReason.UNSUPPORTED_TYPE)
    if detected.kind is DocumentKind.PDF:
        return _extract_pdf(data, limits)
    if detected.kind is DocumentKind.DOCX:
        return _extract_docx(data, limits)
    raise DocumentError(
        DocumentErrorReason.UNSUPPORTED_TYPE, "images are read by OCR, not text extraction"
    )


@dataclass(frozen=True, slots=True)
class PdfPage:
    """One PDF page as the text layer sees it (M14.4)."""

    text: str
    """Its extracted text, normalised; empty when the page has none."""

    has_image: bool
    """Whether the page draws a picture. A page with no text *and* a picture is
    a scan; a page with neither is just blank, and is not worth a model call."""

    @property
    def needs_reading(self) -> bool:
        return not self.text and self.has_image


async def extract_pdf_pages(
    data: bytes, limits: DocumentLimits = DEFAULT_LIMITS
) -> tuple[PdfPage, ...]:
    """A PDF page by page, off the event loop, within ``limits.timeout_seconds``.

    The same checks as :func:`extract_document`: size, type, encryption, page
    count and text size. It does not decide that a document with no text is an
    error -- the caller may still be able to read its pages as pictures.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(extract_pdf_pages_sync, data, limits),
            timeout=limits.timeout_seconds,
        )
    except TimeoutError as exc:
        raise DocumentError(DocumentErrorReason.TIMEOUT, "extraction timed out") from exc


def extract_pdf_pages_sync(
    data: bytes, limits: DocumentLimits = DEFAULT_LIMITS
) -> tuple[PdfPage, ...]:
    if not data:
        raise DocumentError(DocumentErrorReason.EMPTY)
    if len(data) > limits.max_bytes:
        raise DocumentError(DocumentErrorReason.TOO_LARGE, f"{len(data)} bytes")
    detected = detect(data)
    if detected is None:
        raise DocumentError(DocumentErrorReason.UNSUPPORTED_TYPE)
    if detected.kind is not DocumentKind.PDF:
        raise DocumentError(DocumentErrorReason.UNSUPPORTED_TYPE, "not a PDF")
    return _pdf_pages(data, limits)


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def _extract_pdf(data: bytes, limits: DocumentLimits) -> ExtractedDocument:
    pages = _pdf_pages(data, limits)
    cleaned = normalise_text("\n\n".join(page.text for page in pages))
    if not cleaned:
        raise DocumentError(DocumentErrorReason.NO_TEXT_LAYER)
    return ExtractedDocument(DocumentKind.PDF, cleaned, len(pages))


def _pdf_pages(data: bytes, limits: DocumentLimits) -> tuple[PdfPage, ...]:
    from pypdf import PdfReader  # imported on use: a missing package must not stop the app booting

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except Exception as exc:
        raise DocumentError(DocumentErrorReason.CORRUPT, type(exc).__name__) from exc

    if reader.is_encrypted:
        # Many PDFs are "encrypted" with an empty user password just to forbid
        # copying; those open. Anything that needs a real password does not.
        try:
            opened = bool(reader.decrypt(""))
        except Exception:
            opened = False
        if not opened:
            raise DocumentError(DocumentErrorReason.ENCRYPTED)

    try:
        count = len(reader.pages)
        if count > limits.max_pages:
            raise DocumentError(DocumentErrorReason.TOO_MANY_PAGES, f"{count} pages")
        pages = list(reader.pages)
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError(DocumentErrorReason.CORRUPT, type(exc).__name__) from exc

    result: list[PdfPage] = []
    total = 0
    for page in pages:
        try:
            text = page.extract_text() or ""
        except Exception as exc:
            raise DocumentError(DocumentErrorReason.CORRUPT, type(exc).__name__) from exc
        total += len(text)
        if total > limits.max_text_chars:
            raise DocumentError(DocumentErrorReason.TEXT_TOO_LONG)
        result.append(PdfPage(normalise_text(text), _page_has_image(page)))
    return tuple(result)


def _page_has_image(page: object) -> bool:
    """Whether the page's resources hold an image.

    Looked up directly in the page's resources rather than by decoding anything:
    this runs on untrusted files, and decoding is the expensive, risky part. A
    picture inside a form XObject is not found; that page is read as blank. When
    the lookup itself fails the answer is yes -- an unreadable page is better
    sent to the reader than silently dropped.
    """
    try:
        resources = page.get("/Resources")  # type: ignore[attr-defined]
        resources = resources.get_object() if resources is not None else None
        xobjects = resources.get("/XObject") if resources is not None else None
        xobjects = xobjects.get_object() if xobjects is not None else None
        if not xobjects:
            return False
        return any(
            xobjects[name].get_object().get("/Subtype") == "/Image" for name in xobjects
        )
    except Exception:
        return True


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------
def _extract_docx(data: bytes, limits: DocumentLimits) -> ExtractedDocument:
    body = _read_docx_body(data, limits)
    if not body.lstrip(b"\xef\xbb\xbf").startswith(b"<"):
        # UTF-16 and the like would hide a DTD from the check below.
        raise DocumentError(DocumentErrorReason.CORRUPT, "unexpected XML encoding")
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise DocumentError(DocumentErrorReason.CORRUPT, "XML declares a DTD")

    paragraphs: list[str] = []
    current: list[str] = []
    total = 0
    try:
        for _, element in ET.iterparse(io.BytesIO(body), events=("end",)):  # noqa: S314
            tag = element.tag
            if tag == f"{_W}t":
                current.append(element.text or "")
            elif tag == f"{_W}tab":
                current.append("\t")
            elif tag in (f"{_W}br", f"{_W}cr"):
                current.append("\n")
            elif tag == f"{_W}p":
                paragraph = "".join(current)
                current.clear()
                paragraphs.append(paragraph)
                total += len(paragraph) + 1
                if total > limits.max_text_chars:
                    raise DocumentError(DocumentErrorReason.TEXT_TOO_LONG)
                element.clear()
    except ET.ParseError as exc:
        raise DocumentError(DocumentErrorReason.CORRUPT, "malformed XML") from exc

    cleaned = normalise_text("\n".join(paragraphs))
    if not cleaned:
        raise DocumentError(DocumentErrorReason.EMPTY, "the document has no text")
    return ExtractedDocument(DocumentKind.DOCX, cleaned, None)


def _read_docx_body(data: bytes, limits: DocumentLimits) -> bytes:
    """``word/document.xml``, after the archive has passed its safety checks."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise DocumentError(DocumentErrorReason.CORRUPT, "not a readable archive") from exc

    with archive:
        entries = archive.infolist()
        if len(entries) > limits.max_docx_entries:
            raise DocumentError(DocumentErrorReason.CORRUPT, "too many archive entries")
        if sum(entry.file_size for entry in entries) > limits.max_docx_uncompressed_bytes:
            raise DocumentError(DocumentErrorReason.TOO_LARGE, "archive expands too far")
        for entry in entries:
            if entry.flag_bits & 0x1:
                raise DocumentError(DocumentErrorReason.ENCRYPTED)
            if (
                entry.file_size > 1024 * 1024
                and entry.file_size > entry.compress_size * limits.max_docx_compression_ratio
            ):
                raise DocumentError(DocumentErrorReason.CORRUPT, "suspicious compression")

        try:
            info = archive.getinfo(_DOCX_BODY)
        except KeyError as exc:
            raise DocumentError(DocumentErrorReason.UNSUPPORTED_TYPE, "no document body") from exc
        if info.file_size > limits.max_docx_xml_bytes:
            raise DocumentError(DocumentErrorReason.TOO_LARGE, "document body too large")
        try:
            with archive.open(info) as stream:
                body = stream.read(limits.max_docx_xml_bytes + 1)
        except (zipfile.BadZipFile, OSError, ValueError, EOFError, RuntimeError) as exc:
            raise DocumentError(DocumentErrorReason.CORRUPT, "unreadable document body") from exc
    if len(body) > limits.max_docx_xml_bytes:
        raise DocumentError(DocumentErrorReason.TOO_LARGE, "document body too large")
    return body


# ---------------------------------------------------------------------------
# Text hygiene
# ---------------------------------------------------------------------------
def normalise_text(text: str) -> str:
    """One canonical form: NFC, LF line ends, no control characters, tidy gaps."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text)
    text = _TRAILING_SPACE.sub("\n", text)
    return _BLANK_RUNS.sub("\n\n", text).strip()


__all__ = [
    "PdfPage",
    "detect",
    "extract_document",
    "extract_document_sync",
    "extract_pdf_pages",
    "extract_pdf_pages_sync",
    "normalise_text",
]
