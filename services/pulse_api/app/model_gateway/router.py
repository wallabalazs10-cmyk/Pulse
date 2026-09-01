"""Model selection.

Brain v0.5 §41: hard constraints first, then scoring. With one provider the
scoring half is vacuous, so TASK 07 implements the constraint filter and a
stable primary choice, and leaves scoring to the task that adds a second
provider. Building weighted scoring now would mean tuning coefficients against
a single candidate -- an exercise with no signal in it.

What is implemented is the part that matters even with one model: a request
that a model *cannot* serve is refused explicitly rather than attempted and
silently mangled (Brain v0.4 §33).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.model_gateway.adapter import ModelAdapter
from app.model_gateway.contracts import (
    ModelCapabilities,
    ModelRequest,
    UnavailableReason,
)
from app.model_gateway.errors import ModelUnavailableError


@dataclass(frozen=True, slots=True)
class ConstraintViolation:
    """Why a candidate was filtered out."""

    constraint: str
    detail: str


def check_constraints(
    request: ModelRequest, capabilities: ModelCapabilities
) -> tuple[ConstraintViolation, ...]:
    """Hard constraints from Brain v0.5 §41.

    Returns every violation rather than the first, so a log line explains the
    whole gap instead of sending someone round the loop one constraint at a
    time.
    """
    violations: list[ConstraintViolation] = []

    missing = request.required_modalities - capabilities.modalities
    if missing:
        violations.append(
            ConstraintViolation(
                "modality",
                f"missing {','.join(sorted(m.value for m in missing))}",
            )
        )

    if (
        capabilities.max_context_tokens
        and request.estimated_context_tokens > capabilities.max_context_tokens
    ):
        violations.append(
            ConstraintViolation(
                "context",
                f"{request.estimated_context_tokens} > {capabilities.max_context_tokens}",
            )
        )

    if request.requires_structured_output and not capabilities.supports_structured_output:
        violations.append(
            ConstraintViolation("structured_output", "not supported by this model")
        )

    if request.requires_tool_calls and not capabilities.supports_tool_calls:
        violations.append(
            ConstraintViolation("tool_calls", "not supported by this model")
        )

    return tuple(violations)


class ModelRouter:
    """Selects an adapter for a request.

    One primary today (Blueprint §12.2). The seam is what matters: adding a
    provider means registering an adapter, not changing the Brain.
    """

    __slots__ = ("_fallbacks", "_primary")

    def __init__(
        self, primary: ModelAdapter, fallbacks: tuple[ModelAdapter, ...] = ()
    ) -> None:
        self._primary = primary
        self._fallbacks = fallbacks

    @property
    def primary(self) -> ModelAdapter:
        return self._primary

    def candidates(self) -> tuple[ModelAdapter, ...]:
        return (self._primary, *self._fallbacks)

    def select(self, request: ModelRequest) -> ModelAdapter:
        """Return the first candidate that satisfies every hard constraint.

        Raises :class:`ModelUnavailableError` with
        ``CAPABILITY_UNSUPPORTED`` when none does. Refusing is the correct
        outcome: attempting a request the model cannot serve produces a
        confidently wrong answer, which is worse than no answer.
        """
        violations: dict[str, tuple[ConstraintViolation, ...]] = {}

        for adapter in self.candidates():
            found = check_constraints(request, adapter.capabilities())
            if not found:
                return adapter
            violations[adapter.provider_id] = found

        detail = "; ".join(
            f"{provider}: " + ", ".join(f"{v.constraint} ({v.detail})" for v in found)
            for provider, found in violations.items()
        )
        raise ModelUnavailableError.of(
            UnavailableReason.CAPABILITY_UNSUPPORTED,
            detail or "no candidates registered",
            retryable=False,
            user_message="I can't handle that kind of request with my current model.",
        )


__all__ = ["ConstraintViolation", "ModelRouter", "check_constraints"]
