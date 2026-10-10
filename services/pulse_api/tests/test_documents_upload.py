"""Reading an upload (M14.1c): size enforced as bytes arrive, headers decoded strictly."""

from __future__ import annotations

from collections.abc import AsyncIterator
from urllib.parse import quote

from app.documents.errors import DocumentError, DocumentErrorReason
from app.documents.store import order_pieces
from app.documents.upload import (
    decode_header_text,
    http_status,
    read_limited_body,
    request_language,
)
from app.security.rate_limit import categorise


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def refused_body(
    stream: AsyncIterator[bytes], declared: str | None, limit: int
) -> DocumentErrorReason:
    try:
        await read_limited_body(stream, declared_length=declared, limit=limit)
    except DocumentError as error:
        return error.reason
    raise AssertionError("the body was accepted")


# ---------------------------------------------------------------------------
# The body
# ---------------------------------------------------------------------------
async def test_a_body_within_the_limit_is_returned_whole() -> None:
    body = await read_limited_body(chunks(b"ab", b"cd", b"e"), declared_length="5", limit=10)

    assert body == b"abcde"


async def test_a_body_exactly_at_the_limit_is_accepted() -> None:
    body = await read_limited_body(chunks(b"12345"), declared_length="5", limit=5)

    assert body == b"12345"


async def test_a_declared_length_over_the_limit_is_refused_before_reading() -> None:
    consumed: list[bytes] = []

    async def spy() -> AsyncIterator[bytes]:
        consumed.append(b"read")
        yield b"x"

    reason = await refused_body(spy(), "11", 10)

    assert reason is DocumentErrorReason.TOO_LARGE
    assert consumed == []


async def test_a_lying_length_is_caught_as_the_bytes_arrive() -> None:
    reason = await refused_body(chunks(b"123456", b"789012"), "3", 10)

    assert reason is DocumentErrorReason.TOO_LARGE


async def test_a_body_with_no_declared_length_is_still_capped() -> None:
    reason = await refused_body(chunks(b"x" * 6, b"x" * 6), None, 10)

    assert reason is DocumentErrorReason.TOO_LARGE


async def test_a_malformed_declared_length_is_ignored_not_trusted() -> None:
    body = await read_limited_body(chunks(b"ok"), declared_length="lots", limit=10)

    assert body == b"ok"


async def test_an_empty_body_is_returned_empty() -> None:
    assert await read_limited_body(chunks(), declared_length="0", limit=10) == b""


# ---------------------------------------------------------------------------
# Headers
# ---------------------------------------------------------------------------
def invalid_header(value: str, max_chars: int) -> bool:
    try:
        decode_header_text(value, max_chars=max_chars)
    except ValueError:
        return True
    return False


def test_a_percent_encoded_name_is_decoded() -> None:
    encoded = quote("Szerződés 2026.pdf")

    assert decode_header_text(encoded, max_chars=100) == "Szerződés 2026.pdf"


def test_an_absent_or_blank_header_is_nothing() -> None:
    assert decode_header_text(None, max_chars=100) is None
    assert decode_header_text("   ", max_chars=100) is None
    assert decode_header_text("%20%20", max_chars=100) is None


def test_invalid_utf8_is_refused_not_repaired() -> None:
    assert invalid_header("%ff%fe", 100)


def test_an_overlong_header_is_refused() -> None:
    assert invalid_header("a" * 101, 100)
    assert invalid_header(quote("é" * 101), 100)
    assert not invalid_header(quote("é" * 100), 100)


def test_the_app_header_wins_over_accept_language() -> None:
    assert request_language("hu", "en-US,en;q=0.9") == "hu"
    assert request_language("HU-hu", None) == "hu"


def test_accept_language_is_the_fallback_and_english_the_last() -> None:
    assert request_language(None, "de-DE,de;q=0.9") == "de"
    assert request_language(None, None) == "en"
    assert request_language("", "") == "en"


def test_each_refusal_has_a_sensible_status() -> None:
    assert http_status(DocumentErrorReason.TOO_LARGE) == 413
    assert http_status(DocumentErrorReason.IMAGE_TOO_LARGE) == 413
    assert http_status(DocumentErrorReason.UNSUPPORTED_TYPE) == 415
    assert http_status(DocumentErrorReason.READER_UNAVAILABLE) == 503
    for reason in (
        DocumentErrorReason.EMPTY,
        DocumentErrorReason.TOO_MANY_PAGES,
        DocumentErrorReason.TEXT_TOO_LONG,
        DocumentErrorReason.ENCRYPTED,
        DocumentErrorReason.CORRUPT,
        DocumentErrorReason.NO_TEXT_LAYER,
        DocumentErrorReason.TIMEOUT,
        DocumentErrorReason.IMAGE_NO_TEXT,
    ):
        assert http_status(reason) == 422


# ---------------------------------------------------------------------------
# Rate limiting and piece order
# ---------------------------------------------------------------------------
def test_the_costly_document_routes_are_rate_limited_as_expensive() -> None:
    assert categorise("/v1/documents") == "expensive"
    assert categorise("/v1/documents/ask") == "expensive"
    assert categorise("/v1/documents/{document_id}/ask") == "expensive"
    assert categorise("/v1/documents/{document_id}") == "default"


def test_pieces_come_back_in_document_order() -> None:
    rows = [("Doc (3/3)", "c"), ("Doc (1/3)", "a"), ("Doc (2/3)", "b")]

    assert order_pieces(rows) == ["a", "b", "c"]


def test_a_piece_without_a_part_number_goes_last() -> None:
    rows = [("Renamed", "x"), ("Doc (1/2)", "a"), ("Doc (2/2)", "b")]

    assert order_pieces(rows) == ["a", "b", "x"]
