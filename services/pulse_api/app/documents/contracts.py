"""Types and limits for document import."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class DocumentKind(StrEnum):
    PDF = "PDF"
    DOCX = "DOCX"
    IMAGE = "IMAGE"
    """Read by the picture reader (M14.2), not by text extraction."""


@dataclass(frozen=True, slots=True)
class DocumentLimits:
    """What Pulse is willing to open. Every bound is checked, none assumed."""

    max_bytes: int = 10 * 1024 * 1024
    """The upload itself (M14 decision: 10 MB)."""

    max_pages: int = 50
    """PDF pages (M14 decision: 50). A DOCX has no reliable page count, so it
    is bounded by ``max_text_chars`` instead."""

    max_text_chars: int = 250_000
    """Extracted text, about 50 dense pages. Past it the import is refused
    rather than quietly cut: a document read halfway is a document
    misrepresented."""

    max_docx_uncompressed_bytes: int = 64 * 1024 * 1024
    """Sum of every entry's declared size in a DOCX archive."""

    max_docx_xml_bytes: int = 16 * 1024 * 1024
    """The body part, ``word/document.xml``, once decompressed."""

    max_docx_entries: int = 2_000

    max_docx_compression_ratio: int = 200
    """Per entry, for entries over 1 MiB. Real XML compresses 10-50x."""

    timeout_seconds: float = 20.0

    max_image_bytes: int = 3 * 1024 * 1024
    """A picture, whole. The model's own limit is about 5 MB and may count the
    base64 form, which is a third larger; 3 MB stays clear of it."""

    ocr_timeout_seconds: float = 60.0
    """Reading a picture is a model call, not a parse, so it gets longer."""

    max_ocr_pages: int = 10
    """Scanned PDF pages Pulse will read in one upload (M14.4). Every page is a
    model call, and the app waits about 90 seconds for the answer, so this is
    far lower than ``max_pages``. Over it the file is refused, not read halfway."""

    ocr_concurrency: int = 3
    """Pages read at the same time."""

    ocr_total_timeout_seconds: float = 75.0
    """Rendering and reading every scanned page together. Kept under the app's
    own upload timeout, so the person gets an answer rather than silence."""


DEFAULT_LIMITS: Final = DocumentLimits()


@dataclass(frozen=True, slots=True)
class DetectedType:
    kind: DocumentKind
    mime_type: str


@dataclass(frozen=True, slots=True)
class ExtractedDocument:
    kind: DocumentKind
    text: str
    pages: int | None
    """``None`` when the format has no page count (DOCX)."""
