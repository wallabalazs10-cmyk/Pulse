"""Capability definitions and the permission decision rule.

Pulse-level authorization is stored and enforced separately from any
operating-system permission. A successful OS grant must never imply that the
user has granted the same scope to a Pulse capability (Repository Blueprint
§10). The two are independent, and this module owns the Pulse half.

Every capability carries a purpose string. That is not decoration: Product
Specification v0.1 §6 requires each permission to explain what information is
accessed and why, and a permission the product cannot explain is one it should
not be asking for.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class Capability(StrEnum):
    """The ten Pulse capabilities.

    Matches the ``permissions_capability_valid`` constraint exactly. A value
    here that the database rejects, or the reverse, is a bug in one of them.
    """

    MICROPHONE = "MICROPHONE"
    LONG_TERM_MEMORY = "LONG_TERM_MEMORY"
    FILES = "FILES"
    CALENDAR = "CALENDAR"
    CONTACTS = "CONTACTS"
    LOCATION = "LOCATION"
    NOTIFICATIONS = "NOTIFICATIONS"
    CONNECTED_SERVICES = "CONNECTED_SERVICES"
    CAMERA = "CAMERA"
    SCREEN_VISION = "SCREEN_VISION"


class PermissionState(StrEnum):
    """Matches ``permissions_state_valid``."""

    DENIED = "DENIED"
    SESSION = "SESSION"
    ALWAYS = "ALWAYS"
    PAUSED = "PAUSED"


class PermissionScope(StrEnum):
    """Matches ``permissions_scope_valid``."""

    GLOBAL = "GLOBAL"
    FEATURE = "FEATURE"
    APP = "APP"
    SESSION = "SESSION"


#: Capabilities that exist as definitions but have no implementation.
#:
#: Vision is out of MVP scope: no camera processing, no screen access, no
#: provider integration. These are listed so the Permission Center can show
#: them honestly as unavailable, and :func:`is_allowed` refuses them
#: unconditionally -- even if a stored row said ALWAYS. There must be no code
#: path that turns them into behaviour, and this is that guarantee.
INERT_CAPABILITIES: Final[frozenset[Capability]] = frozenset(
    {Capability.CAMERA, Capability.SCREEN_VISION}
)

#: States that permit a protected operation. Everything else denies, including
#: the absence of a row.
GRANTING_STATES: Final[frozenset[PermissionState]] = frozenset(
    {PermissionState.SESSION, PermissionState.ALWAYS}
)

#: What each capability gives Pulse access to, in the user's terms.
CAPABILITY_PURPOSES: Final[dict[Capability, str]] = {
    Capability.MICROPHONE: (
        "Listen when you speak to Pulse. Audio is processed for the current "
        "request and is not recorded continuously."
    ),
    Capability.LONG_TERM_MEMORY: (
        "Remember things across conversations. Every memory can be inspected, edited and deleted."
    ),
    Capability.FILES: "Read files you explicitly share with Pulse.",
    Capability.CALENDAR: (
        "Read your calendar to answer questions about your schedule. Only the "
        "titles, times and places for the days you ask about are read, and "
        "they are sent to the AI model for that one answer; they are not stored."
    ),
    Capability.CONTACTS: "Recognise people you mention by name.",
    Capability.LOCATION: "Answer questions that depend on where you are.",
    Capability.NOTIFICATIONS: "Deliver reminders you have asked for.",
    Capability.CONNECTED_SERVICES: "Use services you have connected to Pulse.",
    Capability.CAMERA: "Not available in this version.",
    Capability.SCREEN_VISION: "Not available in this version.",
}


class DecisionReason(StrEnum):
    """Why a capability was allowed or refused.

    Carried into logs and telemetry so a refusal is diagnosable without
    guessing, and so the client can explain itself to the user rather than
    failing silently.
    """

    GRANTED = "GRANTED"
    NOT_GRANTED = "NOT_GRANTED"
    """No permission row exists. The fail-closed default."""

    DENIED = "DENIED"
    PAUSED = "PAUSED"
    NOT_AVAILABLE = "NOT_AVAILABLE"
    """The capability has no implementation in this version."""


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    """The outcome of a permission check."""

    capability: Capability
    allowed: bool
    reason: DecisionReason
    state: PermissionState | None

    def __bool__(self) -> bool:
        return self.allowed


def evaluate(capability: Capability, state: PermissionState | None) -> PermissionDecision:
    """Decide whether ``capability`` may be used, given its stored ``state``.

    Fail-closed in three separate ways, because each covers a different
    mistake:

    * ``state is None`` -- no row exists. Absence is a denial, not a default
      grant, so a capability added by a future migration is refused until the
      user grants it rather than being silently open.
    * ``PAUSED`` -- the user asked Pulse to stop. Treated exactly like a denial
      while paused.
    * an inert capability -- refused regardless of what the row says, so a
      stray or malicious ``ALWAYS`` row cannot activate a feature that does not
      exist.

    Pure and synchronous on purpose: the rule is the security property, and it
    should be testable without a database, a request or an event loop.
    """
    if capability in INERT_CAPABILITIES:
        return PermissionDecision(
            capability=capability,
            allowed=False,
            reason=DecisionReason.NOT_AVAILABLE,
            state=state,
        )

    if state is None:
        return PermissionDecision(
            capability=capability,
            allowed=False,
            reason=DecisionReason.NOT_GRANTED,
            state=None,
        )

    if state in GRANTING_STATES:
        return PermissionDecision(
            capability=capability,
            allowed=True,
            reason=DecisionReason.GRANTED,
            state=state,
        )

    reason = DecisionReason.PAUSED if state is PermissionState.PAUSED else DecisionReason.DENIED
    return PermissionDecision(capability=capability, allowed=False, reason=reason, state=state)


def is_allowed(capability: Capability, state: PermissionState | None) -> bool:
    """Shorthand for :func:`evaluate`."""
    return evaluate(capability, state).allowed


def purpose_of(capability: Capability) -> str:
    return CAPABILITY_PURPOSES[capability]


def is_available(capability: Capability) -> bool:
    """Whether the capability has an implementation in this version."""
    return capability not in INERT_CAPABILITIES


__all__ = [
    "CAPABILITY_PURPOSES",
    "GRANTING_STATES",
    "INERT_CAPABILITIES",
    "Capability",
    "DecisionReason",
    "PermissionDecision",
    "PermissionScope",
    "PermissionState",
    "evaluate",
    "is_allowed",
    "is_available",
    "purpose_of",
]
