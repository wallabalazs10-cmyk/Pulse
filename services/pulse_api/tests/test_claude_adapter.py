"""Claude adapter tests (TASK 07).

No network: an ``httpx.MockTransport`` supplies provider-shaped responses, so
the translation in both directions is exercised against realistic payloads.

What matters here is the boundary. Above the adapter nothing may see a provider
shape, and the adapter must never leak a credential into an error or a log.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest
from app.common.config import Settings
from app.model_gateway.contracts import (
    ChunkType,
    FinishReason,
    ImagePart,
    Message,
    ModelRequest,
    UnavailableReason,
)
from app.model_gateway.errors import ModelUnavailableError
from app.model_gateway.providers.claude import API_VERSION, ClaudeAdapter
from pydantic import SecretStr

API_KEY = "sk-ant-test-key-must-never-appear-in-output"


def settings_for(
    *, key: str = API_KEY, model: str = "claude-test", workspace_id: str = ""
) -> Settings:
    return Settings(
        _env_file=None,
        anthropic_api_key=SecretStr(key) if key else None,
        anthropic_model=model,
        anthropic_workspace_id=workspace_id,
    )


def adapter_with(handler: Any, **kwargs: Any) -> ClaudeAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ClaudeAdapter(settings_for(**kwargs), client=client)


def request() -> ModelRequest:
    return ModelRequest(
        messages=(Message(role="user", content="hello"),),
        system="be brief",
        max_tokens=64,
    )


COMPLETION = {
    "id": "msg_1",
    "model": "claude-test",
    "stop_reason": "end_turn",
    "content": [{"type": "text", "text": "hello there"}],
    "usage": {"input_tokens": 10, "output_tokens": 3},
}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
async def test_missing_api_key_reports_not_configured() -> None:
    adapter = ClaudeAdapter(settings_for(key=""))

    with pytest.raises(ModelUnavailableError) as excinfo:
        await adapter.generate(request())

    assert excinfo.value.unavailability.reason is UnavailableReason.NOT_CONFIGURED
    assert excinfo.value.retryable is False


async def test_missing_model_id_reports_not_configured() -> None:
    """No invented default: an unset model must fail here, not at the provider."""
    adapter = ClaudeAdapter(settings_for(model=""))

    with pytest.raises(ModelUnavailableError) as excinfo:
        await adapter.generate(request())

    assert excinfo.value.unavailability.reason is UnavailableReason.NOT_CONFIGURED


def test_is_configured_requires_both_key_and_model() -> None:
    assert ClaudeAdapter(settings_for()).is_configured is True
    assert ClaudeAdapter(settings_for(key="")).is_configured is False
    assert ClaudeAdapter(settings_for(model="")).is_configured is False


# ---------------------------------------------------------------------------
# Request translation
# ---------------------------------------------------------------------------
async def test_the_request_is_translated_into_the_provider_format() -> None:
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        captured["headers"] = dict(req.headers)
        captured["url"] = str(req.url)
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler).generate(request())

    assert captured["url"].endswith("/v1/messages")
    assert captured["body"]["model"] == "claude-test"
    assert captured["body"]["system"] == "be brief"
    assert captured["body"]["max_tokens"] == 64
    assert captured["body"]["messages"] == [{"role": "user", "content": "hello"}]
    assert captured["headers"]["anthropic-version"] == API_VERSION


async def test_temperature_is_never_sent_to_the_provider() -> None:
    # The Messages API rejects `temperature` for current models (400), so a
    # request that asks for one must still go out without it.
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json=COMPLETION)

    warm = ModelRequest(
        messages=(Message(role="user", content="hello"),),
        system="be brief",
        max_tokens=64,
        temperature=0.2,
    )
    await adapter_with(handler).generate(warm)

    assert "temperature" not in captured["body"]


async def test_a_message_with_a_picture_is_sent_as_blocks_picture_first() -> None:
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json=COMPLETION)

    picture = b"\x89PNG\r\n\x1a\nbytes"
    with_picture = ModelRequest(
        messages=(
            Message(
                role="user", content="what is written?", images=(ImagePart("image/png", picture),)
            ),
        ),
        max_tokens=64,
    )
    await adapter_with(handler).generate(with_picture)

    content = captured["body"]["messages"][0]["content"]
    assert content[0] == {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.b64encode(picture).decode("ascii"),
        },
    }
    assert content[1] == {"type": "text", "text": "what is written?"}
    assert len(content) == 2


async def test_a_message_without_a_picture_stays_a_plain_string() -> None:
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler).generate(request())

    assert captured["body"]["messages"][0]["content"] == "hello"


async def test_the_credential_travels_in_the_header_only() -> None:
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = req.content.decode()
        captured["auth"] = req.headers.get("x-api-key")
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler).generate(request())

    assert captured["auth"] == API_KEY
    assert API_KEY not in captured["body"]


async def test_workspace_id_is_sent_as_a_header_when_configured() -> None:
    """A key that is not workspace-scoped needs anthropic-workspace-id."""
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["workspace"] = req.headers.get("anthropic-workspace-id")
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler, workspace_id="wrkspc_test_123").generate(request())

    assert captured["workspace"] == "wrkspc_test_123"


async def test_workspace_id_header_is_absent_when_not_configured() -> None:
    """A workspace-scoped key must not be handed an empty header."""
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["has_header"] = "anthropic-workspace-id" in req.headers
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler).generate(request())

    assert captured["has_header"] is False


async def test_streaming_is_only_requested_when_streaming() -> None:
    captured: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content))
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler).generate(request())

    assert "stream" not in captured[0]


# ---------------------------------------------------------------------------
# Response translation
# ---------------------------------------------------------------------------
async def test_a_completion_becomes_a_model_response() -> None:
    response = await adapter_with(lambda req: httpx.Response(200, json=COMPLETION)).generate(
        request()
    )

    assert response.text == "hello there"
    assert response.finish_reason is FinishReason.COMPLETE
    assert response.usage.input_tokens == 10
    assert response.usage.total_tokens == 13


async def test_multiple_text_blocks_are_joined() -> None:
    document = {
        **COMPLETION,
        "content": [
            {"type": "text", "text": "one "},
            {"type": "text", "text": "two"},
        ],
    }

    response = await adapter_with(lambda req: httpx.Response(200, json=document)).generate(
        request()
    )

    assert response.text == "one two"


async def test_tool_use_blocks_become_tool_call_proposals() -> None:
    """Proposals only. Nothing in TASK 07 executes one."""
    document = {
        **COMPLETION,
        "stop_reason": "tool_use",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "search",
                "input": {"query": "weather"},
            }
        ],
    }

    response = await adapter_with(lambda req: httpx.Response(200, json=document)).tool_call(
        request(), tools=[{"name": "search"}]
    )

    assert response.finish_reason is FinishReason.TOOL_USE
    assert response.tool_calls[0].tool_id == "search"
    assert response.tool_calls[0].arguments == {"query": "weather"}


@pytest.mark.parametrize(
    ("stop_reason", "expected"),
    [
        ("end_turn", FinishReason.COMPLETE),
        ("max_tokens", FinishReason.MAX_TOKENS),
        ("stop_sequence", FinishReason.STOP_SEQUENCE),
        ("tool_use", FinishReason.TOOL_USE),
        ("something_new", FinishReason.COMPLETE),
    ],
)
async def test_stop_reasons_are_normalized(stop_reason: str, expected: FinishReason) -> None:
    """An unknown stop reason must not break a running deployment."""
    document = {**COMPLETION, "stop_reason": stop_reason}

    response = await adapter_with(lambda req: httpx.Response(200, json=document)).generate(
        request()
    )

    assert response.finish_reason is expected


async def test_an_empty_content_list_yields_an_empty_but_valid_response() -> None:
    """Empty is an answer, not an outage."""
    document = {**COMPLETION, "content": []}

    response = await adapter_with(lambda req: httpx.Response(200, json=document)).generate(
        request()
    )

    assert response.is_empty is True
    assert response.finish_reason is FinishReason.COMPLETE


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("status", "reason", "retryable"),
    [
        (401, UnavailableReason.NOT_CONFIGURED, False),
        (429, UnavailableReason.RATE_LIMITED, True),
        (500, UnavailableReason.PROVIDER_ERROR, True),
        (529, UnavailableReason.PROVIDER_ERROR, True),
        (400, UnavailableReason.PROVIDER_ERROR, False),
    ],
)
async def test_status_codes_map_to_reasons(
    status: int, reason: UnavailableReason, retryable: bool
) -> None:
    adapter = adapter_with(lambda req: httpx.Response(status, json={"error": "x"}))

    with pytest.raises(ModelUnavailableError) as excinfo:
        await adapter.generate(request())

    assert excinfo.value.unavailability.reason is reason
    assert excinfo.value.retryable is retryable


async def test_a_provider_error_body_is_not_echoed() -> None:
    """Bodies carry request ids and echoed input; they must not surface."""
    body = {"error": {"message": "your key sk-ant-leaked is invalid"}}
    adapter = adapter_with(lambda req: httpx.Response(401, json=body))

    with pytest.raises(ModelUnavailableError) as excinfo:
        await adapter.generate(request())

    assert "sk-ant-leaked" not in str(excinfo.value)


async def test_a_non_json_body_reports_invalid_response() -> None:
    adapter = adapter_with(lambda req: httpx.Response(200, content=b"not json"))

    with pytest.raises(ModelUnavailableError) as excinfo:
        await adapter.generate(request())

    assert excinfo.value.unavailability.reason is UnavailableReason.INVALID_RESPONSE


async def test_a_timeout_is_retryable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("slow")

    with pytest.raises(ModelUnavailableError) as excinfo:
        await adapter_with(handler).generate(request())

    assert excinfo.value.unavailability.reason is UnavailableReason.TIMEOUT
    assert excinfo.value.retryable is True


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------
def sse(*events: dict[str, Any]) -> bytes:
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()


async def test_a_provider_stream_becomes_neutral_chunks() -> None:
    body = sse(
        {"type": "message_start"},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "he"}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "llo"}},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 2},
        },
        {"type": "message_stop"},
    )
    adapter = adapter_with(lambda req: httpx.Response(200, content=body))

    chunks = [chunk async for chunk in adapter.stream(request())]

    assert [c.type for c in chunks] == [
        ChunkType.TEXT_DELTA,
        ChunkType.TEXT_DELTA,
        ChunkType.FINISH,
    ]
    assert "".join(c.text for c in chunks) == "hello"
    assert chunks[-1].finish_reason is FinishReason.COMPLETE


async def test_unknown_stream_events_are_ignored() -> None:
    """A provider adding an event must not break a running deployment."""
    body = sse(
        {"type": "something_brand_new", "payload": 1},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"}},
        {"type": "message_stop"},
    )
    adapter = adapter_with(lambda req: httpx.Response(200, content=body))

    chunks = [chunk async for chunk in adapter.stream(request())]

    assert "".join(c.text for c in chunks) == "ok"


async def test_malformed_stream_lines_are_skipped() -> None:
    body = (
        b"data: {not json}\n\n"
        b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"x"}}\n\n'
        b'data: {"type":"message_stop"}\n\n'
    )
    adapter = adapter_with(lambda req: httpx.Response(200, content=body))

    chunks = [chunk async for chunk in adapter.stream(request())]

    assert "".join(c.text for c in chunks) == "x"


async def test_a_mid_stream_error_event_raises() -> None:
    body = sse(
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "a"}},
        {"type": "error", "error": {"type": "overloaded_error"}},
    )
    adapter = adapter_with(lambda req: httpx.Response(200, content=body))

    with pytest.raises(ModelUnavailableError):
        async for _ in adapter.stream(request()):
            pass


async def test_a_streaming_http_error_reports_unavailable() -> None:
    adapter = adapter_with(lambda req: httpx.Response(429, json={"error": "x"}))

    with pytest.raises(ModelUnavailableError) as excinfo:
        async for _ in adapter.stream(request()):
            pass

    assert excinfo.value.unavailability.reason is UnavailableReason.RATE_LIMITED


async def test_stream_requests_streaming_from_the_provider() -> None:
    captured: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content))
        return httpx.Response(200, content=sse({"type": "message_stop"}))

    adapter = adapter_with(handler)
    [chunk async for chunk in adapter.stream(request())]

    assert captured[0]["stream"] is True


# ---------------------------------------------------------------------------
# Structured output
# ---------------------------------------------------------------------------
async def test_structured_output_returns_the_parsed_object() -> None:
    document = {
        **COMPLETION,
        "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "t1", "name": "respond", "input": {"answer": 42}}],
    }
    adapter = adapter_with(lambda req: httpx.Response(200, json=document))

    result = await adapter.structured_output(request(), {"type": "object"})

    assert result == {"answer": 42}


async def test_structured_output_without_a_tool_block_reports_invalid() -> None:
    """Never fall back to free text: that is silent degradation."""
    adapter = adapter_with(lambda req: httpx.Response(200, json=COMPLETION))

    with pytest.raises(ModelUnavailableError) as excinfo:
        await adapter.structured_output(request(), {"type": "object"})

    assert excinfo.value.unavailability.reason is UnavailableReason.INVALID_RESPONSE


# ---------------------------------------------------------------------------
# Capabilities and isolation
# ---------------------------------------------------------------------------
def test_capabilities_are_reported() -> None:
    capabilities = ClaudeAdapter(settings_for()).capabilities()

    assert capabilities.supports_streaming is True
    assert capabilities.supports_tool_calls is True
    assert capabilities.max_context_tokens > 0


async def test_health_is_false_when_unconfigured() -> None:
    assert await ClaudeAdapter(settings_for(key="")).health() is False
