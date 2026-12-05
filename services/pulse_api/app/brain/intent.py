"""Intent schema.

The canonical decomposition is Repository Blueprint §11.1 -- ``Intent`` /
``ExecutionContext`` / ``Decision`` -- populated with the union of fields from
MVP Technical Master Specification §7 and Brain v0.2 §16.

**The rule that shapes this module:** model-generated structured output is never
trusted as authorization (Master §7). An extractor proposes an intent; the
orchestrator recomputes every security-sensitive field server-side. A proposal
may *widen* what is required, never narrow it. See
:meth:`Intent.with_server_authority`.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Final
from uuid import UUID, uuid4

from app.permissions.capabilities import Capability

#: Bumped when the shape changes incompatibly. Master §7 requires the schema to
#: be versioned; a trace carrying an old version stays interpretable.
INTENT_SCHEMA_VERSION: Final = 1


class RequestType(StrEnum):
    """Brain v0.2 §17. A single message may carry several."""

    INFORMATION = "INFORMATION"
    CONVERSATION = "CONVERSATION"
    MEMORY_RETRIEVAL = "MEMORY_RETRIEVAL"
    MEMORY_UPDATE = "MEMORY_UPDATE"
    VISION_ANALYSIS = "VISION_ANALYSIS"
    ACTION = "ACTION"
    AUTOMATION = "AUTOMATION"
    NAVIGATION = "NAVIGATION"
    CLARIFICATION = "CLARIFICATION"
    SUMMARY = "SUMMARY"
    """M11: 'summarise my conversation / notes' -- a read over the person's own
    recent conversations and memories, answered by the model."""
    COMMUNICATION = "COMMUNICATION"
    """M12.3: 'call Mom' / 'text Anna that I'm late'. Performed by the phone's
    own dialer or messaging app after the person confirms; Pulse never places
    a call or sends a message itself."""
    MIXED = "MIXED"


class ResponseMode(StrEnum):
    TEXT = "TEXT"
    VOICE = "VOICE"
    SILENT = "SILENT"
    """Acknowledged without speaking -- Pulse's default is silence."""


