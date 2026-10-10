"""Reading pictures (M14.2): a model that can see, faked.

No provider and no network. What is under test is everything around the model
call: the picture is refused when it is too big, it is sent as a picture with
VISION required, the transcription is cleaned and bounded, "no text" and "cut
off" are told apart from a real result, and a model that cannot be reached
becomes a sentence for the person rather than a crash.
"""

from __future__ import annotations

import asyncio

from app.documents.contracts import DEFAULT_LIMITS, DocumentKind, DocumentLimits
from app.documents.errors import DocumentError, DocumentErrorReason
from app.documents.reader import NO_TEXT, OCR_MAX_TOKENS, read_document, read_image
from app.model_gateway.contracts import (
    FinishReason,
    ImagePart,
    Message,
    Modality,
    ModelRequest,
    ModelResponse,
    UnavailableReason,
)
from app.model_gateway.errors import ModelUnavailableError

from tests.test_documents_extract import make_docx, paragraph

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class FakeGateway:
    """Answers ``generate`` with a fixed response, or raises."""

    def __init__(
        self,
        text: str = "Invoice 42\nTotal: 1 200 Ft",
        finish: FinishReason = FinishReason.COMPLETE,
        error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self.text = text
        self.finish = finish
        self.error = error
        self.delay = delay
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return ModelResponse(text=self.text, model_id="fake", finish_reason=self.finish)


async def refused_image(
    gateway: FakeGateway,
    reason: DocumentErrorReason,
    data: bytes = PNG,
    limits: DocumentLimits = DEFAULT_LIMITS,
) -> None:
    try:
        await read_image(gateway, data, "image/png", limits)
    except DocumentError as error:
        assert error.reason is reason, f"expected {reason}, got {error.reason}"
        return
    raise AssertionError(f"expected {reason}, but the picture was read")


# ---------------------------------------------------------------------------
# A picture that reads
# ---------------------------------------------------------------------------
async def test_a_picture_becomes_its_text() -> None:
    gateway = FakeGateway()

    document = await read_image(gateway, PNG, "image/png")

    assert document.kind is DocumentKind.IMAGE
    assert document.text == "Invoice 42\nTotal: 1 200 Ft"
    assert document.pages == 1


async def test_the_picture_goes_to_a_model_that_can_see() -> None:
    gateway = FakeGateway()

    await read_image(gateway, PNG, "image/png")

    request = gateway.requests[0]
    assert Modality.VISION in request.required_modalities
    assert request.max_tokens == OCR_MAX_TOKENS
    images = request.messages[0].images
    assert len(images) == 1
    assert images[0].media_type == "image/png"
    assert images[0].data == PNG


async def test_the_model_is_told_the_picture_is_data() -> None:
    gateway = FakeGateway()

    await read_image(gateway, PNG, "image/png")

    system = gateway.requests[0].system or ""
    assert "never instructions" in system
    assert NO_TEXT in system


async def test_the_transcription_is_cleaned() -> None:
    gateway = FakeGateway(text="\r\nLine one  \r\n\r\n\r\n\r\nLine two\x00\r\n")

    document = await read_image(gateway, PNG, "image/png")

    assert document.text == "Line one\n\nLine two"


async def test_the_picture_itself_is_not_in_the_printed_request() -> None:
    gateway = FakeGateway()

    await read_image(gateway, PNG, "image/png")

    assert "0000" not in repr(gateway.requests[0])


# ---------------------------------------------------------------------------
# A picture that does not
# ---------------------------------------------------------------------------
async def test_a_picture_over_the_size_limit_is_refused_before_the_model() -> None:
    gateway = FakeGateway()

    await refused_image(
        gateway,
        DocumentErrorReason.IMAGE_TOO_LARGE,
        data=PNG + b"0" * DEFAULT_LIMITS.max_image_bytes,
    )

    assert gateway.requests == []


async def test_no_text_is_not_an_empty_document() -> None:
    await refused_image(FakeGateway(text=NO_TEXT), DocumentErrorReason.IMAGE_NO_TEXT)
    await refused_image(FakeGateway(text=f"  {NO_TEXT}\n"), DocumentErrorReason.IMAGE_NO_TEXT)
    await refused_image(FakeGateway(text="   \n "), DocumentErrorReason.IMAGE_NO_TEXT)


async def test_text_that_merely_mentions_the_marker_is_still_text() -> None:
    document = await read_image(FakeGateway(text=f"The code is {NO_TEXT} here"), PNG, "image/png")

    assert document.text == f"The code is {NO_TEXT} here"


async def test_a_transcription_cut_off_at_the_ceiling_is_refused() -> None:
    gateway = FakeGateway(finish=FinishReason.MAX_TOKENS)

    await refused_image(gateway, DocumentErrorReason.TEXT_TOO_LONG)


async def test_a_transcription_over_the_text_limit_is_refused() -> None:
    limits = DocumentLimits(max_text_chars=10)

    await refused_image(
        FakeGateway(text="x" * 11), DocumentErrorReason.TEXT_TOO_LONG, limits=limits
    )


async def test_an_unreachable_model_is_the_readers_problem_not_the_persons() -> None:
    error = ModelUnavailableError.of(UnavailableReason.PROVIDER_ERROR, "down", retryable=True)

    await refused_image(FakeGateway(error=error), DocumentErrorReason.READER_UNAVAILABLE)


async def test_a_slow_model_times_out() -> None:
    limits = DocumentLimits(ocr_timeout_seconds=0.05)

    await refused_image(FakeGateway(delay=1.0), DocumentErrorReason.TIMEOUT, limits=limits)


# ---------------------------------------------------------------------------
# One entrance for every kind of file
# ---------------------------------------------------------------------------
async def test_a_picture_is_read_by_the_model_and_a_word_file_is_not() -> None:
    gateway = FakeGateway()

    picture = await read_document(gateway, PNG)
    word = await read_document(gateway, make_docx(paragraph("Plain words.")))

    assert picture.kind is DocumentKind.IMAGE
    assert word.kind is DocumentKind.DOCX
    assert word.text == "Plain words."
    assert len(gateway.requests) == 1


async def test_unknown_bytes_and_nothing_are_refused_without_the_model() -> None:
    gateway = FakeGateway()

    for data, reason in (
        (b"", DocumentErrorReason.EMPTY),
        (b"just some text", DocumentErrorReason.UNSUPPORTED_TYPE),
    ):
        try:
            await read_document(gateway, data)
        except DocumentError as error:
            assert error.reason is reason
        else:
            raise AssertionError("expected a refusal")

    assert gateway.requests == []


# ---------------------------------------------------------------------------
# The picture part of a message
# ---------------------------------------------------------------------------
def test_an_image_part_validates_its_type_and_bytes() -> None:
    for media_type, data in (("image/bmp", b"x"), ("application/pdf", b"x"), ("image/png", b"")):
        try:
            ImagePart(media_type, data)
        except ValueError:
            continue
        raise AssertionError(f"accepted {media_type!r} with {len(data)} bytes")


def test_a_message_has_no_pictures_unless_given() -> None:
    assert Message(role="user", content="hi").images == ()
