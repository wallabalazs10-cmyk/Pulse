"""Capability routing.

Maps a request type to the capabilities and Pulse permissions it needs. This
table is **server authority**: it is what makes "model output is never trusted
as authorization" (Master §7) concrete rather than aspirational.

An extractor proposes an intent. The orchestrator looks the requirements up
here, and :meth:`Intent.with_server_authority` unions them with whatever was
proposed. A model can therefore make Pulse ask for *more* permission or treat a
request as *riskier*, never the reverse.

Brain v0.2 §19 also asks for the smallest sufficient capability set, for
latency, cost and data minimisation. That is why this is a lookup keyed on
request type rather than a blanket "request everything and filter later".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from app.brain.intent import FreshnessRequirement, Intent, RequestType, RiskLevel
from app.permissions.capabilities import Capability


class BrainCapability:
    """Internal module names the Brain can call.

    Strings rather than an enum so a later task can register a capability
    without editing this module. Kept as constants so typos fail at import.
    """

    CONTEXT: Final = "context"
    MEMORY_READ: Final = "memory.read"
    MEMORY_WRITE: Final = "memory.write"
    KNOWLEDGE: Final = "knowledge"
    CONVERSATION_READ: Final = "conversation.read"
    TOOLS: Final = "tools"
    DEVICE_ACTION: Final = "device.action"
    """Something only the phone can do (M12.2: open an app). Not a server
    tool: the Brain emits a ``device_action`` event and the client acts."""
    VISION: Final = "vision"


@dataclass(frozen=True, slots=True)
class RoutingRule:
    """What a request type requires, decided server-side."""

    capabilities: frozenset[str]
    permissions: frozenset[Capability]
    risk: RiskLevel


#: Context is required by every request type: the Brain always resolves the
#: active conversation before deciding anything else (Brain v0.1 §13).
_CONTEXT_ONLY: Final = frozenset({BrainCapability.CONTEXT})

#: The two reads a summary (M11) draws on: memories and recent conversations.
_SUMMARY_READS: Final = frozenset({BrainCapability.MEMORY_READ, BrainCapability.CONVERSATION_READ})

ROUTING_TABLE: Final[dict[RequestType, RoutingRule]] = {
    RequestType.CONVERSATION: RoutingRule(
        capabilities=_CONTEXT_ONLY,
        permissions=frozenset(),
        risk=RiskLevel.LOW,
    ),
    RequestType.INFORMATION: RoutingRule(
        capabilities=_CONTEXT_ONLY | {BrainCapability.KNOWLEDGE},
        permissions=frozenset(),
        risk=RiskLevel.LOW,
    ),
    RequestType.MEMORY_RETRIEVAL: RoutingRule(
        capabilities=_CONTEXT_ONLY | {BrainCapability.MEMORY_READ},
        permissions=frozenset({Capability.LONG_TERM_MEMORY}),
        risk=RiskLevel.LOW,
    ),
    RequestType.MEMORY_UPDATE: RoutingRule(
        capabilities=_CONTEXT_ONLY | {BrainCapability.MEMORY_WRITE},
        permissions=frozenset({Capability.LONG_TERM_MEMORY}),
        risk=RiskLevel.MEDIUM,
    ),
    # M12.2: an ACTION is an explicit request to do something on the person's
    # own phone (today: open an app). It is routed to the device, not to a
    # server tool, and no Pulse permission gates it -- the request itself is
    # the consent. MEDIUM because it leaves the app.
    RequestType.ACTION: RoutingRule(
        capabilities=_CONTEXT_ONLY | {BrainCapability.DEVICE_ACTION},
        permissions=frozenset(),
        risk=RiskLevel.MEDIUM,
    ),
    # M12.3: calling or texting someone. HIGH risk: it reaches another person
    # and costs money or attention. The device asks the person to confirm, and
    # the phone's own dialer / messaging app takes the final tap; reading the
    # contact book to resolve a name is what CONTACTS gates.
    RequestType.COMMUNICATION: RoutingRule(
        capabilities=_CONTEXT_ONLY | {BrainCapability.DEVICE_ACTION},
        permissions=frozenset({Capability.CONTACTS}),
        risk=RiskLevel.HIGH,
    ),
    RequestType.AUTOMATION: RoutingRule(
        capabilities=_CONTEXT_ONLY | {BrainCapability.TOOLS},
        permissions=frozenset({Capability.NOTIFICATIONS}),
        risk=RiskLevel.HIGH,
    ),
    RequestType.NAVIGATION: RoutingRule(
        capabilities=_CONTEXT_ONLY,
        permissions=frozenset(),
        risk=RiskLevel.LOW,
    ),
    RequestType.CLARIFICATION: RoutingRule(
        capabilities=_CONTEXT_ONLY,
        permissions=frozenset(),
        risk=RiskLevel.LOW,
    ),
    # M11. A summary reads the person's own recent conversations and memories
    # under their RLS session and writes nothing, so no Pulse permission gates
    # it (own data, low risk). The memory port still applies the long-term
    # memory permission itself and degrades to a note when it is withheld.
    RequestType.SUMMARY: RoutingRule(
        capabilities=_CONTEXT_ONLY | _SUMMARY_READS,
        permissions=frozenset(),
        risk=RiskLevel.LOW,
    ),
    # Vision is out of MVP scope. The rule exists so the request type routes
    # somewhere explicit rather than falling through to a default, and the
    # Permission Center refuses SCREEN_VISION unconditionally -- so a request
    # routed here is denied at the permission gate rather than half-served.
    RequestType.VISION_ANALYSIS: RoutingRule(
        capabilities=_CONTEXT_ONLY | {BrainCapability.VISION},
        permissions=frozenset({Capability.SCREEN_VISION}),
        risk=RiskLevel.MEDIUM,
    ),
    RequestType.MIXED: RoutingRule(
        capabilities=_CONTEXT_ONLY,
        permissions=frozenset(),
        risk=RiskLevel.MEDIUM,
    ),
}

#: Capabilities with no implementation in this build. The orchestrator refuses
#: them before anything is gathered, so a request cannot get halfway through a
#: plan that was never going to work.
UNIMPLEMENTED_CAPABILITIES: Final[frozenset[str]] = frozenset(
    {BrainCapability.VISION}
)


def resolve(intent: Intent) -> RoutingRule:
    """Compute the server-authoritative requirements for ``intent``.

    A message may carry several request types (Brain v0.2 §17), so the result
    is the union of their rules and the highest risk among them -- the safe
    direction when a request is ambiguous.

    An intent with no recognised request type falls back to conversation, which
    requires no permissions. That is the conservative default: an
    unclassifiable request should not be granted capabilities on the strength
    of a guess.
    """
    types = intent.request_types or (RequestType.CONVERSATION,)

    capabilities: set[str] = set()
    permissions: set[Capability] = set()
    risk = RiskLevel.LOW

    for request_type in types:
        rule = ROUTING_TABLE.get(request_type, ROUTING_TABLE[RequestType.CONVERSATION])
        capabilities |= rule.capabilities
        permissions |= rule.permissions
        risk = max(risk, rule.risk, key=_risk_rank)

    # A live-freshness request must reach a live source, whatever its type.
    # Master §13: time-sensitive facts never come from model knowledge.
    if intent.freshness_requirement is FreshnessRequirement.LIVE:
        capabilities.add(BrainCapability.KNOWLEDGE)

    return RoutingRule(
        capabilities=frozenset(capabilities),
        permissions=frozenset(permissions),
        risk=risk,
    )


def unimplemented(capabilities: frozenset[str]) -> frozenset[str]:
    """Which of ``capabilities`` this build cannot provide."""
    return capabilities & UNIMPLEMENTED_CAPABILITIES


_RANK: Final[dict[RiskLevel, int]] = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
}


def _risk_rank(level: RiskLevel) -> int:
    return _RANK[level]


__all__ = [
    "ROUTING_TABLE",
    "UNIMPLEMENTED_CAPABILITIES",
    "BrainCapability",
    "RoutingRule",
    "resolve",
    "unimplemented",
]
