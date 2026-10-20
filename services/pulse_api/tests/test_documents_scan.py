"""Reading scanned PDFs (M14.4): pages drawn as pictures, a model that can see, faked.

The PDFs are built here. A scanned PDF is made with Pillow from solid-colour
pictures, each a different grey; the fake model decodes the picture it is given
and answers with text chosen by that grey, so the tests prove that the right
page went to the model *and* that the answers came back in page order. A text
page comes from ``make_pdf``. Mixed files are those pieces merged.

No provider and no network. What is under test is everything around the model
calls: which pages are read as pictures, the page limit, the time limit, the
cap on pages read at once, and that a page that fails fails the whole file.
"""

from __future__ import annotations

import asyncio
import io
import logging
import sys

import pytest
from app.documents.contracts import DEFAULT_LIMITS, DocumentKind, DocumentLimits
from app.documents.errors import DocumentError, DocumentErrorReason
from app.documents.extract import extract_document_sync
from app.documents.messages import error_message
from app.documents.reader import NO_TEXT, read_document
from app.model_gateway.contracts import (
    FinishReason,
    Modality,
    ModelRequest,
    ModelResponse,
    UnavailableReason,
)
from app.model_gateway.errors import ModelUnavailableError
from PIL import Image
from pypdf import PdfReader, PdfWriter

from tests.test_documents_extract import make_pdf

_STEP = 40  # grey levels between pages: far more than JPEG noise


def scanned_pdf(pages: int) -> bytes:
    """A PDF whose pages are pictures only: page k (1-based) is grey ``k * 40``."""
    images = [Image.new("RGB", (400, 560), (_STEP * k,) * 3) for k in range(1, pages + 1)]
    buffer = io.BytesIO()
    images[0].save(buffer, format="PDF", save_all=True, append_images=images[1:])
    return buffer.getvalue()


def joined(*parts: bytes) -> bytes:
    """One PDF made of several, in order."""
    writer = PdfWriter()
    for part in parts:
        writer.append(PdfReader(io.BytesIO(part)))
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def page_number(request: ModelRequest) -> int:
    """Which scanned page this request carries, read back from the picture."""
    picture = request.messages[0].images[0]
    with Image.open(io.BytesIO(picture.data)) as image:
        grey = image.convert("RGB").getpixel((5, 5))[0]
    return round(grey / _STEP)


class PageGateway:
    """Answers each scanned page with ``Scanned page <k>``; can fail or stall."""

    def __init__(
        self,
        *,
        no_text_on: frozenset[int] = frozenset(),
        error_on: frozenset[int] = frozenset(),
        cut_off_on: frozenset[int] = frozenset(),
        delay: float = 0.0,
    ) -> None:
        self.no_text_on = no_text_on
        self.error_on = error_on
        self.cut_off_on = cut_off_on
        self.delay = delay
        self.requests: list[ModelRequest] = []
        self.in_flight = 0
        self.most_in_flight = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay or 0.01)
            page = page_number(request)
            if page in self.error_on:
                raise ModelUnavailableError.of(
                    UnavailableReason.PROVIDER_ERROR, "down", retryable=True
                )
            if page in self.cut_off_on:
                return ModelResponse(
                    text=f"Scanned page {page}",
                    model_id="fake",
                    finish_reason=FinishReason.MAX_TOKENS,
                )
            text = NO_TEXT if page in self.no_text_on else f"Scanned page {page}"
            return ModelResponse(text=text, model_id="fake", finish_reason=FinishReason.COMPLETE)
        finally:
            self.in_flight -= 1


async def refused(
    gateway: PageGateway,
    data: bytes,
    reason: DocumentErrorReason,
    limits: DocumentLimits = DEFAULT_LIMITS,
) -> None:
    try:
        await read_document(gateway, data, limits)
    except DocumentError as error:
        assert error.reason is reason, f"expected {reason}, got {error.reason}"
        return
    raise AssertionError(f"expected {reason}, but the file was read")


# ---------------------------------------------------------------------------
# A scan that reads
# ---------------------------------------------------------------------------
async def test_a_scanned_pdf_is_read_page_by_page_in_order() -> None:
    gateway = PageGateway()

    document = await read_document(gateway, scanned_pdf(3))

    assert document.kind is DocumentKind.PDF
    assert document.pages == 3
    assert document.text == "Scanned page 1\n\nScanned page 2\n\nScanned page 3"
    assert len(gateway.requests) == 3


async def test_each_page_goes_to_a_model_that_can_see_as_a_picture() -> None:
    gateway = PageGateway()

    await read_document(gateway, scanned_pdf(2))

    for request in gateway.requests:
        assert Modality.VISION in request.required_modalities
        image = request.messages[0].images[0]
        assert image.media_type == "image/jpeg"
        assert image.data[:3] == b"\xff\xd8\xff"
        assert len(image.data) <= DEFAULT_LIMITS.max_image_bytes


async def test_a_text_pdf_is_still_read_without_the_model() -> None:
    gateway = PageGateway()

    document = await read_document(gateway, make_pdf(["First page", "Second page"]))

    assert document.text == "First page\n\nSecond page"
    assert gateway.requests == []


# ---------------------------------------------------------------------------
# Mixed files
# ---------------------------------------------------------------------------
async def test_a_file_mixing_text_and_scanned_pages_keeps_the_page_order() -> None:
    gateway = PageGateway()
    data = joined(make_pdf(["Typed page A"]), scanned_pdf(1), make_pdf(["Typed page B"]))

    document = await read_document(gateway, data)

    assert document.text == "Typed page A\n\nScanned page 1\n\nTyped page B"
    assert document.pages == 3
    assert len(gateway.requests) == 1  # only the scanned page met the model


