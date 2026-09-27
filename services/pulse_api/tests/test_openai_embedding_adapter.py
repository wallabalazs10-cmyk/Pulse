"""The OpenAI embedding adapter against a fake HTTP transport.

No network. ``httpx.MockTransport`` plays the provider, so every status the
adapter maps can be produced on demand -- including the two meanings of 429,
which the provider distinguishes only in the body.

The rules under test:

* a quota or billing 429 is ``QUOTA_EXHAUSTED`` and not retryable, because no
  pause fixes an account with no credit;
* any other 429 stays ``RATE_LIMITED`` and retryable;
* the only fragment of an error body that ever reaches a detail is a short
  snake_case code -- never the message, never anything key-shaped;
* the credential goes out as a bearer header and nowhere else.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
from pydantic import SecretStr

from app.common.config import Settings
from app.embedding_gateway.contracts import EmbeddingUnavailableReason
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.providers.openai_embeddings import OpenAIEmbeddingAdapter

DIMS = 1536
KEY = "unit-test-credential"  # any non-empty string configures the adapter


def settings() -> Settings:
    return Settings(
        _env_file=None,
        openai_api_key=SecretStr(KEY),
        embedding_model="text-embedding-3-small",
        embedding_dimensions=DIMS,
    )


def adapter(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[OpenAIEmbeddingAdapter, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(recording))
    return OpenAIEmbeddingAdapter(settings(), client=client), seen


def ok(request: httpx.Request) -> httpx.Response:
    texts = json.loads(request.content)["input"]
    return httpx.Response(
        200,
        json={
            "model": "text-embedding-3-small",
            "data": [{"index": i, "embedding": [0.5] * DIMS} for i in range(len(texts))],
            "usage": {"prompt_tokens": 7},
        },
    )


def error_body(status: int, *, code: object, type_: object = None, message: str) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status, json={"error": {"message": message, "type": type_, "param": None, "code": code}}
        )

    return handler


async def refusal(handler: Callable[[httpx.Request], httpx.Response]) -> EmbeddingUnavailableError:
    embeddings, _ = adapter(handler)
    try:
        await embeddings.embed(["Ez egy teszt."])
    except EmbeddingUnavailableError as error:
        return error
    raise AssertionError("expected a refusal")


# ---------------------------------------------------------------------------
# Success
# ---------------------------------------------------------------------------
async def test_a_successful_call_returns_vectors_of_the_configured_width() -> None:
    embeddings, seen = adapter(ok)

    batch = await embeddings.embed(["egy", "kettő"])

    assert len(batch) == 2
    assert all(e.dimensions == DIMS for e in batch.embeddings)
    assert batch.model_id == "text-embedding-3-small"
    assert batch.input_tokens == 7
    [request] = seen
    assert request.url == "https://api.openai.com/v1/embeddings"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {
        "model": "text-embedding-3-small",
        "input": ["egy", "kettő"],
        "dimensions": DIMS,
    }


# ---------------------------------------------------------------------------
# 429: two meanings
# ---------------------------------------------------------------------------
async def test_a_quota_429_is_not_retryable() -> None:
    error = await refusal(
        error_body(
            429,
            code="insufficient_quota",
            type_="insufficient_quota",
            message="You exceeded your current quota, please check your plan and billing.",
        )
    )

    assert error.unavailability.reason is EmbeddingUnavailableReason.QUOTA_EXHAUSTED
    assert error.unavailability.retryable is False
    assert error.unavailability.detail == "Provider returned HTTP 429 (insufficient_quota)."


async def test_a_rate_limit_429_is_retryable() -> None:
    error = await refusal(
        error_body(
            429,
            code="rate_limit_exceeded",
            type_="requests",
            message="Rate limit reached for text-embedding-3-small: Limit 3 RPM.",
        )
    )

    assert error.unavailability.reason is EmbeddingUnavailableReason.RATE_LIMITED
    assert error.unavailability.retryable is True
    assert error.unavailability.detail == "Provider returned HTTP 429 (rate_limit_exceeded)."


async def test_a_429_without_a_readable_body_is_treated_as_a_rate_limit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, content=b"<html>Too Many Requests</html>")

    error = await refusal(handler)

    assert error.unavailability.reason is EmbeddingUnavailableReason.RATE_LIMITED
    assert error.unavailability.retryable is True
    assert error.unavailability.detail == "Provider returned HTTP 429."


async def test_the_quota_code_is_recognised_in_the_type_field_too() -> None:
    error = await refusal(error_body(429, code=None, type_="insufficient_quota", message="x"))

    assert error.unavailability.reason is EmbeddingUnavailableReason.QUOTA_EXHAUSTED
    assert error.unavailability.retryable is False


# ---------------------------------------------------------------------------
# Other statuses keep their mapping, with the code attached when it is safe
# ---------------------------------------------------------------------------
async def test_401_and_403_are_not_configured() -> None:
    for status in (401, 403):
        error = await refusal(error_body(status, code="invalid_api_key", message="Incorrect key"))
        assert error.unavailability.reason is EmbeddingUnavailableReason.NOT_CONFIGURED
        assert error.unavailability.retryable is False
        assert error.unavailability.detail == f"Provider returned HTTP {status} (invalid_api_key)."


async def test_a_500_is_a_retryable_provider_error() -> None:
    error = await refusal(error_body(500, code="server_error", message="boom"))

    assert error.unavailability.reason is EmbeddingUnavailableReason.PROVIDER_ERROR
    assert error.unavailability.retryable is True


# ---------------------------------------------------------------------------
# Nothing but a code ever leaves the body
# ---------------------------------------------------------------------------
async def test_the_message_never_reaches_the_detail() -> None:
    sentinel = "SENTINEL-MESSAGE-TEXT"
    error = await refusal(error_body(429, code="insufficient_quota", message=sentinel))

    assert sentinel not in error.unavailability.detail
    assert sentinel not in str(error)


async def test_a_code_that_is_not_a_short_token_is_dropped() -> None:
    for bad in ("has spaces here", "Sk-LOOKS-LIKE-A-KEY", "a" * 65, 42, {"nested": 1}):
        error = await refusal(error_body(429, code=bad, message="x"))
        assert error.unavailability.detail == "Provider returned HTTP 429."
        assert error.unavailability.reason is EmbeddingUnavailableReason.RATE_LIMITED


async def test_the_key_appears_only_in_the_authorization_header() -> None:
    embeddings, seen = adapter(ok)

    await embeddings.embed(["x"])

    [request] = seen
    assert KEY not in request.content.decode()
    assert KEY not in str(request.url)
    assert [h for h, v in request.headers.items() if KEY in v] == ["authorization"]
