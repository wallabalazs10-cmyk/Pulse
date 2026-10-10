"""Provider-neutral model contracts.

Every type the Brain sees lives here. No provider ever appears in these
signatures, so a provider switch stays a change of adapter rather than a change
of domain model (Brain v0.4 §37).

**The unavailability rule.** An unavailable provider must never be
representable as a successful, empty result. That mistake is subtle and
expensive: an empty string reads as *"the model had nothing to say"* rather
than *"the model was never reached"*, and every layer above then treats an
outage as an answer. So:

* :class:`ModelResponse` has no "failed" variant. If you hold one, the call
  succeeded. Empty text in a response is a real answer that happened to be
  empty.
* Unavailability is a separate type, :class:`Unavailability`, carried by
  exceptions in ``app.model_gateway.errors``, and it always names a reason.
* :class:`GatewayStatus` reports readiness without pretending to be a result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final


class Modality(StrEnum):
    """What a model can consume or produce."""

    TEXT = "TEXT"
    VISION = "VISION"
    AUDIO = "AUDIO"


class FinishReason(StrEnum):
    """Why generation stopped. Normalized across providers."""

    COMPLETE = "COMPLETE"
    MAX_TOKENS = "MAX_TOKENS"
    TOOL_USE = "TOOL_USE"
    STOP_SEQUENCE = "STOP_SEQUENCE"
    INTERRUPTED = "INTERRUPTED"
    """The caller cancelled mid-stream. Not an error."""


class UnavailableReason(StrEnum):
    """Why a model could not be reached or used.

    Distinct values rather than one catch-all, because the caller's correct
    response differs: a timeout may be retried, a missing configuration never
    will succeed on retry, and an unsupported capability needs a different
    model rather than another attempt.
    """

    NOT_CONFIGURED = "NOT_CONFIGURED"
    """No credential or model id. Retrying cannot help."""

    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    """The owning task has not landed."""

    CAPABILITY_UNSUPPORTED = "CAPABILITY_UNSUPPORTED"
    """The model cannot do what was asked (Brain v0.4 §33)."""

    PROVIDER_ERROR = "PROVIDER_ERROR"
    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"
    """Repeated failures; the breaker is holding traffic back."""

    INVALID_RESPONSE = "INVALID_RESPONSE"
    """The provider replied with something unusable."""


@dataclass(frozen=True, slots=True)
class Unavailability:
    """Structured explanation of why a model could not be used.

    ``user_message`` is deliberately vague and always safe to show. Provider
    names, endpoints, request ids and credentials belong in ``detail``, which
    goes to logs only.
    """

    reason: UnavailableReason
    detail: str
    retryable: bool
    user_message: str = "I couldn't reach my language model just now."

    def __repr__(self) -> str:
        return f"Unavailability(reason={self.reason.value}, retryable={self.retryable})"


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """What an adapter supports. Used for hard-constraint filtering."""

    model_id: str
    modalities: frozenset[Modality] = frozenset({Modality.TEXT})
    max_context_tokens: int = 0
    supports_streaming: bool = False
    supports_structured_output: bool = False
    supports_tool_calls: bool = False
    languages: frozenset[str] = frozenset()

    def supports(self, modality: Modality) -> bool:
        return modality in self.modalities


#: Image formats a vision-capable model is sent as they are.
IMAGE_MEDIA_TYPES: Final = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


@dataclass(frozen=True, slots=True)
class ImagePart:
    """One picture attached to a message (M14.2).

    The bytes stay out of ``repr``: a picture can be a photographed document,
    and nothing that prints a message should print it.
    """

    media_type: str
    data: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if self.media_type not in IMAGE_MEDIA_TYPES:
            raise ValueError(f"Unsupported image type: {self.media_type}")
        if not self.data:
            raise ValueError("An image needs at least one byte.")


@dataclass(frozen=True, slots=True)
class Message:
    """One conversation turn, in Pulse's own shape.

    Not a provider's message format. Adapters translate on the way out.
    """

    role: str
    content: str
    images: tuple[ImagePart, ...] = ()
    """Pictures sent with ``content``. A request that carries any must also
    require :attr:`Modality.VISION`, so a model that cannot see is reported
    rather than handed an image it would ignore."""


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """A request in Pulse's internal format."""

    messages: tuple[Message, ...]
    system: str | None = None
    max_tokens: int = 1024
    temperature: float | None = None
    stop_sequences: tuple[str, ...] = ()
    required_modalities: frozenset[Modality] = frozenset({Modality.TEXT})
    requires_structured_output: bool = False
    requires_tool_calls: bool = False
    estimated_context_tokens: int = 0

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("A model request needs at least one message.")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens must be positive.")


@dataclass(frozen=True, slots=True)
class Usage:
    """Token accounting. Master §9 asks for usage metadata where available."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class ModelResponse:
    """A completed generation.

    Holding one of these means the call succeeded. There is no failed variant
    by design -- failure is an exception carrying :class:`Unavailability`, so a
    caller cannot accidentally read an outage as an empty answer.
    """

    text: str
    model_id: str
    finish_reason: FinishReason
    usage: Usage = field(default_factory=Usage)
    tool_calls: tuple[ToolCall, ...] = ()

    @property
    def is_empty(self) -> bool:
        """An empty but genuine answer. Not the same as unavailable."""
        return not self.text.strip() and not self.tool_calls


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A tool the model proposed.

    A proposal only. The Brain validates whether the tool is appropriate,
    permitted and safe before anything executes (Brain v0.6 §49). Nothing in
    TASK 07 executes one.
    """

    tool_id: str
    arguments: dict[str, Any]
    call_id: str | None = None


class ChunkType(StrEnum):
    """Streaming chunk kinds, before transport encoding."""

    TEXT_DELTA = "TEXT_DELTA"
    TOOL_CALL = "TOOL_CALL"
    FINISH = "FINISH"


@dataclass(frozen=True, slots=True)
class ModelChunk:
    """One piece of a streamed response, provider-neutral."""

    type: ChunkType
    text: str = ""
    finish_reason: FinishReason | None = None
    usage: Usage | None = None
    tool_call: ToolCall | None = None


class HealthState(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    """Failing intermittently; still receives traffic."""

    UNAVAILABLE = "UNAVAILABLE"
    """Circuit open. No traffic until the cooldown elapses."""


@dataclass(frozen=True, slots=True)
class GatewayStatus:
    """Readiness, reported without pretending to be a result."""

    model_id: str
    state: HealthState
    configured: bool
    unavailability: Unavailability | None = None

    @property
    def usable(self) -> bool:
        return self.configured and self.state is not HealthState.UNAVAILABLE


__all__ = [
    "IMAGE_MEDIA_TYPES",
    "ChunkType",
    "FinishReason",
    "GatewayStatus",
    "HealthState",
    "ImagePart",
    "Message",
    "Modality",
    "ModelCapabilities",
    "ModelChunk",
    "ModelRequest",
    "ModelResponse",
    "ToolCall",
    "Unavailability",
    "UnavailableReason",
    "Usage",
]
