"""What the person is told when a file could not be used (M14.1)."""

from __future__ import annotations

from app.documents.contracts import DEFAULT_LIMITS, DocumentLimits
from app.documents.errors import DocumentErrorReason
from app.language.messages import message


def error_message(
    reason: DocumentErrorReason,
    language: str | None,
    limits: DocumentLimits = DEFAULT_LIMITS,
) -> str:
    """The reason as a sentence in the person's language.

    One fixed sentence per reason. The extraction detail that rides on
    ``DocumentError`` (a page count, a parser's complaint) is for the log; it
    can carry text from inside the file, and the file is not trusted.
    """
    return message(
        f"document_{reason.value.lower()}",
        language,
        max_mb=str(limits.max_bytes // (1024 * 1024)),
        max_image_mb=str(limits.max_image_bytes // (1024 * 1024)),
        max_pages=str(limits.max_pages),
        max_ocr_pages=str(limits.max_ocr_pages),
    )


__all__ = ["error_message"]
