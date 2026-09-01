"""Memory schema and repository against a real database (TASK 11).

The acceptance criterion is **user-owned memory isolation and deletion are
verified**, so those get the most coverage.

Requires ``TEST_DATABASE_URL``; skips entirely without it. Also requires the
``vector`` extension to be installable — on a plain PostgreSQL that means
pgvector present, which is why the CI job uses an image that has it.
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
from app.memory.errors import MemoryNotFoundError
from app.memory.repository import (
    ChangedBy,
    ConfirmationState,
    MemoryCategory,
    MemoryConfidence,
    MemoryRepository,
    MemorySource,
)
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed memory tests skipped",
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
# Schema
# ---------------------------------------------------------------------------
async def test_the_vector_extension_and_column_exist(database: Database) -> None:
    async with database.privileged_session(reason="test: inspect catalog") as conn:
        extension = await conn.fetchval(
            "select 1 from pg_extension where extname = 'vector'"
        )
        column = await conn.fetchrow(
            "select udt_name from information_schema.columns "
            "where table_name = 'memories' and column_name = 'embedding'"
        )

    assert extension == 1
    assert column is not None
    assert dict(column)["udt_name"] == "vector"


async def test_the_embedding_column_is_nullable(database: Database) -> None:
    """A memory is real before it is indexed."""
    async with database.privileged_session(reason="test: inspect catalog") as conn:
        nullable = await conn.fetchval(
            "select is_nullable from information_schema.columns "
            "where table_name = 'memories' and column_name = 'embedding'"
        )

    assert nullable == "YES"


async def test_no_vector_index_exists_yet(database: Database) -> None:
    """HNSW belongs to TASK 13, with measured recall."""
    async with database.privileged_session(reason="test: inspect catalog") as conn:
        rows = await conn.fetch(
            "select indexdef from pg_indexes where tablename = 'memories'"
        )

    definitions = " ".join(dict(row)["indexdef"].lower() for row in rows)
    assert "hnsw" not in definitions
    assert "ivfflat" not in definitions


async def test_rls_is_enabled_and_forced_on_both_tables(database: Database) -> None:
    async with database.privileged_session(reason="test: inspect catalog") as conn:
        rows = await conn.fetch(
            "select relname, relrowsecurity, relforcerowsecurity from pg_class "
            "where relname = any($1::text[])",
            ["memories", "memory_revisions"],
        )

    assert len(rows) == 2
    for row in rows:
        assert dict(row)["relrowsecurity"]
        assert dict(row)["relforcerowsecurity"]


# ---------------------------------------------------------------------------
# Ownership isolation
# ---------------------------------------------------------------------------
async def test_a_memory_belongs_to_its_creator(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        created = await repository.create(
            category=MemoryCategory.PREFERENCE, title="Likes tea"
        )

        assert (await repository.get(created.id)).title == "Likes tea"
        assert [m.id for m in await repository.list_memories()] == [created.id]


async def test_another_users_memory_is_not_found(database: Database) -> None:
    """Knowing the id must be worthless."""
    owner = await _new_user(database)
    other = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.PERSONAL, title="A secret"
        )

    async with database.authenticated_session(other) as session:
        repository = MemoryRepository(session)
        with pytest.raises(MemoryNotFoundError):
            await repository.get(memory.id)
        assert await repository.list_memories() == []


async def test_a_user_cannot_edit_another_users_memory(database: Database) -> None:
    owner = await _new_user(database)
    attacker = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.PERSONAL, title="Original"
        )

    async with database.authenticated_session(attacker) as session:
        with pytest.raises(MemoryNotFoundError):
            await MemoryRepository(session).update(memory.id, title="Hijacked")

    async with database.authenticated_session(owner) as session:
        assert (await MemoryRepository(session).get(memory.id)).title == "Original"


async def test_a_user_cannot_delete_another_users_memory(database: Database) -> None:
    owner = await _new_user(database)
    attacker = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.PERSONAL, title="Keep me"
        )

    async with database.authenticated_session(attacker) as session:
        with pytest.raises(MemoryNotFoundError):
            await MemoryRepository(session).delete(memory.id)

    async with database.authenticated_session(owner) as session:
        assert (await MemoryRepository(session).get(memory.id)).is_deleted is False


async def test_a_user_cannot_insert_a_memory_owned_by_another(
    database: Database,
) -> None:
    owner = await _new_user(database)
    attacker = await _new_user(database)

    async with database.authenticated_session(attacker) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into memories (user_id, category, title) "
                "values ($1, 'PERSONAL', 'planted')",
                owner,
            )


async def test_revisions_are_not_visible_across_users(database: Database) -> None:
    """A revision payload holds the memory's content."""
    owner = await _new_user(database)
    other = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.HEALTH, title="Private detail"
        )

    async with database.authenticated_session(other) as session:
        rows = await session.fetch(
            "select payload_json from memory_revisions where memory_id = $1", memory.id
        )
    assert rows == []


