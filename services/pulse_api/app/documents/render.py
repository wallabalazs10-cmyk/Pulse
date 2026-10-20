"""Turning PDF pages into pictures (M14.4).

A scanned PDF has no text to extract; each page is a picture. This renders the
pages that need it so the picture reader (:mod:`app.documents.reader`) can read
them like any photograph.

**The same rules as every other read of an untrusted file.** Nothing is run
or fetched, the page count is already bounded by the caller, the work happens
off the event loop with a time budget, and the pictures exist in memory only:
they are never stored and never logged.

**Packages are imported on use.** A missing renderer must not stop the app
booting; it makes scanned PDFs unreadable, with an honest message, and nothing
else.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import Sequence
from typing import Any, Final

from app.documents.contracts import DEFAULT_LIMITS, DocumentLimits
from app.documents.errors import DocumentError, DocumentErrorReason

#: Resolution a page is drawn at. Enough for small print to stay legible to the
#: reader, little enough that a page stays far below the picture size limit.
RENDER_DPI: Final = 150

#: PDF user space is 72 units to an inch.
_POINTS_PER_INCH: Final = 72

#: Longest side of the picture, in pixels. A page that is huge on paper (a plan,
#: a poster) is drawn smaller than ``RENDER_DPI`` instead of becoming enormous.
MAX_SIDE_PIXELS: Final = 2_000

#: JPEG qualities tried in turn until the picture fits ``max_image_bytes``.
_QUALITIES: Final = (85, 75, 65)

#: How much smaller the picture is drawn each time no quality was small enough.
_SHRINK: Final = 0.75
_MAX_SHRINKS: Final = 3


async def render_pages(
    data: bytes, indices: Sequence[int], limits: DocumentLimits = DEFAULT_LIMITS
) -> list[bytes]:
    """JPEG pictures of the pages at ``indices`` (zero-based), in that order."""
    return await asyncio.to_thread(render_pages_sync, data, tuple(indices), limits)


def render_pages_sync(
    data: bytes, indices: Sequence[int], limits: DocumentLimits = DEFAULT_LIMITS
) -> list[bytes]:
    try:
        import pypdfium2 as pdfium
        from PIL import Image  # noqa: F401  (rendering needs it; fail here, not midway)
    except ImportError:
        raise DocumentError(
            DocumentErrorReason.READER_UNAVAILABLE, "page renderer is not installed"
        ) from None

    try:
        document = pdfium.PdfDocument(data)
    except Exception as exc:
        raise DocumentError(DocumentErrorReason.CORRUPT, type(exc).__name__) from exc

    pictures: list[bytes] = []
    try:
        for index in indices:
            try:
                page = document[index]
                try:
                    pictures.append(_picture(page, limits))
                finally:
                    page.close()
            except DocumentError:
                raise
            except Exception as exc:
                raise DocumentError(DocumentErrorReason.CORRUPT, type(exc).__name__) from exc
    finally:
        document.close()
    return pictures


def _picture(page: Any, limits: DocumentLimits) -> bytes:
    width, height = page.get_size()
    longest = max(width, height, 1.0)
    scale = min(RENDER_DPI / _POINTS_PER_INCH, MAX_SIDE_PIXELS / longest)

    for _ in range(_MAX_SHRINKS + 1):
        image = page.render(scale=scale).to_pil().convert("RGB")
        try:
            for quality in _QUALITIES:
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=quality, optimize=True)
                if buffer.tell() <= limits.max_image_bytes:
                    return buffer.getvalue()
        finally:
            image.close()
        scale *= _SHRINK
    raise DocumentError(DocumentErrorReason.IMAGE_TOO_LARGE, "rendered page too large")


__all__ = ["MAX_SIDE_PIXELS", "RENDER_DPI", "render_pages", "render_pages_sync"]
