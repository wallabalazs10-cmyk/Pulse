"""Deleting an account against a real database.

What only PostgreSQL can prove: that ``pulse_auth.delete_own_account()`` removes
the caller's profile and everything under it, leaves every other person alone,
and refuses when no one is signed in.

Requires ``TEST_DATABASE_URL``; skips entirely without it. Every migration is
applied, so this also proves ``20261129000100_delete_own_account.sql`` loads.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import asyncpg
import pytest
from app.auth.devices import ProfileRegistry
from app.common.config import Settings
from app.common.database import Database
from app.privacy.service import PrivacyService
from app.usage.limits import UsageKind, UsageLimiter
from pydantic import SecretStr

from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed account deletion tests skipped",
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


async def new_user(database: Database) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists(locale="hu")
    return user_id


async def test_deleting_the_account_removes_the_person_and_their_rows(
    database: Database,
) -> None:
    user = await new_user(database)
    other = await new_user(database)
    counter = UsageLimiter(database, Settings(_env_file=None, database_url=SecretStr(TEST_DSN)))
    await counter.consume(user, UsageKind.TURN)
    await counter.consume(other, UsageKind.TURN)

    async with database.authenticated_session(user) as session:
        await PrivacyService(session).delete_account()

    async with database.privileged_session("test: verify what was deleted") as connection:
        profiles = "select count(*) from public.profiles where id = $1"
        counts = "select count(*) from public.usage_daily where user_id = $1"
        assert await connection.fetchval(profiles, user) == 0
        assert await connection.fetchval(counts, user) == 0
        # Someone else's account and data are untouched.
        assert await connection.fetchval(profiles, other) == 1
        assert await connection.fetchval(counts, other) == 1


async def test_it_refuses_when_no_one_is_signed_in(database: Database) -> None:
    user = await new_user(database)

    async with database.privileged_session("test: no identity") as connection:
        with pytest.raises(asyncpg.PostgresError):
            await connection.execute("select pulse_auth.delete_own_account()")

    async with database.privileged_session("test: still there") as connection:
        profiles = "select count(*) from public.profiles where id = $1"
        assert await connection.fetchval(profiles, user) == 1