async def test_a_revision_cannot_be_attached_to_another_users_memory(
    database: Database,
) -> None:
    """A foreign key must not become an ownership bypass."""
    owner = await _new_user(database)
    attacker = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.PERSONAL, title="Theirs"
        )

    async with database.authenticated_session(attacker) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into memory_revisions "
                "(user_id, memory_id, revision, payload_json) "
                "values ($1, $2, 99, '{}'::jsonb)",
                attacker,
                memory.id,
            )


# ---------------------------------------------------------------------------
# Deletion
# ---------------------------------------------------------------------------
async def test_deletion_purges_content_and_leaves_a_tombstone(
    database: Database,
) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(
            category=MemoryCategory.WORK,
            title="Sensitive title",
            summary="Sensitive summary",
            tags=("secret",),
        )

        deleted = await repository.delete(memory.id)
        raw = await session.fetchrow(
            "select title, summary, tags, embedding, deleted_at "
            "from memories where id = $1",
            memory.id,
        )

    assert deleted.is_deleted is True
    row = dict(raw)
    assert row["title"] is None
    assert row["summary"] is None
    assert list(row["tags"]) == []
    assert row["embedding"] is None
    assert row["deleted_at"] is not None


async def test_deletion_removes_the_revision_history(database: Database) -> None:
    """Revisions hold the content; leaving them would defeat the purge."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(
            category=MemoryCategory.WORK, title="Sensitive"
        )
        await repository.update(memory.id, title="Still sensitive")

        await repository.delete(memory.id)
        remaining = await session.fetchval(
            "select count(*) from memory_revisions where memory_id = $1", memory.id
        )

    assert remaining == 0


async def test_a_deleted_memory_is_excluded_from_listings(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        keep = await repository.create(category=MemoryCategory.OTHER, title="Keep")
        drop = await repository.create(category=MemoryCategory.OTHER, title="Drop")
        await repository.delete(drop.id)

        listed = await repository.list_memories()
        with_deleted = await repository.list_memories(include_deleted=True)

    assert [m.id for m in listed] == [keep.id]
    assert len(with_deleted) == 2


async def test_a_deleted_memory_cannot_be_edited(database: Database) -> None:
    """Resurrecting a tombstone would undo a deletion the user asked for."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(
            category=MemoryCategory.OTHER, title="Gone soon"
        )
        await repository.delete(memory.id)

        with pytest.raises(MemoryNotFoundError):
            await repository.update(memory.id, title="Back again")


async def test_the_database_rejects_a_tombstone_that_kept_its_content(
    database: Database,
) -> None:
    """The purge is a constraint, not a convention this code must remember."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.OTHER, title="Content"
        )

        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "update memories set deleted_at = now() where id = $1", memory.id
            )


async def test_purge_removes_the_tombstone_entirely(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(category=MemoryCategory.OTHER, title="Temp")
        await repository.delete(memory.id)

        await repository.purge(memory.id)

        with pytest.raises(MemoryNotFoundError):
            await repository.get(memory.id)


async def test_deleting_a_profile_removes_every_memory(database: Database) -> None:
    """Complete deletion of user-owned data, through the real write path."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(category=MemoryCategory.OTHER, title="Mine")
        await repository.update(memory.id, title="Mine, edited")

    async with database.privileged_session(reason="account deletion") as conn:
        await conn.execute("delete from profiles where id = $1", user_id)
        memories = await conn.fetchval(
            "select count(*) from memories where user_id = $1", user_id
        )
        revisions = await conn.fetchval(
            "select count(*) from memory_revisions where user_id = $1", user_id
        )

    assert memories == 0
    assert revisions == 0