class RiskLevel(StrEnum):
    """Actions Specification v0.1 §3."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class Confidence(StrEnum):
    """Brain v0.1 §8.

    Bands rather than a float: the corpus deliberately declines to fix numeric
    thresholds (Brain v0.5 §42 -- calibrate from evaluation data, not
    intuition). Bands keep the decision rules honest until TASK 13/14 produce
    calibration data.
    """

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class FreshnessRequirement(StrEnum):
    """Whether an answer may come from model knowledge at all."""

    NONE = "NONE"
    """Static facts. Model knowledge is acceptable."""

    RECENT = "RECENT"
    """Changes over days or weeks."""

    LIVE = "LIVE"
    """Must come from a live source. Never from model knowledge."""


@dataclass(frozen=True, slots=True)
class Entity:
    """A thing the request refers to."""

    kind: str
    value: str


#: Entity kind naming the app an ``ACTION`` asks the phone to open (M12.2).
#: The ``device.`` namespace is the device-action family, not a server tool.
DEVICE_APP_KIND: Final = "device.app"

#: Device actions (M12.2 / M12.3). The event the Brain emits names one of
#: these; the client performs it.
OPEN_APP_ACTION: Final = "open_app"
CALL_ACTION: Final = "call"
SEND_MESSAGE_ACTION: Final = "send_message"

#: Clock actions: a timer or an alarm set in the phone's own clock app. They
#: touch only the person's own device and are undone in the clock app, so, like
#: opening an app, the request itself is the consent.
SET_TIMER_ACTION: Final = "set_timer"
SET_ALARM_ACTION: Final = "set_alarm"

#: Creating a calendar event (v1 of the actions): the phone opens its own
#: calendar with the event filled in, and the person saves it there. Nothing is
#: created until they do, so, like composing a message, the phone's own app is
#: the confirmation. The date is an absolute local date the extractor worked
#: out from the person's own clock (``ExecutionContext.local_time``).
CREATE_EVENT_ACTION: Final = "create_event"
CREATE_REMINDER_ACTION: Final = "create_reminder"

#: Reading the person's calendar to answer a question about their schedule.
#: Unlike every other device action this one comes *back*: the phone reads
#: the entries for the asked window and sends them in a second request, which
#: is answered from them and never stored. The window is two absolute local
#: dates (inclusive) the extractor worked out from the person's own clock.
READ_CALENDAR_ACTION: Final = "read_calendar"
DEVICE_FROM_DATE_KIND: Final = "device.from_date"
DEVICE_TO_DATE_KIND: Final = "device.to_date"
DEVICE_TITLE_KIND: Final = "device.title"
DEVICE_DATE_KIND: Final = "device.date"
DEVICE_DURATION_KIND: Final = "device.duration_minutes"
DEVICE_PLACE_KIND: Final = "device.place"

#: Starting the interpreter (M13.3): the phone opens its own interpreter
#: screen and begins listening. It reaches no one and changes nothing outside
#: Pulse, so, like opening an app, the request itself is the consent. The
#: languages, when the person named them, travel as two-letter codes.
START_INTERPRETER_ACTION: Final = "start_interpreter"
DEVICE_SELF_LANGUAGE_KIND: Final = "device.self_language"
DEVICE_PARTNER_LANGUAGE_KIND: Final = "device.partner_language"

#: Entity kinds of a clock request: a timer's length in whole seconds, an
#: alarm's hour (0-23) and minute (0-59). The label, when the person gave one,
#: travels as ``device.text``.
DEVICE_SECONDS_KIND: Final = "device.seconds"
DEVICE_HOUR_KIND: Final = "device.hour"
DEVICE_MINUTE_KIND: Final = "device.minute"

#: Entity kinds of a COMMUNICATION request: the kind of action, who it is
#: for (a contact's name, as said), a number when the person said one, and
#: the text of a message. All under the ``device.`` namespace.
DEVICE_ACTION_KIND: Final = "device.action"
DEVICE_CONTACT_KIND: Final = "device.contact"
DEVICE_NUMBER_KIND: Final = "device.number"
DEVICE_TEXT_KIND: Final = "device.text"

#: Car mode (the in-vehicle voice assistant): controls of the car's cabin. They
#: are device actions like the rest -- the request itself is the consent -- but
#: the extractor may propose them only when the request is marked as coming from
#: a car (``ExecutionContext.car_mode``). The vehicle itself carries them out:
#: Pulse's job ends at a checked, structured request.
CAR_CLIMATE_SET_ACTION: Final = "car_climate_set"
CAR_CLIMATE_ADJUST_ACTION: Final = "car_climate_adjust"
CAR_FAN_ADJUST_ACTION: Final = "car_fan_adjust"
CAR_SEAT_HEAT_ACTION: Final = "car_seat_heat"
CAR_DEFROST_ACTION: Final = "car_defrost"
CAR_WINDOW_ACTION: Final = "car_window"
CAR_VOLUME_ADJUST_ACTION: Final = "car_volume_adjust"
CAR_AC_POWER_ACTION: Final = "car_ac_power"
CAR_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        CAR_CLIMATE_SET_ACTION,
        CAR_CLIMATE_ADJUST_ACTION,
        CAR_FAN_ADJUST_ACTION,
        CAR_SEAT_HEAT_ACTION,
        CAR_DEFROST_ACTION,
        CAR_WINDOW_ACTION,
        CAR_VOLUME_ADJUST_ACTION,
        CAR_AC_POWER_ACTION,
    }
)

#: Entity kinds of a car request: an exact temperature, a signed number of
#: steps, which seat, which window, an on/off or open/closed state, and which
#: glass to clear.
DEVICE_TEMPERATURE_KIND: Final = "device.temperature"
DEVICE_DELTA_KIND: Final = "device.delta"
DEVICE_SEAT_KIND: Final = "device.seat"
DEVICE_WINDOW_KIND: Final = "device.window"
DEVICE_STATE_KIND: Final = "device.state"
DEVICE_TARGET_KIND: Final = "device.target"


@dataclass(frozen=True, slots=True)
class TemporalScope:
    """When the request is about."""

    expression: str | None = None
    resolved_start: str | None = None
    resolved_end: str | None = None


@dataclass(frozen=True, slots=True)
class Intent:
    """A structured understanding of one request.

    Everything here is a *proposal* until the orchestrator applies server
    authority. Treat ``required_capabilities``, ``required_permissions`` and
    ``risk_level`` on a raw extractor output as untrusted input.
    """

    intent_id: UUID = field(default_factory=uuid4)
    schema_version: int = INTENT_SCHEMA_VERSION

    goal: str = ""
    request_types: tuple[RequestType, ...] = ()
    entities: tuple[Entity, ...] = ()
    temporal_scope: TemporalScope | None = None
    language: str | None = None

    freshness_requirement: FreshnessRequirement = FreshnessRequirement.NONE
    required_capabilities: frozenset[str] = frozenset()
    required_permissions: frozenset[Capability] = frozenset()
    risk_level: RiskLevel = RiskLevel.LOW
    confidence: Confidence = Confidence.LOW
    response_mode: ResponseMode = ResponseMode.TEXT

    def with_server_authority(
        self,
        *,
        required_capabilities: frozenset[str],
        required_permissions: frozenset[Capability],
        risk_level: RiskLevel,
    ) -> Intent:
        """Return a copy whose security-sensitive fields are server-derived.

        The server-computed values are unioned with whatever the extractor
        proposed, and the risk level takes the **higher** of the two. A model
        can therefore make Pulse more careful but never less: dropping a
        required permission or downgrading a risk level is impossible by
        construction rather than by review.
        """
        return replace(
            self,
            required_capabilities=required_capabilities | self.required_capabilities,
            required_permissions=required_permissions | self.required_permissions,
            risk_level=max(risk_level, self.risk_level, key=_risk_order),
        )

    def is_write(self) -> bool:
        """Whether this request has side effects (Brain v0.6 §52)."""
        write_types = {
            RequestType.ACTION,
            RequestType.AUTOMATION,
            RequestType.COMMUNICATION,
            RequestType.MEMORY_UPDATE,
        }
        return bool(write_types.intersection(self.request_types))


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Per-request identity and correlation.

    Separate from :class:`Intent` because none of it is ever model-derived:
    these values come from the authenticated request and the orchestrator.
    """

    request_id: UUID
    user_id: UUID
    conversation_id: UUID | None = None
    device_id: UUID | None = None
    approved_permissions: frozenset[Capability] = frozenset()
    selected_model: str | None = None
    tool_plan: tuple[str, ...] = ()
    language: str | None = None
    """The user's language for the Brain's own deterministic replies (M9.2).

    Resolved by the conversation service from the request's language tag or
    the profile's stored locale; ``None`` means English. Server-owned: the
    model never sees or sets it.
    """
    local_time: datetime | None = None
    """The person's own clock, with its UTC offset, as their phone reported it.

    ``None`` when the phone said nothing or said something unusable (see
    :mod:`app.conversation.local_time`). Client-reported but validated before
    it gets here; it only ever decides what "tomorrow" means, never who the
    person is or what they may do.
    """
    turn_id: UUID | None = None
    """The persisted user turn this execution belongs to (M8.1).

    Set by the conversation service after the turn is committed; ``None`` for
    callers that have no turn, such as the direct tool route. Server-owned
    like everything else here -- it keys the turn's side effects (a memory
    saved by this turn gets an id derived from it) and the model can neither
    see nor set it.
    """
    car_mode: bool = False
    """Whether the request comes from a vehicle's voice assistant.

    Server-owned like everything else here: the model can neither see nor set
    it. It decides which actions the extractor may propose -- the car's cabin
    controls only exist in car mode -- and nothing about who the person is or
    what they may do. Off unless the caller turns it on.
    """

    @property
    def trace_id(self) -> str:
        """Correlation id propagated through Brain, model and tool calls."""
        return str(self.request_id)


@dataclass(frozen=True, slots=True)
class Decision:
    """One orchestration step's outcome, recorded for the trace."""

    next_state: str
    rationale_code: str
    confidence: Confidence = Confidence.MEDIUM
    required_action: str | None = None


_RISK_ORDER: Final[dict[RiskLevel, int]] = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
}


def _risk_order(level: RiskLevel) -> int:
    return _RISK_ORDER[level]


__all__ = [
    "INTENT_SCHEMA_VERSION",
    "Confidence",
    "Decision",
    "Entity",
    "ExecutionContext",
    "FreshnessRequirement",
    "Intent",
    "RequestType",
    "ResponseMode",
    "RiskLevel",
    "TemporalScope",
]
