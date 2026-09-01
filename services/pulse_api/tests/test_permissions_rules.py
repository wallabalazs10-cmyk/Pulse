"""Permission decision rule tests (TASK 05).

No database, no request, no event loop. :func:`evaluate` is pure precisely so
the security property can be tested exhaustively, and this file covers **every**
capability against **every** state plus the absent-row case -- 10 x 5 = 50
combinations, enumerated rather than sampled.

TASK 05's acceptance criterion is that protected capabilities fail closed when
permission is missing, so the denial cases matter more than the grants.
"""

from __future__ import annotations

import pytest

from app.permissions.capabilities import (
    CAPABILITY_PURPOSES,
    GRANTING_STATES,
    INERT_CAPABILITIES,
    Capability,
    DecisionReason,
    PermissionScope,
    PermissionState,
    evaluate,
    is_allowed,
    is_available,
    purpose_of,
)

AVAILABLE = [c for c in Capability if c not in INERT_CAPABILITIES]


# ---------------------------------------------------------------------------
# The exhaustive matrix
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("capability", list(Capability))
@pytest.mark.parametrize("state", [None, *list(PermissionState)])
def test_every_capability_and_state_combination(
    capability: Capability, state: PermissionState | None
) -> None:
    """Enumerates all 50 combinations and asserts the rule holds for each."""
    decision = evaluate(capability, state)

    if capability in INERT_CAPABILITIES:
        expected_allowed = False
    elif state is None:
        expected_allowed = False
    else:
        expected_allowed = state in GRANTING_STATES

    assert decision.allowed is expected_allowed
    assert decision.capability is capability
    assert decision.state == state


# ---------------------------------------------------------------------------
# Fail closed
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("capability", list(Capability))
def test_missing_permission_denies(capability: Capability) -> None:
    """The acceptance criterion: absence of a row is a denial."""
    decision = evaluate(capability, None)

    assert decision.allowed is False
    assert bool(decision) is False


@pytest.mark.parametrize("capability", AVAILABLE)
def test_missing_permission_is_distinguishable_from_refusal(
    capability: Capability,
) -> None:
    """"Never asked" and "asked and refused" both deny, but are diagnosable."""
    assert evaluate(capability, None).reason is DecisionReason.NOT_GRANTED
    assert (
        evaluate(capability, PermissionState.DENIED).reason is DecisionReason.DENIED
    )


@pytest.mark.parametrize("capability", AVAILABLE)
def test_paused_denies(capability: Capability) -> None:
    """A pause is an active stop, not a soft preference."""
    decision = evaluate(capability, PermissionState.PAUSED)

    assert decision.allowed is False
    assert decision.reason is DecisionReason.PAUSED


@pytest.mark.parametrize("capability", AVAILABLE)
@pytest.mark.parametrize("state", sorted(GRANTING_STATES))
def test_granting_states_allow(capability: Capability, state: PermissionState) -> None:
    decision = evaluate(capability, state)

    assert decision.allowed is True
    assert decision.reason is DecisionReason.GRANTED
    assert bool(decision) is True


# ---------------------------------------------------------------------------
# Vision cannot be switched on
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("capability", sorted(INERT_CAPABILITIES))
@pytest.mark.parametrize("state", list(PermissionState))
def test_inert_capabilities_refuse_every_stored_state(
    capability: Capability, state: PermissionState
) -> None:
    """Even a stored ALWAYS must not activate a capability that does not exist.

    This is the guarantee that Vision has no code path: a stray row, a bad
    migration or a malicious write cannot turn it on.
    """
    decision = evaluate(capability, state)

    assert decision.allowed is False
    assert decision.reason is DecisionReason.NOT_AVAILABLE


def test_inert_set_is_exactly_the_vision_capabilities() -> None:
    assert INERT_CAPABILITIES == {Capability.CAMERA, Capability.SCREEN_VISION}


@pytest.mark.parametrize("capability", AVAILABLE)
def test_available_capabilities_are_available(capability: Capability) -> None:
    assert is_available(capability) is True


# ---------------------------------------------------------------------------
# Schema agreement
# ---------------------------------------------------------------------------
def test_capabilities_match_the_database_constraint() -> None:
    """Drift between this enum and permissions_capability_valid is a bug.

    Read from the migration rather than restated, so the test fails when either
    side changes alone.
    """
    from pathlib import Path
    import re

    migration = (
        Path(__file__).resolve().parents[3]
        / "supabase"
        / "migrations"
        / "20260818000200_core_tables.sql"
    ).read_text(encoding="utf-8")

    block = migration.split("permissions_capability_valid")[1].split(")")[0]
    in_sql = set(re.findall(r"'([A-Z_]+)'", block))

    assert in_sql == {c.value for c in Capability}


def test_states_and_scopes_match_the_database_constraints() -> None:
    from pathlib import Path
    import re

    migration = (
        Path(__file__).resolve().parents[3]
        / "supabase"
        / "migrations"
        / "20260818000200_core_tables.sql"
    ).read_text(encoding="utf-8")

    states = set(
        re.findall(r"'([A-Z]+)'", migration.split("permissions_state_valid")[1].split(")")[0])
    )
    scopes = set(
        re.findall(r"'([A-Z]+)'", migration.split("permissions_scope_valid")[1].split(")")[0])
    )

    assert states == {s.value for s in PermissionState}
    assert scopes == {s.value for s in PermissionScope}


# ---------------------------------------------------------------------------
# Every permission is explained
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("capability", list(Capability))
def test_every_capability_has_a_purpose(capability: Capability) -> None:
    """Product Specification v0.1 §6: a permission must explain itself.

    A capability the product cannot explain is one it should not ask for.
    """
    purpose = purpose_of(capability)

    assert purpose.strip()
    assert len(purpose) > 20


@pytest.mark.parametrize("capability", sorted(INERT_CAPABILITIES))
def test_unavailable_capabilities_say_so_plainly(capability: Capability) -> None:
    assert "not available" in purpose_of(capability).lower()


def test_purposes_cover_every_capability_exactly() -> None:
    assert set(CAPABILITY_PURPOSES) == set(Capability)


# ---------------------------------------------------------------------------
# Shorthand agrees with the full evaluation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("capability", list(Capability))
@pytest.mark.parametrize("state", [None, *list(PermissionState)])
def test_is_allowed_agrees_with_evaluate(
    capability: Capability, state: PermissionState | None
) -> None:
    assert is_allowed(capability, state) is evaluate(capability, state).allowed
