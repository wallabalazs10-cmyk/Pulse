"""Decision trace.

Brain v0.1 §12: internal decisions should be traceable for debugging and
safety *while minimising stored private content*. Both halves matter, so a
trace records the shape of a decision -- states, rationale codes, capability
names, timings -- and never the user's words, memory contents or knowledge
results.

The rule for anything added later: if a field could contain something the user
said, it does not belong here.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.brain.intent import Confidence, Decision
from app.brain.states import BrainState


@dataclass(frozen=True, slots=True)
class TraceStep:
    """One recorded decision."""

    state: BrainState
    rationale_code: str
    elapsed_ms: float
    confidence: Confidence | None = None
    detail: dict[str, str] = field(default_factory=dict)


class DecisionTrace:
    """Machine-readable record of one request's orchestration."""

    __slots__ = ("_started", "_steps", "trace_id")

    def __init__(self, trace_id: str) -> None:
        self.trace_id = trace_id
        self._steps: list[TraceStep] = []
        self._started = time.monotonic()

    @property
    def steps(self) -> tuple[TraceStep, ...]:
        return tuple(self._steps)

    @property
    def elapsed_ms(self) -> float:
        return (time.monotonic() - self._started) * 1000

    def record(
        self,
        state: BrainState,
        rationale_code: str,
        *,
        confidence: Confidence | None = None,
        **detail: str,
    ) -> None:
        """Append a step. ``detail`` values must be non-sensitive identifiers."""
        self._steps.append(
            TraceStep(
                state=state,
                rationale_code=rationale_code,
                elapsed_ms=self.elapsed_ms,
                confidence=confidence,
                detail=dict(detail),
            )
        )

    def record_decision(self, state: BrainState, decision: Decision) -> None:
        self.record(
            state,
            decision.rationale_code,
            confidence=decision.confidence,
            **(
                {"required_action": decision.required_action}
                if decision.required_action
                else {}
            ),
        )

    def rationale_codes(self) -> tuple[str, ...]:
        return tuple(step.rationale_code for step in self._steps)

    def as_dict(self) -> dict[str, object]:
        """Serialisable form for structured logging (TASK 23)."""
        return {
            "trace_id": self.trace_id,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "steps": [
                {
                    "state": step.state.value,
                    "rationale": step.rationale_code,
                    "elapsed_ms": round(step.elapsed_ms, 2),
                    "confidence": step.confidence.value if step.confidence else None,
                    **step.detail,
                }
                for step in self._steps
            ],
        }


__all__ = ["DecisionTrace", "TraceStep"]
