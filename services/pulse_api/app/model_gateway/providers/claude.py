"""Claude adapter.

**The only module in Pulse that knows this provider exists.** Everything above
it speaks the contracts in ``app.model_gateway.contracts``; nothing above it
imports this module by name except the gateway factory.

Implemented directly against the HTTP API with ``httpx`` rather than through a
vendor SDK. Two reasons: the translation into Pulse contracts has to be written
either way, and doing it here makes it structurally impossible for a vendor
type to escape — there is no vendor type in the process at all.

The credential lives in :class:`Settings` and is read once here. It is never
logged, never placed in an error message, and never reaches a prompt.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Final

import httpx

from app.common.config import Settings
from app.model_gateway.contracts import (
    ChunkType,
    FinishReason,
    Message,
    Modality,
    ModelCapabilities,
    ModelChunk,
    ModelRequest,
    ModelResponse,
    ToolCall,
    UnavailableReason,
    Usage,
)
from app.model_gateway.errors import ModelUnavailableError
from app.telemetry.logging import log_event

API_BASE: Final = "https://api.anthropic.com"
MESSAGES_PATH: Final = "/v1/messages"
API_VERSION: Final = "2023-06-01"

logger = logging.getLogger("pulse-api")

#: Provider stop reasons -> Pulse finish reasons.
_FINISH_REASONS: Final[dict[str, FinishReason]] = {
    "end_turn": FinishReason.COMPLETE,
    "max_tokens": FinishReason.MAX_TOKENS,
    "stop_sequence": FinishReason.STOP_SEQUENCE,
    "tool_use": FinishReason.TOOL_USE,
}

#: HTTP status -> unavailability. Retryability is what the caller acts on.
_STATUS_REASONS: Final[dict[int, tuple[UnavailableReason, bool]]] = {
    400: (UnavailableReason.PROVIDER_ERROR, False),
    401: (UnavailableReason.NOT_CONFIGURED, False),
    403: (UnavailableReason.NOT_CONFIGURED, False),
    404: (UnavailableReason.PROVIDER_ERROR, False),
    413: (UnavailableReason.CAPABILITY_UNSUPPORTED, False),
    429: (UnavailableReason.RATE_LIMITED, True),
    500: (UnavailableReason.PROVIDER_ERROR, True),
    502: (UnavailableReason.PROVIDER_ERROR, True),
    503: (UnavailableReason.PROVIDER_ERROR, True),
    529: (UnavailableReason.PROVIDER_ERROR, True),
}


def _provider_error_summary(response: httpx.Response) -> str:
    """The provider error's type and message, if the body carries them.

    Anthropic returns ``{"type": "error", "error": {"type": .., "message": ..}}``
    on a 4xx. Only those two fields are read -- never the whole body -- so an
    unknown model or a malformed request is named in the log without echoing
    input. The API key is not here: it travels in a request header, not the
    response body.
    """
    try:
        body = response.json()
    except ValueError:
        return "(non-JSON body)"
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return f"{error.get('type') or '?'}: {error.get('message') or '?'}"[:300]
    return "(no error object)"


def _count(value: object) -> int:
    """A token count from provider JSON: a non-negative integer, else zero."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _log_structured_usage(document: dict[str, Any]) -> None:
    """Record what one structured call cost in tokens. Counts only, never text.

    Shows whether the prompt cache is doing its job: tokens read back from it
    are billed at a fraction of the normal input price, tokens written to it at
    a small premium, and everything else at the full price.
    """
    raw = document.get("usage")
    if not isinstance(raw, dict):
        return
    log_event(
        logger,
        "model.structured_usage",
        input_tokens=_count(raw.get("input_tokens")),
        output_tokens=_count(raw.get("output_tokens")),
        cache_read_tokens=_count(raw.get("cache_read_input_tokens")),
        cache_write_tokens=_count(raw.get("cache_creation_input_tokens")),
    )


