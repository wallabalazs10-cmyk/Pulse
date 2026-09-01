"""Permission persistence against a real database (TASK 05).

Covers what only PostgreSQL can prove: that permission writes obey row level
security, that the database constraints agree with the enums, and that one user
cannot read or alter another's permissions even holding the ids.

Requires ``TEST_DATABASE_URL``; skips entirely without it.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from app.auth.devices import ProfileRegistry
from app.common.config import Settings
from app.common.database import Database
from app.permissions.capabilities import Capability, PermissionState
from app.permissions.errors import CapabilityUnavailableError
from app.permissions.service import PermissionCenter
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed permission tests skipped",
)


@pytest.fixture(scope="module", autouse=True)
def migrated_schema() -> Iterator[None]:
    asyncio.run(_apply_migrations())
    yield


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    db = Database(Settings(_env_file=None, database_url=SecretStr(TEST_DSN)))
    await db.connect(min_size=1, max_size=5)
    try:
        yield db
    finally:
        await db.disconnect()


async def _new_user(database: Database) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
    return user_id


# ---------------------------------------------------------------------------
# Fail closed against real storage
# ---------------------------------------------------------------------------
async def test_absent_permission_denies(database: Database) -> None:
    """The acceptance criterion, against the real table."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        decision = await PermissionCenter(session).check(Capability.MICROPHONE)

    assert decision.allowed is False
    assert decision.state is None


async def test_grant_then_check_allows(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        center = PermissionCenter(session)
        await center.set_state(Capability.MICROPHONE, PermissionState.ALWAYS)
        decision = await center.check(Capability.MICROPHONE)

    assert decision.allowed is True


async def test_revoke_denies_again(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        center = PermissionCenter(session)
        await center.set_state(Capability.MICROPHONE, PermissionState.ALWAYS)
        await center.revoke(Capability.MICROPHONE)
        decision = await center.check(Capability.MICROPHONE)

    assert decision.allowed is False


async def test_updating_replaces_rather_than_duplicates(database: Database) -> None:
    """The unique constraint on (user_id, capability, scope) must hold."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        center = PermissionCenter(session)
        await center.set_state(Capability.LOCATION, PermissionState.SESSION)
        await center.set_state(Capability.LOCATION, PermissionState.ALWAYS)
        count = await session.fetchval(
            "select count(*) from permissions where capability = $1",
            Capability.LOCATION.value,
        )

    assert count == 1


async def test_granted_at_is_cleared_on_denial(database: Database) -> None:
    """permissions_granted_at_consistent: a denial must not claim a grant time."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        center = PermissionCenter(session)
        granted = await center.set_state(Capability.FILES, PermissionState.ALWAYS)
        denied = await center.revoke(Capability.FILES)

    assert granted.granted_at is not None
    assert denied.granted_at is None


# ---------------------------------------------------------------------------
# Vision stays inert in storage too
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "state", [PermissionState.ALWAYS, PermissionState.SESSION]
)
async def test_unavailable_capability_cannot_be_granted(
    database: Database, state: PermissionState
) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(CapabilityUnavailableError):
            await PermissionCenter(session).set_state(Capability.CAMERA, state)


async def test_a_planted_grant_still_does_not_allow(database: Database) -> None:
    """Defence in depth: even a row written around the service is refused.

    The service rejects granting Vision, but the decision rule must refuse it
    anyway -- a bad migration or a direct write must not activate it.
    """
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        await session.execute(
            "insert into permissions (user_id, capability, scope, state, granted_at) "
            "values ($1, $2, 'GLOBAL', 'ALWAYS', now())",
            user_id,
            Capability.SCREEN_VISION.value,
        )
        decision = await PermissionCenter(session).check(Capability.SCREEN_VISION)

    assert decision.allowed is False
    assert decision.state is PermissionState.ALWAYS


# ---------------------------------------------------------------------------
# Emergency controls
# ---------------------------------------------------------------------------
async def test_pause_all_stops_every_granted_capability(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        center = PermissionCenter(session)
        await center.set_state(Capability.MICROPHONE, PermissionState.ALWAYS)
        await center.set_state(Capability.LOCATION, PermissionState.SESSION)
        await center.set_state(Capability.FILES, PermissionState.DENIED)

        paused = await center.pause_all()

        assert paused == 2
        assert (await center.check(Capability.MICROPHONE)).allowed is False
        assert (await center.check(Capability.LOCATION)).allowed is False


async def test_resume_restores_to_the_weaker_state(database: Database) -> None:
    """ALWAYS comes back as SESSION: under-granting is the safe direction."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        center = PermissionCenter(session)
        await center.set_state(Capability.MICROPHONE, PermissionState.ALWAYS)
        await center.pause_all()
        await center.resume_all()

        assert await center.get_state(Capability.MICROPHONE) is PermissionState.SESSION


async def test_session_grants_expire_on_new_session(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        center = PermissionCenter(session)
        await center.set_state(Capability.MICROPHONE, PermissionState.SESSION)
        await center.set_state(Capability.LOCATION, PermissionState.ALWAYS)

        expired = await center.expire_session_grants()

        assert expired == 1
        assert (await center.check(Capability.MICROPHONE)).allowed is False
        assert (await center.check(Capability.LOCATION)).allowed is True


# ---------------------------------------------------------------------------
# Cross-user isolation
# ---------------------------------------------------------------------------
async def test_user_cannot_see_another_users_permissions(database: Database) -> None:
    owner = await _new_user(database)
    other = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        await PermissionCenter(session).set_state(
            Capability.MICROPHONE, PermissionState.ALWAYS
        )

    async with database.authenticated_session(other) as session:
        center = PermissionCenter(session)
        assert await center.get_state(Capability.MICROPHONE) is None
        assert (await center.check(Capability.MICROPHONE)).allowed is False


async def test_user_cannot_grant_a_permission_to_another_user(
    database: Database,
) -> None:
    owner = await _new_user(database)
    attacker = await _new_user(database)

    async with database.authenticated_session(attacker) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into permissions (user_id, capability, scope, state, granted_at) "
                "values ($1, $2, 'GLOBAL', 'ALWAYS', now())",
                owner,
                Capability.MICROPHONE.value,
            )


async def test_pause_all_does_not_touch_other_users(database: Database) -> None:
    owner = await _new_user(database)
    other = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        await PermissionCenter(session).set_state(
            Capability.MICROPHONE, PermissionState.ALWAYS
        )

    async with database.authenticated_session(other) as session:
        assert await PermissionCenter(session).pause_all() == 0

    async with database.authenticated_session(owner) as session:
        assert (
            await PermissionCenter(session).check(Capability.MICROPHONE)
        ).allowed is True


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------
async def test_list_reports_all_ten_capabilities(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        records = await PermissionCenter(session).list_all()

    assert {record.capability for record in records} == set(Capability)
    assert all(record.state is PermissionState.DENIED for record in records)


async def test_database_rejects_an_unknown_capability(database: Database) -> None:
    """The CHECK constraint is the last line if application validation slips."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into permissions (user_id, capability, scope, state) "
                "values ($1, 'ROOT_ACCESS', 'GLOBAL', 'ALWAYS')",
                user_id,
            )
