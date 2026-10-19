"""The Model Gateway.

What the Brain talks to. It owns three things the adapters deliberately do not:

* **the circuit breaker** — one provider's health tracked in one place, so a
  failing provider is refused fast rather than timing out per request;
* **routing** — hard-constraint filtering before a call is attempted;
* **normalization into the Brain's event contract** — a stream of provider-
  neutral chunks becomes ``response_started`` / ``text_delta`` /
  ``response_completed`` / ``error``, defined once in ``app.brain.events``.

The unavailability rule holds throughout: there is no path by which a provider
failure becomes an empty successful response. Failures raise
:class:`ModelUnavailableError`; the streaming helper emits an ``error`` event
and never a ``response_completed``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from app.brain.events import (
    BrainEvent,
    ErrorCode,
    error,
    response_completed,
    response_started,
)
from app.brain.events import text_delta as text_delta_event
from app.common.config import Settings
from app.common.reliability import RetryPolicy, retry
from app.model_gateway.adapter import ModelAdapter, NullModelAdapter
from app.model_gateway.contracts import (
    ChunkType,
    GatewayStatus,
    HealthState,
    ModelChunk,
    ModelRequest,
    ModelResponse,
    Unavailability,
    UnavailableReason,
)
from app.model_gateway.errors import ModelUnavailableError
from app.model_gateway.health import CircuitBreaker
from app.model_gateway.router import ModelRouter
from app.telemetry.logging import log_event
from app.telemetry.metrics import ROUTING_OVERHEAD, metrics

logger = logging.getLogger("pulse-api")


class ModelGateway:
    """Provider-agnostic entry point for model calls."""

    __slots__ = ("_breaker", "_policy", "_router")

    def __init__(
        self,
        router: ModelRouter,
        breaker: CircuitBreaker | None = None,
        *,
        policy: RetryPolicy | None = None,
    ) -> None:
        self._router = router
        self._breaker = breaker or CircuitBreaker()
        self._policy = policy or RetryPolicy()

    # ------------------------------------------------------------------
    def status(self) -> GatewayStatus:
        """Readiness. Never a stand-in for a result."""
        adapter = self._router.primary
        capabilities = adapter.capabilities()
        configured = getattr(adapter, "is_configured", False)
        state = self._breaker.state

        unavailability: Unavailability | None = None
        if not configured:
            unavailability = Unavailability(
                reason=UnavailableReason.NOT_CONFIGURED,
                detail="Model provider is not configured.",
                retryable=False,
            )
        elif state is HealthState.UNAVAILABLE:
            unavailability = Unavailability(
                reason=UnavailableReason.CIRCUIT_OPEN,
                detail="Circuit is open after repeated failures.",
                retryable=True,
            )

        return GatewayStatus(
            model_id=capabilities.model_id,
            state=state,
            configured=bool(configured),
            unavailability=unavailability,
        )

    def health_snapshot(self) -> dict[str, object]:
        """Non-sensitive health for telemetry (TASK 23)."""
        snapshot = self._breaker.snapshot()
        return {
            "provider": self._router.primary.provider_id,
            "state": snapshot.state.value,
            "consecutive_failures": snapshot.consecutive_failures,
            "failure_ratio": snapshot.failure_ratio,
            "total_calls": snapshot.total_calls,
        }

    # ------------------------------------------------------------------
    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Generate a complete response.

        Raises :class:`ModelUnavailableError` on any failure. It never returns
        an empty response to signal one -- an empty ``ModelResponse`` means the
        model genuinely produced nothing, which is a different fact.
        """
        self._guard()
        with metrics.timer(ROUTING_OVERHEAD):
            adapter = self._router.select(request)

        async def attempt() -> ModelResponse:
            with metrics.timer("model_generate_ms", provider=adapter.provider_id):
                return await adapter.generate(request)

        try:
            # Generation is a read: the provider holds no state we changed, so
            # a retry cannot duplicate anything. Streaming is deliberately not
            # retried -- partial output has already reached the user, and
            # restarting would replay it.
            response = await retry(
                attempt,
                is_retryable=lambda error: (
                    isinstance(error, ModelUnavailableError) and error.retryable
                ),
                policy=self._policy,
                idempotent=True,
            )
        except ModelUnavailableError as error:
            self._breaker.record_failure()
            log_event(
                logger,
                "model.unavailable",
                level=logging.WARNING,
                provider=adapter.provider_id,
                reason=error.unavailability.reason.value,
                retryable=error.unavailability.retryable,
            )
            raise
        except Exception as exc:
            # An adapter bug must not read as a provider outage forever, but it
            # is still a failed call as far as the breaker is concerned.
            self._breaker.record_failure()
            raise ModelUnavailableError.of(
                UnavailableReason.PROVIDER_ERROR,
                f"Adapter raised {type(exc).__name__}.",
                retryable=True,
            ) from exc

        self._breaker.record_success()
        return response

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]:
        """Return a JSON object matching ``schema``.

        The same shape as :meth:`generate`, and for the same reasons: one
        breaker, one routing decision, retried because a structured read
        changes nothing at the provider. Failure raises
        :class:`ModelUnavailableError` -- there is no path by which an outage
        becomes an empty object, which a caller could mistake for a model that
        genuinely had nothing to say.

        The returned dict is the *model's* output. Master §7 applies: a caller
        must treat every key in it as untrusted, and must never use it as
        authorization.
        """
        self._guard()
        with metrics.timer(ROUTING_OVERHEAD):
            adapter = self._router.select(request)

        async def attempt() -> dict[str, Any]:
            with metrics.timer("model_structured_output_ms", provider=adapter.provider_id):
                return await adapter.structured_output(request, schema)

        try:
            document = await retry(
                attempt,
                is_retryable=lambda error: (
                    isinstance(error, ModelUnavailableError) and error.retryable
                ),
                policy=self._policy,
                idempotent=True,
            )
        except ModelUnavailableError as error:
            self._breaker.record_failure()
            log_event(
                logger,
                "model.unavailable",
                level=logging.WARNING,
                provider=adapter.provider_id,
                reason=error.unavailability.reason.value,
                retryable=error.unavailability.retryable,
            )
            raise
        except Exception as exc:
            self._breaker.record_failure()
            raise ModelUnavailableError.of(
                UnavailableReason.PROVIDER_ERROR,
                f"Adapter raised {type(exc).__name__}.",
                retryable=True,
            ) from exc

        self._breaker.record_success()
        return document

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelChunk]:
        """Stream provider-neutral chunks."""
        self._guard()
        with metrics.timer(ROUTING_OVERHEAD):
            adapter = self._router.select(request)

        produced = False
        try:
            async for chunk in adapter.stream(request):
                produced = True
                yield chunk
        except ModelUnavailableError as error:
            self._breaker.record_failure()
            # The same line generate() writes: a stream that fails must not be
            # the one failure the log cannot see. The client still gets the
            # safe message; this is for whoever reads the log.
            log_event(
                logger,
                "model.unavailable",
                level=logging.WARNING,
                provider=adapter.provider_id,
                reason=error.unavailability.reason.value,
                retryable=error.unavailability.retryable,
            )
            raise
        except Exception as exc:
            self._breaker.record_failure()
            log_event(
                logger,
                "model.unavailable",
                level=logging.WARNING,
                provider=adapter.provider_id,
                reason=UnavailableReason.PROVIDER_ERROR.value,
                retryable=True,
            )
            raise ModelUnavailableError.of(
                UnavailableReason.PROVIDER_ERROR,
                f"Adapter raised {type(exc).__name__} mid-stream.",
                retryable=True,
            ) from exc

        if produced:
            self._breaker.record_success()

    async def stream_events(
        self, request: ModelRequest, trace_id: str, *, response_mode: str = "TEXT"
    ) -> AsyncIterator[BrainEvent]:
        """Stream as Brain events, ready for a transport to encode.

        This is where the two transports converge: TASK 08 encodes these over
        SSE and TASK 09 over WebSocket, but neither invents an event.

        A failure yields an ``error`` event and **no** ``response_completed``,
        so a client cannot mistake a broken stream for a finished one.
        """
        started = False
        try:
            async for chunk in self.stream(request):
                if not started:
                    started = True
                    yield response_started(trace_id, response_mode=response_mode)

                if chunk.type is ChunkType.TEXT_DELTA and chunk.text:
                    yield text_delta_event(trace_id, chunk.text)
                elif chunk.type is ChunkType.FINISH:
                    yield response_completed(
                        trace_id,
                        state=(chunk.finish_reason.value if chunk.finish_reason else "COMPLETE"),
                    )
        except ModelUnavailableError as exc:
            yield error(trace_id, exc.brain_error_code, exc.user_message)

    def _guard(self) -> None:
        """Refuse fast while the circuit is open.

        A user told immediately that something is wrong is better served than
        one who waits out a timeout to learn the same thing.
        """
        if not self._breaker.allows_request():
            raise ModelUnavailableError.of(
                UnavailableReason.CIRCUIT_OPEN,
                "Circuit is open after repeated provider failures.",
                retryable=True,
            )


def build_gateway(settings: Settings) -> ModelGateway:
    """Construct the gateway from configuration.

    The only place a provider is chosen by name. An unconfigured or unknown
    provider yields a :class:`NullModelAdapter`, which raises on every call --
    it never returns a plausible empty answer.
    """
    provider = settings.model_provider_primary.strip().lower()

    adapter: ModelAdapter
    if provider == "claude":
        from app.model_gateway.providers.claude import ClaudeAdapter

        adapter = ClaudeAdapter(settings)
    else:
        adapter = NullModelAdapter(
            UnavailableReason.NOT_CONFIGURED,
            f"Unknown model provider: {provider or '(unset)'}",
        )

    return ModelGateway(
        ModelRouter(adapter),
        CircuitBreaker(
            failure_threshold=settings.model_circuit_failure_threshold,
            cooldown_seconds=settings.model_circuit_cooldown_seconds,
        ),
    )


__all__ = ["ErrorCode", "ModelGateway", "build_gateway"]