async def test_a_blank_page_without_a_picture_costs_no_model_call() -> None:
    gateway = PageGateway()
    data = joined(make_pdf(["Before"]), make_pdf([""]), make_pdf(["After"]))

    document = await read_document(gateway, data)

    assert document.text == "Before\n\nAfter"
    assert gateway.requests == []


async def test_a_pdf_with_no_text_and_no_pictures_is_still_refused() -> None:
    gateway = PageGateway()

    await refused(gateway, make_pdf([""]), DocumentErrorReason.NO_TEXT_LAYER)

    assert gateway.requests == []


async def test_the_text_only_extractor_still_refuses_a_scan() -> None:
    # extract_document_sync has no model; it must keep saying "no text layer".
    with pytest.raises(DocumentError) as raised:
        extract_document_sync(scanned_pdf(1))

    assert raised.value.reason is DocumentErrorReason.NO_TEXT_LAYER


# ---------------------------------------------------------------------------
# A scan that does not
# ---------------------------------------------------------------------------
async def test_too_many_scanned_pages_is_refused_before_any_picture_or_model() -> None:
    gateway = PageGateway()
    limits = DocumentLimits(max_ocr_pages=2)

    await refused(gateway, scanned_pdf(3), DocumentErrorReason.SCAN_TOO_LONG, limits)

    assert gateway.requests == []


async def test_only_scanned_pages_count_toward_the_scan_limit() -> None:
    gateway = PageGateway()
    limits = DocumentLimits(max_ocr_pages=1)
    data = joined(make_pdf(["a", "b", "c"]), scanned_pdf(1))

    document = await read_document(gateway, data, limits)

    assert document.text == "a\n\nb\n\nc\n\nScanned page 1"


async def test_one_page_that_cannot_be_read_refuses_the_whole_file() -> None:
    gateway = PageGateway(error_on=frozenset({2}))

    await refused(gateway, scanned_pdf(3), DocumentErrorReason.READER_UNAVAILABLE)


async def test_a_page_cut_off_at_the_ceiling_refuses_the_whole_file() -> None:
    gateway = PageGateway(cut_off_on=frozenset({1}))

    await refused(gateway, scanned_pdf(2), DocumentErrorReason.TEXT_TOO_LONG)


async def test_a_page_with_no_text_among_readable_ones_is_skipped() -> None:
    gateway = PageGateway(no_text_on=frozenset({2}))

    document = await read_document(gateway, scanned_pdf(3))

    assert document.text == "Scanned page 1\n\nScanned page 3"


async def test_a_scan_of_nothing_but_blank_pages_has_no_text() -> None:
    gateway = PageGateway(no_text_on=frozenset({1, 2}))

    await refused(gateway, scanned_pdf(2), DocumentErrorReason.NO_TEXT_LAYER)


async def test_the_whole_read_has_a_time_limit() -> None:
    gateway = PageGateway(delay=1.0)
    limits = DocumentLimits(ocr_total_timeout_seconds=0.05)

    await refused(gateway, scanned_pdf(2), DocumentErrorReason.TIMEOUT, limits)


async def test_only_a_few_pages_are_read_at_the_same_time() -> None:
    gateway = PageGateway()
    limits = DocumentLimits(ocr_concurrency=2)

    await read_document(gateway, scanned_pdf(6), limits)

    assert gateway.most_in_flight == 2


async def test_a_failed_page_stops_the_pages_still_waiting() -> None:
    gateway = PageGateway(error_on=frozenset({1}))
    limits = DocumentLimits(ocr_concurrency=1)

    await refused(gateway, scanned_pdf(5), DocumentErrorReason.READER_UNAVAILABLE, limits)

    # With one page at a time the first page fails and nothing after it is sent.
    assert len(gateway.requests) == 1


async def test_a_missing_page_renderer_is_the_readers_problem_not_the_persons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "pypdfium2", None)

    await refused(PageGateway(), scanned_pdf(1), DocumentErrorReason.READER_UNAVAILABLE)


# ---------------------------------------------------------------------------
# What is said and what is logged
# ---------------------------------------------------------------------------
class _Records(logging.Handler):
    """Collects records straight off the reader's logger.

    Attached to the logger itself rather than read through ``caplog``: another
    suite may have switched propagation off for the app's loggers, and this
    should pass whatever ran before it.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


async def test_the_scan_is_logged_by_page_count_and_never_by_content() -> None:
    logger = logging.getLogger("app.documents.reader")
    handler = _Records()
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        await read_document(PageGateway(), scanned_pdf(2))
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)

    scans = [r for r in handler.records if r.getMessage() == "document.scan_read"]
    assert len(scans) == 1
    assert scans[0].__dict__["count"] == 2
    assert all("Scanned page" not in str(r.__dict__) for r in handler.records)


def test_the_scan_limit_is_told_to_the_person_in_both_languages() -> None:
    limits = DocumentLimits(max_ocr_pages=7)

    english = error_message(DocumentErrorReason.SCAN_TOO_LONG, "en", limits)
    hungarian = error_message(DocumentErrorReason.SCAN_TOO_LONG, "hu", limits)

    assert "7" in english
    assert "7" in hungarian
    assert english != hungarian
