"""Intent schema and routing tests (TASK 06).

The rule under test throughout: model-generated structured output is never
trusted as authorization (Master §7). A proposal may widen what Pulse requires;
it may never narrow it.
"""

from __future__ import annotations

import pytest

from app.brain import routing
from app.brain.intent import (
    INTENT_SCHEMA_VERSION,
    Confidence,
    ExecutionContext,
    FreshnessRequirement,
    Intent,
    RequestType,
    RiskLevel,
)
from app.brain.routing import BrainCapability
from app.permissions.capabilities import Capability
from uuid import uuid4


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
def test_intent_is_versioned() -> None:
    """Master §7 requires a versioned schema so old traces stay readable."""
    assert Intent().schema_version == INTENT_SCHEMA_VERSION


def test_each_intent_has_a_distinct_id() -> None:
    assert Intent().intent_id != Intent().intent_id


def test_defaults_are_conservative() -> None:
    """An empty intent must not imply capability, permission or confidence."""
    intent = Intent()

    assert intent.required_capabilities == frozenset()
    assert intent.required_permissions == frozenset()
    assert intent.risk_level is RiskLevel.LOW
    assert intent.confidence is Confidence.LOW


def test_execution_context_exposes_a_trace_id() -> None:
    request_id = uuid4()
    context = ExecutionContext(request_id=request_id, user_id=uuid4())

    assert context.trace_id == str(request_id)


# ---------------------------------------------------------------------------
# Server authority
# ---------------------------------------------------------------------------
def test_server_authority_adds_required_permissions() -> None:
    proposed = Intent(request_types=(RequestType.MEMORY_RETRIEVAL,))

    applied = proposed.with_server_authority(
        required_capabilities=frozenset({BrainCapability.MEMORY_READ}),
        required_permissions=frozenset({Capability.LONG_TERM_MEMORY}),
        risk_level=RiskLevel.LOW,
    )

    assert Capability.LONG_TERM_MEMORY in applied.required_permissions


def test_a_proposal_cannot_drop_a_required_permission() -> None:
    """The central guarantee: a model cannot talk its way out of a check."""
    proposed = Intent(
        request_types=(RequestType.MEMORY_RETRIEVAL,),
        required_permissions=frozenset(),
    )

    applied = proposed.with_server_authority(
        required_capabilities=frozenset(),
        required_permissions=frozenset({Capability.LONG_TERM_MEMORY}),
        risk_level=RiskLevel.LOW,
    )

    assert applied.required_permissions == frozenset({Capability.LONG_TERM_MEMORY})


def test_a_proposal_may_add_a_permission() -> None:
    """Widening is allowed: a model can make Pulse more careful."""
    proposed = Intent(required_permissions=frozenset({Capability.LOCATION}))

    applied = proposed.with_server_authority(
        required_capabilities=frozenset(),
        required_permissions=frozenset({Capability.LONG_TERM_MEMORY}),
        risk_level=RiskLevel.LOW,
    )

    assert applied.required_permissions == {
        Capability.LOCATION,
        Capability.LONG_TERM_MEMORY,
    }


def test_a_proposal_cannot_downgrade_risk() -> None:
    proposed = Intent(risk_level=RiskLevel.LOW)

    applied = proposed.with_server_authority(
        required_capabilities=frozenset(),
        required_permissions=frozenset(),
        risk_level=RiskLevel.HIGH,
    )

    assert applied.risk_level is RiskLevel.HIGH


def test_a_proposal_may_upgrade_risk() -> None:
    proposed = Intent(risk_level=RiskLevel.HIGH)

    applied = proposed.with_server_authority(
        required_capabilities=frozenset(),
        required_permissions=frozenset(),
        risk_level=RiskLevel.LOW,
    )

    assert applied.risk_level is RiskLevel.HIGH


def test_applying_authority_does_not_mutate_the_proposal() -> None:
    proposed = Intent(request_types=(RequestType.ACTION,))

    proposed.with_server_authority(
        required_capabilities=frozenset({BrainCapability.TOOLS}),
        required_permissions=frozenset({Capability.NOTIFICATIONS}),
        risk_level=RiskLevel.HIGH,
    )

    assert proposed.required_permissions == frozenset()
    assert proposed.risk_level is RiskLevel.LOW


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("request_type", list(RequestType))
def test_every_request_type_routes_somewhere(request_type: RequestType) -> None:
    """No request type may fall through to an undefined default."""
    rule = routing.resolve(Intent(request_types=(request_type,)))

    assert BrainCapability.CONTEXT in rule.capabilities


def test_an_unclassified_request_requires_no_permissions() -> None:
    """The conservative default: a guess must not earn capabilities."""
    rule = routing.resolve(Intent(request_types=()))

    assert rule.permissions == frozenset()
    assert rule.risk is RiskLevel.LOW


def test_memory_retrieval_requires_the_memory_permission() -> None:
    rule = routing.resolve(Intent(request_types=(RequestType.MEMORY_RETRIEVAL,)))

    assert rule.permissions == frozenset({Capability.LONG_TERM_MEMORY})


def test_mixed_request_types_take_the_union_and_the_higher_risk() -> None:
    rule = routing.resolve(
        Intent(request_types=(RequestType.CONVERSATION, RequestType.AUTOMATION))
    )

    assert rule.risk is RiskLevel.HIGH
    assert BrainCapability.TOOLS in rule.capabilities


def test_live_freshness_forces_a_knowledge_source() -> None:
    """Master §13: time-sensitive facts never come from model knowledge."""
    rule = routing.resolve(
        Intent(
            request_types=(RequestType.CONVERSATION,),
            freshness_requirement=FreshnessRequirement.LIVE,
        )
    )

    assert BrainCapability.KNOWLEDGE in rule.capabilities


def test_vision_routes_to_a_permission_that_can_never_be_granted() -> None:
    """Vision is inert, so a vision request is refused at the gate."""
    rule = routing.resolve(Intent(request_types=(RequestType.VISION_ANALYSIS,)))

    assert Capability.SCREEN_VISION in rule.permissions
    assert BrainCapability.VISION in rule.capabilities
    assert routing.unimplemented(rule.capabilities) == {BrainCapability.VISION}


def test_implemented_capabilities_are_not_flagged_unavailable() -> None:
    rule = routing.resolve(Intent(request_types=(RequestType.MEMORY_RETRIEVAL,)))

    assert routing.unimplemented(rule.capabilities) == frozenset()


# ---------------------------------------------------------------------------
# Read versus write
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "request_type",
    [RequestType.ACTION, RequestType.AUTOMATION, RequestType.MEMORY_UPDATE],
)
def test_side_effecting_types_are_writes(request_type: RequestType) -> None:
    assert Intent(request_types=(request_type,)).is_write() is True


@pytest.mark.parametrize(
    "request_type",
    [
        RequestType.CONVERSATION,
        RequestType.INFORMATION,
        RequestType.MEMORY_RETRIEVAL,
        RequestType.NAVIGATION,
    ],
)
def test_read_only_types_are_not_writes(request_type: RequestType) -> None:
    assert Intent(request_types=(request_type,)).is_write() is False


def test_a_mixed_request_containing_a_write_is_a_write() -> None:
    """An irreversible action must never hide inside a larger plan (v0.6 §52)."""
    intent = Intent(request_types=(RequestType.INFORMATION, RequestType.ACTION))

    assert intent.is_write() is True