# ---------------------------------------------------------------------------
# Revisions
# ---------------------------------------------------------------------------
async def test_creating_a_memory_records_its_first_revision(
    database: Database,
) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(
            category=MemoryCategory.PREFERENCE, title="Tea over coffee"
        )

        revisions = await repository.list_revisions(memory.id)

    assert [r.revision for r in revisions] == [1]
    assert revisions[0].payload["title"] == "Tea over coffee"


async def test_editing_appends_rather_than_overwrites(database: Database) -> None:
    """"Why does Pulse think this?" must always have an answer."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(
            category=MemoryCategory.PREFERENCE, title="Tea"
        )
        await repository.update(memory.id, title="Green tea")
        updated = await repository.update(memory.id, title="Sencha")

        revisions = await repository.list_revisions(memory.id)

    assert updated.revision == 3
    assert [r.revision for r in revisions] == [3, 2, 1]
    assert [r.payload["title"] for r in revisions] == ["Sencha", "Green tea", "Tea"]


async def test_a_revision_payload_carries_no_embedding(database: Database) -> None:
    """Derived data would bloat history and explain nothing."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(category=MemoryCategory.OTHER, title="X")

        payload = (await repository.list_revisions(memory.id))[0].payload

    assert "embedding" not in payload


async def test_history_cannot_be_rewritten(database: Database) -> None:
    """There is no UPDATE policy on memory_revisions."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(category=MemoryCategory.OTHER, title="X")

        result = await session.execute(
            "update memory_revisions set payload_json = '{}'::jsonb "
            "where memory_id = $1",
            memory.id,
        )

    assert result.strip().endswith("0")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
async def test_an_empty_title_is_rejected(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(ValueError):
            await MemoryRepository(session).create(
                category=MemoryCategory.OTHER, title="   "
            )


async def test_importance_outside_the_range_is_rejected(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(ValueError):
            await MemoryRepository(session).create(
                category=MemoryCategory.OTHER, title="X", importance=500
            )


async def test_tags_are_normalised_and_deduplicated(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.OTHER,
            title="X",
            tags=("Tea", "tea", "  DRINKS  ", ""),
        )

    assert memory.tags == ("tea", "drinks")


async def test_the_database_rejects_an_unknown_category(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into memories (user_id, category, title) "
                "values ($1, 'NONSENSE', 'x')",
                user_id,
            )


async def test_a_supplied_memory_id_makes_the_write_idempotent(
    database: Database,
) -> None:
    user_id = await _new_user(database)
    memory_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        created = await repository.create(
            category=MemoryCategory.OTHER, title="X", memory_id=memory_id
        )

        assert created.id == memory_id
        with pytest.raises(asyncpg.PostgresError):
            await repository.create(
                category=MemoryCategory.OTHER, title="X again", memory_id=memory_id
            )


async def test_all_metadata_round_trips(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.WORK,
            title="Standup at nine",
            summary="Daily",
            source_type=MemorySource.AUTOMATIC,
            tags=("work",),
            importance=80,
            confidence=MemoryConfidence.HIGH,
            confirmation_state=ConfirmationState.CONFIRMED,
        )

    assert memory.source_type is MemorySource.AUTOMATIC
    assert memory.confidence is MemoryConfidence.HIGH
    assert memory.confirmation_state is ConfirmationState.CONFIRMED
    assert memory.importance == 80


async def test_a_system_edit_is_attributed(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = MemoryRepository(session)
        memory = await repository.create(category=MemoryCategory.OTHER, title="X")
        await repository.update(memory.id, title="Y", changed_by=ChangedBy.SYSTEM)

        revisions = await repository.list_revisions(memory.id)

    assert revisions[0].changed_by is ChangedBy.SYSTEM
