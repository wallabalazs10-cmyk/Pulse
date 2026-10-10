"""Reading an uploaded file safely (M14.1c).

The file arrives as the raw request body, with its name and any question in
headers. Everything here is about not trusting that: the size is enforced as the
bytes arrive, not after they have all been buffered, and header text is decoded
strictly and bounded.

Pure transport helpers -- no database, no model, no FastAPI -- so each rule can
be tested by itself.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Final
from urllib.parse import unquote

from app.documents.errors import DocumentError, DocumentErrorReason
from app.voice.languages import normalise

#: The most a percent-encoded header may take per character it decodes to
#: (a three-byte character is nine characters of ``%XX%XX%XX``).
_ENCODED_PER_CHAR: Final = 9

FALLBACK_LANGUAGE: Final = "en"


async def read_limited_body(
    stream: AsyncIterator[bytes], *, declared_length: str | None, limit: int
) -> bytes:
    """Collect a request body, refusing as soon as it exceeds ``limit``.

    A declared ``Content-Length`` over the limit is refused before a byte is
    read. The declaration is not trusted either way -- a client may lie or
    stream without one -- so the running total is checked on every chunk.
    """
    if declared_length is not None and declared_length.strip().isdigit():
        if int(declared_length) > limit:
            raise DocumentError(DocumentErrorReason.TOO_LARGE, "declared length")
    received = bytearray()
    async for chunk in stream:
        received += chunk
        if len(received) > limit:
            raise DocumentError(DocumentErrorReason.TOO_LARGE, "streamed length")
    return bytes(received)


def decode_header_text(value: str | None, *, max_chars: int) -> str | None:
    """A percent-encoded UTF-8 header, decoded. ``None`` when absent or blank.

    Raises ``ValueError`` for text that is not valid UTF-8, or that is longer
    than ``max_chars`` once decoded. HTTP headers carry ASCII, so the client
    encodes names and questions; anything else is refused rather than guessed at.
    """
    if value is None or not value.strip():
        return None
    if len(value) > max_chars * _ENCODED_PER_CHAR:
        raise ValueError("The header is too long.")
    try:
        text = unquote(value, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ValueError("The header is not valid UTF-8.") from None
    text = text.strip()
    if len(text) > max_chars:
        raise ValueError("The header is too long.")
    return text or None


def request_language(preferred: str | None, accept_language: str | None) -> str:
    """The language to answer in: the app's own header, else the browser-style one."""
    if normalise(preferred):
        return normalise(preferred) or FALLBACK_LANGUAGE
    if accept_language:
        first = accept_language.split(",")[0].split(";")[0]
        if normalise(first):
            return normalise(first) or FALLBACK_LANGUAGE
    return FALLBACK_LANGUAGE


def http_status(reason: DocumentErrorReason) -> int:
    """The HTTP status for a refused file."""
    if reason in (DocumentErrorReason.TOO_LARGE, DocumentErrorReason.IMAGE_TOO_LARGE):
        return 413
    if reason is DocumentErrorReason.UNSUPPORTED_TYPE:
        return 415
    if reason is DocumentErrorReason.READER_UNAVAILABLE:
        return 503
    return 422


__all__ = [
    "FALLBACK_LANGUAGE",
    "decode_header_text",
    "http_status",
    "read_limited_body",
    "request_language",
]
