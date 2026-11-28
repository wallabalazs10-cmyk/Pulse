"""The daily allowance against a real database.

What only PostgreSQL can prove: that the single statement increments atomically
and refuses at the limit even when many requests arrive together, that each
person has their own row, and that row level security keeps counters private.

Requires ``TEST_DATABASE_URL``; skips entirely without it. Every migration is
applied, so this also proves ``20261128000100_usage_daily.sql`` loads.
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
from app.usage.limits import UsageKind, UsageLimiter
from pydantic import SecretStr

from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed usage tests skipped",
)


@pytest.fixture(scope="module", autouse=True)
def migrated_schema() -> Iterator[None]:
    asyncio.run(_apply_migrations())
    yield


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    db = Database(Settings(_env_file=None, database_url=SecretStr(TEST_DSN)))
    await db.connect(min_size=1, max_size=10)
    try:
        yield db
    finally:
        await db.disconnect()


def limiter(database: Database, *, turns: int = 3, documents: int = 2) -> UsageLimiter:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr(TEST_DSN),
        usage_daily_turns=turns,
        usage_daily_documents=documents,
    )
    return UsageLimiter(database, settings)


async def new_user(database: Database) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists(locale="hu")
    return user_id


async def test_the_limit_is_allowed_then_refused(database: Database) -> None:
    user = await new_user(database)
    counter = limiter(database, turns=3)

    decisions = [await counter.consume(user, UsageKind.TURN) for _ in range(4)]

    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.used for d in decisions[:3]] == [1, 2, 3]
    assert decisions[3].retry_after_seconds >= 1


async def test_requests_arriving_together_cannot_pass_the_limit(database: Database) -> None:
    user = await new_user(database)
    counter = limiter(database, turns=5)

    decisions = await asyncio.gather(*(counter.consume(user, UsageKind.TURN) for _ in range(20)))

    assert sum(1 for d in decisions if d.allowed) == 5
    async with database.authenticated_session(user) as session:
        used = await session.fetchval("select used from usage_daily where kind = 'turn'")
    assert used == 5


async def test_each_person_and_each_kind_has_their_own_count(database: Database) -> None:
    first = await new_user(database)
    second = await new_user(database)
    counter = limiter(database, turns=1, documents=1)

    one = await counter.consume(first, UsageKind.TURN)
    again = await counter.consume(first, UsageKind.TURN)
    other_person = await counter.consume(second, UsageKind.TURN)
    other_kind = await counter.consume(first, UsageKind.DOCUMENT)

    assert (one.allowed, again.allowed) == (True, False)
    assert other_person.allowed is True
    assert other_kind.allowed is True


async def test_a_person_sees_only_their_own_counters(database: Database) -> None:
    first = await new_user(database)
    second = await new_user(database)
    await limiter(database).consume(first, UsageKind.TURN)

    async with database.authenticated_session(second) as session:
        assert await session.fetchval("select count(*) from usage_daily") == 0
    async with database.authenticated_session(first) as session:
        assert await session.fetchval("select count(*) from usage_daily") == 1


async def test_a_person_cannot_reset_their_own_allowance(database: Database) -> None:
    user = await new_user(database)
    await limiter(database).consume(user, UsageKind.TURN)

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        async with database.authenticated_session(user) as session:
            await session.execute("delete from usage_daily")


async def test_only_counts_are_stored(database: Database) -> None:
    user = await new_user(database)
    await limiter(database).consume(user, UsageKind.TURN)

    async with database.authenticated_session(user) as session:
        columns = await session.fetch(
            "select column_name from information_schema.columns "
            "where table_name = 'usage_daily' order by ordinal_position"
        )

    assert [c["column_name"] for c in columns] == ["user_id", "day", "kind", "used"]
