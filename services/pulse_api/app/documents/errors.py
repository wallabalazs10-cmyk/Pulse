"""Why a document could not be imported.

Each failure names its reason. The messages are for logs and for tests -- they
never contain the document's content -- and the API layer turns the reason into
a sentence for the person (M14.1).
"""

from __future__ import annotations

from enum import StrEnum


class DocumentErrorReason(StrEnum):
    EMPTY = "EMPTY"
    """No bytes at all."""

    TOO_LARGE = "TOO_LARGE"
    TOO_MANY_PAGES = "TOO_MANY_PAGES"
    TEXT_TOO_LONG = "TEXT_TOO_LONG"
    UNSUPPORTED_TYPE = "UNSUPPORTED_TYPE"
    ENCRYPTED = "ENCRYPTED"
    CORRUPT = "CORRUPT"

    NO_TEXT_LAYER = "NO_TEXT_LAYER"
    """A readable PDF that holds no text: almost certainly a scan. Reading it
    needs OCR, which is a later step -- and an empty result here would look
    like a document that says nothing."""

    TIMEOUT = "TIMEOUT"


class DocumentError(Exception):
    """A document could not be read. ``reason`` says why."""

    def __init__(self, reason: DocumentErrorReason, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)
