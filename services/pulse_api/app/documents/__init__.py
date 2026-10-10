"""Document import (M14): turn an uploaded file into plain text.

The upload is **untrusted input** from the first byte. Everything here treats
it that way: the type is decided from the content, never the file name; size,
page and expansion limits are enforced before the expensive work; nothing is
executed, rendered or fetched; and a file that cannot be read produces a named
:class:`DocumentError`, never an empty string that would look like "the
document says nothing".

This package only extracts and chunks text. What happens to the text -- being
read by the model for one question, or kept as memories -- belongs to the API
layer (M14.1).
"""

from app.documents.chunking import CHUNK_CHARS, chunk_text
from app.documents.contracts import (
    DEFAULT_LIMITS,
    DetectedType,
    DocumentKind,
    DocumentLimits,
    ExtractedDocument,
)
from app.documents.errors import DocumentError, DocumentErrorReason
from app.documents.extract import detect, extract_document, extract_document_sync

__all__ = [
    "CHUNK_CHARS",
    "DEFAULT_LIMITS",
    "DetectedType",
    "DocumentError",
    "DocumentErrorReason",
    "DocumentKind",
    "DocumentLimits",
    "ExtractedDocument",
    "chunk_text",
    "detect",
    "extract_document",
    "extract_document_sync",
]
