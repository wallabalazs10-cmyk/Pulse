"""Claude adapter tests (TASK 07).

No network: an ``httpx.MockTransport`` supplies provider-shaped responses, so
the translation in both directions is exercised against realistic payloads.

What matters here is the boundary. Above the adapter nothing may see a provider
shape, and the adapter must never leak a credential into an error or a log.
"""

from __future__ import annotations

import base64
import json
import logging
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
from app.model_gateway.providers import claude as claude_module
from app.model_gateway.providers.claude import API_VERSION, ClaudeAdapter
from app.telemetry.redaction import SAFE_FIELDS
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
# A key pasted with stray whitespace, and transport failures
# ---------------------------------------------------------------------------
async def test_a_key_with_surrounding_whitespace_is_sent_trimmed() -> None:
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["auth"] = req.headers.get("x-api-key")
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler, key=f"  {API_KEY}\r\n").generate(request())

    assert captured["auth"] == API_KEY


def test_a_key_that_is_only_whitespace_counts_as_missing() -> None:
    assert ClaudeAdapter(settings_for(key=" \n ")).is_configured is False


@pytest.mark.parametrize("key", [API_KEY, "sk-ant-two\nlines-must-not-leak"])
async def test_a_transport_failure_is_logged_without_the_key(
    key: str, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError(f"Illegal header value {key!r}")

    with caplog.at_level(logging.WARNING, logger="pulse-api"), pytest.raises(
        ModelUnavailableError
    ) as excinfo:
        await adapter_with(handler, key=key).generate(request())

    assert excinfo.value.unavailability.reason is UnavailableReason.PROVIDER_ERROR
    assert "LocalProtocolError" in caplog.text
    assert "model.transport_error" in caplog.text
    assert "Illegal header value" in caplog.text
    assert key not in caplog.text
    assert repr(key)[1:-1] not in caplog.text


async def test_a_streaming_transport_failure_is_logged_too(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("name or service not known")

    with caplog.at_level(logging.WARNING, logger="pulse-api"), pytest.raises(
        ModelUnavailableError
    ):
        async for _ in adapter_with(handler).stream(request()):
            pass

    assert "ConnectError" in caplog.text
    assert "name or service not known" in caplog.text
    assert API_KEY not in caplog.text


async def test_a_long_transport_message_is_cut_short(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("x" * 5000)

    with caplog.at_level(logging.WARNING, logger="pulse-api"), pytest.raises(
        ModelUnavailableError
    ):
        await adapter_with(handler).generate(request())

    assert "x" * 201 not in caplog.text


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


def _tool_document(usage: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        **COMPLETION,
        "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "t1", "name": "respond", "input": {"answer": 1}}],
        "usage": usage if usage is not None else COMPLETION["usage"],
    }


async def test_structured_output_marks_its_instructions_for_the_prompt_cache() -> None:
    sent: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        sent.update(json.loads(req.content))
        return httpx.Response(200, json=_tool_document())

    await adapter_with(handler).structured_output(request(), {"type": "object"})

    assert sent["system"] == [
        {"type": "text", "text": "be brief", "cache_control": {"type": "ephemeral"}}
    ]
    assert sent["tool_choice"] == {"type": "tool", "name": "respond"}
    assert [tool["name"] for tool in sent["tools"]] == ["respond"]
    assert "cache_control" not in sent["tools"][0]


async def test_structured_output_asks_the_provider_to_hold_the_answer_to_the_schema() -> None:
    sent: dict[str, Any] = {}
    schema = {"type": "object", "additionalProperties": False, "properties": {}}

    def handler(req: httpx.Request) -> httpx.Response:
        sent.update(json.loads(req.content))
        return httpx.Response(200, json=_tool_document())

    await adapter_with(handler).structured_output(request(), schema)

    tool = sent["tools"][0]
    assert tool["strict"] is True
    assert tool["input_schema"] == schema
    assert sent["tool_choice"] == {"type": "tool", "name": "respond"}


async def test_the_other_calls_do_not_ask_for_strict_output() -> None:
    sent: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        sent.update(json.loads(req.content))
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler).generate(request())

    assert "tools" not in sent


async def test_an_ordinary_generation_keeps_its_system_prompt_as_plain_text() -> None:
    sent: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        sent.update(json.loads(req.content))
        return httpx.Response(200, json=COMPLETION)

    await adapter_with(handler).generate(request())

    assert sent["system"] == "be brief"


async def test_structured_output_without_instructions_sends_no_system() -> None:
    sent: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        sent.update(json.loads(req.content))
        return httpx.Response(200, json=_tool_document())

    bare = ModelRequest(messages=(Message(role="user", content="hello"),), max_tokens=64)
    await adapter_with(handler).structured_output(bare, {"type": "object"})

    assert "system" not in sent


async def test_structured_usage_is_logged_as_token_counts_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    def record(_logger: object, name: str, **fields: Any) -> None:
        events.append((name, fields))

    monkeypatch.setattr(claude_module, "log_event", record)
    usage = {
        "input_tokens": 20,
        "output_tokens": 150,
        "cache_read_input_tokens": 2400,
        "cache_creation_input_tokens": 0,
    }
    adapter = adapter_with(lambda req: httpx.Response(200, json=_tool_document(usage)))

    await adapter.structured_output(request(), {"type": "object"})

    assert events == [
        (
            "model.structured_usage",
            {
                "input_tokens": 20,
                "output_tokens": 150,
                "cache_read_tokens": 2400,
                "cache_write_tokens": 0,
            },
        )
    ]
    assert set(events[0][1]) <= SAFE_FIELDS
    assert API_KEY not in repr(events)


@pytest.mark.parametrize("usage", [None, "many", {"input_tokens": "ten", "output_tokens": True}])
async def test_odd_usage_data_never_breaks_a_structured_call(
    monkeypatch: pytest.MonkeyPatch, usage: Any
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        claude_module, "log_event", lambda _logger, name, **fields: events.append((name, fields))
    )
    document = _tool_document()
    document["usage"] = usage
    adapter = adapter_with(lambda req: httpx.Response(200, json=document))

    result = await adapter.structured_output(request(), {"type": "object"})

    assert result == {"answer": 1}
    for _, fields in events:
        assert all(value == 0 for value in fields.values())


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