class ClaudeAdapter:
    """Claude, behind the Pulse adapter interface."""

    provider_id = "claude"

    __slots__ = ("_api_key", "_client", "_model_id", "_timeout", "_workspace_id")

    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None) -> None:
        key = settings.anthropic_api_key
        # Trimmed like the model and workspace ids: a key pasted into a hosting
        # dashboard often carries a trailing space or newline, which is not a
        # legal header value, so the request would never leave the process.
        self._api_key = key.get_secret_value().strip() if key is not None else ""
        self._model_id = settings.anthropic_model.strip()
        self._workspace_id = settings.anthropic_workspace_id.strip()
        self._timeout = float(settings.model_timeout_seconds)
        self._client = client

    # ------------------------------------------------------------------
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            model_id=self._model_id or "unconfigured",
            modalities=frozenset({Modality.TEXT, Modality.VISION}),
            max_context_tokens=200_000,
            supports_streaming=True,
            supports_structured_output=True,
            supports_tool_calls=True,
        )

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key and self._model_id)

    def _require_configuration(self) -> None:
        """Fail explicitly rather than attempting a call that cannot work."""
        if not self._api_key:
            raise ModelUnavailableError.of(
                UnavailableReason.NOT_CONFIGURED,
                "ANTHROPIC_API_KEY is not set.",
                retryable=False,
            )
        if not self._model_id:
            raise ModelUnavailableError.of(
                UnavailableReason.NOT_CONFIGURED,
                "ANTHROPIC_MODEL is not set.",
                retryable=False,
            )

    # ------------------------------------------------------------------
    async def generate(self, request: ModelRequest) -> ModelResponse:
        payload = self._build_payload(request, stream=False)
        document = await self._post(payload)
        return self._to_response(document)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelChunk]:
        """Stream a response as provider-neutral chunks.

        The provider's server-sent events are translated here, so the transport
        layer above never sees a provider event name. Unknown event types are
        ignored rather than raising: a provider adding an event must not break
        a running deployment.
        """
        self._require_configuration()
        payload = self._build_payload(request, stream=True)

        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        owns_client = self._client is None
        try:
            async with client.stream(
                "POST", f"{API_BASE}{MESSAGES_PATH}", json=payload, headers=self._headers()
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise self._status_error(response)

                async for chunk in self._parse_stream(response):
                    yield chunk
        except httpx.TimeoutException as exc:
            raise ModelUnavailableError.of(
                UnavailableReason.TIMEOUT, "Streaming request timed out.", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            self._log_transport_failure(exc)
            raise ModelUnavailableError.of(
                UnavailableReason.PROVIDER_ERROR,
                f"Transport failure: {type(exc).__name__}",
                retryable=True,
            ) from exc
        finally:
            if owns_client:
                await client.aclose()

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]:
        """Request JSON matching ``schema``.

        Implemented as a single-tool call, which is how this provider produces
        reliable structured output. The parsed object is validated as a dict
        here; the *caller* is still responsible for treating its contents as
        untrusted -- Master §7 applies to everything a model emits.
        """
        tool = {
            "name": "respond",
            "description": "Return the answer in the required structure.",
            "input_schema": schema,
            # Strict mode: the provider constrains its output to the schema
            # instead of leaving the shape to the model's good behaviour. The
            # schema passed in must therefore be one strict mode accepts
            # (closed objects, no length or range keywords, no nullable
            # types); the extractor's is, and a test holds it to that.
            "strict": True,
        }
        payload = self._build_payload(request, stream=False)
        if request.system:
            # The same instructions (and the same tool definition, which comes
            # before them in the prompt) go out with every structured call, so
            # they are marked for the provider's prompt cache: a repeat within
            # a few minutes is read back at a fraction of the price instead of
            # being paid for in full each time. Only this path does it; the
            # answers people read keep their system prompt as plain text.
            payload["system"] = [
                {
                    "type": "text",
                    "text": request.system,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        payload["tools"] = [tool]
        payload["tool_choice"] = {"type": "tool", "name": "respond"}

        document = await self._post(payload)
        _log_structured_usage(document)
        for block in document.get("content", []):
            if block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
                return dict(block["input"])

        raise ModelUnavailableError.of(
            UnavailableReason.INVALID_RESPONSE,
            "Model did not return structured output.",
            retryable=True,
        )

    async def tool_call(self, request: ModelRequest, tools: list[dict[str, Any]]) -> ModelResponse:
        """Offer tools and return whatever the model proposes.

        Proposals only. Nothing is executed here, and nothing in TASK 07
        executes one -- validation and execution are the Tool Gateway's job
        (Brain v0.6 §49, TASK 18).
        """
        payload = self._build_payload(request, stream=False)
        payload["tools"] = tools
        document = await self._post(payload)
        return self._to_response(document)

    async def health(self) -> bool:
        """Cheap liveness probe.

        A minimal generation rather than an unauthenticated ping, because what
        matters is whether *this credential* can reach *this model*, not
        whether the host resolves.
        """
        if not self.is_configured:
            return False
        try:
            await self.generate(
                ModelRequest(
                    messages=(_ping_message(),),
                    max_tokens=1,
                )
            )
        except ModelUnavailableError:
            return False
        return True

    # ------------------------------------------------------------------
    # Translation
    # ------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }
        # Required when the key is not scoped to a single workspace; harmless to
        # send when it is. Omitted entirely when unset so a workspace-scoped key
        # is not handed an empty header. Never carries the credential.
        if self._workspace_id:
            headers["anthropic-workspace-id"] = self._workspace_id
        return headers

    def _build_payload(self, request: ModelRequest, *, stream: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model_id,
            "max_tokens": request.max_tokens,
            "messages": [_message_payload(message) for message in request.messages],
        }
        if request.system:
            payload["system"] = request.system
        # ``request.temperature`` is deliberately not forwarded. The Messages API
        # now rejects the parameter for current models with a 400
        # ("`temperature` is deprecated for this model"), which surfaced as every
        # document question and every image read failing. Sampling is left to the
        # model; the field stays on ModelRequest so callers need no change.
        if request.stop_sequences:
            payload["stop_sequences"] = list(request.stop_sequences)
        if stream:
            payload["stream"] = True
        return payload

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_configuration()

        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        owns_client = self._client is None
        try:
            response = await client.post(
                f"{API_BASE}{MESSAGES_PATH}", json=payload, headers=self._headers()
            )
        except httpx.TimeoutException as exc:
            raise ModelUnavailableError.of(
                UnavailableReason.TIMEOUT, "Request timed out.", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            self._log_transport_failure(exc)
            raise ModelUnavailableError.of(
                UnavailableReason.PROVIDER_ERROR,
                f"Transport failure: {type(exc).__name__}",
                retryable=True,
            ) from exc
        finally:
            if owns_client:
                await client.aclose()

        if response.status_code >= 400:
            raise self._status_error(response)

        try:
            document = response.json()
        except ValueError as exc:
            raise ModelUnavailableError.of(
                UnavailableReason.INVALID_RESPONSE,
                "Response body was not JSON.",
                retryable=True,
            ) from exc

        if not isinstance(document, dict):
            raise ModelUnavailableError.of(
                UnavailableReason.INVALID_RESPONSE,
                "Response body was not an object.",
                retryable=True,
            )
        return document

    def _log_transport_failure(self, exc: Exception) -> None:
        """Record why a request never completed, without the credential.

        A transport failure has no response, so there is no provider reason to
        log; the exception's own type and message are all there is (a refused
        connection, a name that does not resolve, a header value that is not
        legal). Some of those messages quote the value they rejected, so the
        key is removed -- in both its plain and its escaped form -- before
        anything is written, and the text is cut short.
        """
        detail = str(exc)
        if self._api_key:
            detail = detail.replace(self._api_key, "[redacted]")
            escaped = repr(self._api_key)[1:-1]
            detail = detail.replace(escaped, "[redacted]")
        logger.warning(
            "model.transport_error type=%s detail=%s", type(exc).__name__, detail[:200]
        )

    def _status_error(self, response: httpx.Response) -> ModelUnavailableError:
        """Map a status code, and log the provider's own reason server-side.

        The user-facing exception stays generic. The provider's error *type*
        and *message* go to the log only -- for a 4xx they name the offending
        field (an unknown model, a malformed message list, an oversized
        ``max_tokens``), which is what makes a provider rejection diagnosable.
        Only those two fields are read, so request ids and echoed input stay
        out of both the log and the exception, and the API key is never in the
        response body to begin with.
        """
        status_code = response.status_code
        reason, retryable = _STATUS_REASONS.get(
            status_code, (UnavailableReason.PROVIDER_ERROR, status_code >= 500)
        )
        logger.warning(
            "model.provider_http_error status=%s reason=%s provider_error=%s",
            status_code,
            reason.value,
            _provider_error_summary(response),
        )
        return ModelUnavailableError.of(
            reason, f"Provider returned HTTP {status_code}.", retryable=retryable
        )

    def _to_response(self, document: dict[str, Any]) -> ModelResponse:
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []

        for block in document.get("content", []):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                text_parts.append(block["text"])
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    ToolCall(
                        tool_id=str(block.get("name", "")),
                        arguments=dict(block.get("input") or {}),
                        call_id=block.get("id"),
                    )
                )

        raw_usage = document.get("usage") or {}
        return ModelResponse(
            text="".join(text_parts),
            model_id=str(document.get("model") or self._model_id),
            finish_reason=_FINISH_REASONS.get(
                str(document.get("stop_reason")), FinishReason.COMPLETE
            ),
            usage=Usage(
                input_tokens=int(raw_usage.get("input_tokens") or 0),
                output_tokens=int(raw_usage.get("output_tokens") or 0),
            ),
            tool_calls=tuple(tool_calls),
        )

    async def _parse_stream(self, response: httpx.Response) -> AsyncIterator[ModelChunk]:
        """Translate provider SSE frames into :class:`ModelChunk`."""
        finish: FinishReason | None = None
        usage: Usage | None = None

        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw:
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue

            event_type = event.get("type")

            if event_type == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                    yield ModelChunk(type=ChunkType.TEXT_DELTA, text=delta["text"])

            elif event_type == "message_delta":
                delta = event.get("delta") or {}
                stop_reason = delta.get("stop_reason")
                if stop_reason:
                    finish = _FINISH_REASONS.get(str(stop_reason), FinishReason.COMPLETE)
                raw_usage = event.get("usage") or {}
                if raw_usage:
                    usage = Usage(output_tokens=int(raw_usage.get("output_tokens") or 0))

            elif event_type == "error":
                raise ModelUnavailableError.of(
                    UnavailableReason.PROVIDER_ERROR,
                    "Provider signalled an error mid-stream.",
                    retryable=True,
                )

            elif event_type == "message_stop":
                break

        yield ModelChunk(
            type=ChunkType.FINISH,
            finish_reason=finish or FinishReason.COMPLETE,
            usage=usage,
        )


def _message_payload(message: Message) -> dict[str, Any]:
    """One message in the provider's shape.

    Text only stays a plain string, exactly as before. A message with pictures
    becomes a list of blocks: the pictures first, then the text that refers to
    them, which is the order the provider recommends.
    """
    if not message.images:
        return {"role": message.role, "content": message.content}
    blocks: list[dict[str, Any]] = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": image.media_type,
                "data": base64.b64encode(image.data).decode("ascii"),
            },
        }
        for image in message.images
    ]
    blocks.append({"type": "text", "text": message.content})
    return {"role": message.role, "content": blocks}


def _ping_message() -> Message:
    return Message(role="user", content="ping")


__all__ = ["API_VERSION", "ClaudeAdapter"]
