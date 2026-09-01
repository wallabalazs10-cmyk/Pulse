"""Tool contracts.

Blueprint §17: **every tool must declare scope, permissions, risk and side
effects.** Those four are required fields on :class:`ToolDefinition`, not
optional metadata — a tool that cannot state what it touches is one nobody can
reason about, and the registry refuses it.

Risk classification follows Actions v0.1 §3: LOW needs no confirmation, MEDIUM
may depending on settings, HIGH **always** requires it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from app.brain.intent import RiskLevel
from app.permissions.capabilities import Capability


class SideEffect(StrEnum):
    """What a tool changes. Declared, never inferred.

    ``NONE`` is a real claim: it means the tool can be retried freely and needs
    no confirmation. A tool that declares it wrongly is a bug the registry
    cannot catch, which is why the value is stated by the author rather than
    guessed from the risk level.
    """

    NONE = "NONE"
    """Read-only."""

    CREATES = "CREATES"
    MODIFIES = "MODIFIES"
    DELETES = "DELETES"
    SENDS = "SENDS"
    """Leaves Pulse -- a message, an email. Never undoable."""


class ToolOutcome(StrEnum):
    """How an invocation ended."""

    SUCCESS = "SUCCESS"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    NOT_FOUND = "NOT_FOUND"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    """It ran, but the result could not be confirmed. Never SUCCESS."""


#: Risk levels that always require explicit confirmation (Actions v0.1 §3).
ALWAYS_CONFIRM: frozenset[RiskLevel] = frozenset({RiskLevel.HIGH})

#: Side effects that always require confirmation regardless of declared risk.
#: A tool author who marks a deletion LOW has made a mistake, and this is the
#: backstop that keeps that mistake from destroying something.
IRREVERSIBLE_EFFECTS: frozenset[SideEffect] = frozenset(
    {SideEffect.DELETES, SideEffect.SENDS}
)


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """A registered tool.

    ``parameters`` is a JSON-Schema-shaped object. Unknown properties are
    rejected by default (see ``app.tools.validation``) because the arguments
    come from a model, and an unvalidated extra field is the most direct way
    for generated text to reach an executor.
    """

    tool_id: str
    description: str
    risk: RiskLevel
    side_effect: SideEffect
    scope: str
    """What the tool touches, in one phrase. Shown to the user on confirmation."""

    required_permissions: frozenset[Capability] = frozenset()
    parameters: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.tool_id.strip():
            raise ValueError("A tool needs an id.")
        if not self.description.strip():
            raise ValueError(f"Tool {self.tool_id!r} needs a description.")
        if not self.scope.strip():
            # Blueprint §17: scope is mandatory. A tool that cannot say what it
            # touches cannot be confirmed meaningfully by a user.
            raise ValueError(f"Tool {self.tool_id!r} must declare its scope.")

    @property
    def requires_confirmation(self) -> bool:
        """Whether this tool always needs explicit user approval."""
        return (
            self.risk in ALWAYS_CONFIRM or self.side_effect in IRREVERSIBLE_EFFECTS
        )

    @property
    def is_read_only(self) -> bool:
        return self.side_effect is SideEffect.NONE


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    """One attempt to run a tool.

    ``operation_id`` is generated server-side, never supplied by the caller. It
    correlates validation, permission, execution and verification for one
    attempt, so a failure can be traced to a step rather than to a tool.
    """

    tool_id: str
    arguments: dict[str, Any]
    operation_id: UUID = field(default_factory=uuid4)
    confirmed: bool = False
    requested_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))


@dataclass(frozen=True, slots=True)
class ToolResult:
    """The outcome of an invocation.

    There is no ``success`` boolean separate from ``outcome``: one field, so a
    caller cannot read a failed operation as successful by looking at the wrong
    one. Actions v0.1 §5 -- never report success when the action failed.
    """

    operation_id: UUID
    tool_id: str
    outcome: ToolOutcome
    data: dict[str, Any] = field(default_factory=dict)
    failed_step: str | None = None
    """Which pipeline step failed. Actions v0.1 §5 asks for this by name."""

    message: str = ""
    """Safe to show the user."""

    verified: bool = False

    @property
    def succeeded(self) -> bool:
        """True only for a verified success.

        Deliberately not "outcome is SUCCESS": an unverified result is not a
        success, and collapsing the two is how a system reports having done
        something it only attempted.
        """
        return self.outcome is ToolOutcome.SUCCESS and self.verified


__all__ = [
    "ALWAYS_CONFIRM",
    "IRREVERSIBLE_EFFECTS",
    "SideEffect",
    "ToolDefinition",
    "ToolInvocation",
    "ToolOutcome",
    "ToolResult",
]
