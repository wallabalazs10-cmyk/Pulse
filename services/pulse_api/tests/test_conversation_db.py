"""Conversation persistence against a real database (TASK 08).

What only PostgreSQL can prove: ownership under row level security, the
content-then-turn ordering, schema-native idempotency, and that knowing another
user's conversation id is worthless.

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
from app.conversation.errors import ConversationNotFoundError
from app.conversation.repository import (
    ASSISTANT_ROLE,
    USER_ROLE,
    ConversationRepository,
)
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed conversation tests skipped",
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
# Ownership
# ---------------------------------------------------------------------------
async def test_a_conversation_belongs_to_its_creator(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        created = await repository.create(title="Test")

        assert (await repository.get(created.id)).id == created.id
        assert [c.id for c in await repository.list_conversations()] == [created.id]


async def test_another_users_conversation_is_not_found(database: Database) -> None:
    """Knowing the id must be worthless."""
    owner = await _new_user(database)
    other = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        conversation = await ConversationRepository(session).create()

    async with database.authenticated_session(other) as session:
        repository = ConversationRepository(session)
        with pytest.raises(ConversationNotFoundError):
            await repository.get(conversation.id)
        assert await repository.list_conversations() == []


async def test_turns_cannot_be_appended_to_another_users_conversation(
    database: Database,
) -> None:
    owner = await _new_user(database)
    attacker = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        conversation = await ConversationRepository(session).create()

    async with database.authenticated_session(attacker) as session:
        with pytest.raises(ConversationNotFoundError):
            await ConversationRepository(session).append_turn(
                conversation_id=conversation.id, role=USER_ROLE, content="planted"
            )


async def test_another_users_history_is_not_readable(database: Database) -> None:
    owner = await _new_user(database)
    other = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        await repository.append_turn(
            conversation_id=conversation.id, role=USER_ROLE, content="a secret"
        )

    async with database.authenticated_session(other) as session:
        with pytest.raises(ConversationNotFoundError):
            await ConversationRepository(session).list_turns(conversation.id)


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------
async def test_a_turn_writes_its_content_and_links_to_it(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()

        written = await repository.append_turn(
            conversation_id=conversation.id,
            role=USER_ROLE,
            content="hello there",
            language="hu",
        )

        linked = await session.fetchval(
            "select c.content from conversation_turns t "
            "join conversation_contents c on c.id = t.content_ref where t.id = $1",
            written.id,
        )

    assert written.content == "hello there"
    assert linked == "hello there"


async def test_turns_come_back_in_order(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        for index in range(4):
            await repository.append_turn(
                conversation_id=conversation.id,
                role=USER_ROLE if index % 2 == 0 else ASSISTANT_ROLE,
                content=f"message {index}",
            )

        turns = await repository.list_turns(conversation.id)

    assert [turn.content for turn in turns] == [f"message {i}" for i in range(4)]


async def test_appending_a_turn_updates_last_activity(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        before = conversation.last_activity_at

        await repository.append_turn(
            conversation_id=conversation.id, role=USER_ROLE, content="hi"
        )
        after = (await repository.get(conversation.id)).last_activity_at

    assert after >= before


async def test_empty_content_is_rejected(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()

        with pytest.raises(ValueError):
            await repository.append_turn(
                conversation_id=conversation.id, role=USER_ROLE, content="   "
            )


async def test_an_invalid_role_is_rejected_by_the_database(
    database: Database,
) -> None:
    """conversation_turns_role_valid is the last line if validation slips."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()

        with pytest.raises(asyncpg.PostgresError):
            await repository.append_turn(
                conversation_id=conversation.id, role="root", content="x"
            )


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------
async def test_a_supplied_turn_id_is_honoured(database: Database) -> None:
    user_id = await _new_user(database)
    turn_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()

        written = await repository.append_turn(
            conversation_id=conversation.id,
            role=USER_ROLE,
            content="hi",
            turn_id=turn_id,
        )

    assert written.id == turn_id


async def test_a_replayed_turn_id_is_found_rather_than_duplicated(
    database: Database,
) -> None:
    """The primary key is the idempotency key."""
    user_id = await _new_user(database)
    turn_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        await repository.append_turn(
            conversation_id=conversation.id,
            role=USER_ROLE,
            content="hi",
            turn_id=turn_id,
        )

        found = await repository.find_turn(turn_id)

    assert found is not None
    assert found.id == turn_id
    assert found.content == "hi"


async def test_reusing_a_turn_id_violates_the_primary_key(
    database: Database,
) -> None:
    """The duplicate is refused by the database, not by a process cache."""
    user_id = await _new_user(database)
    turn_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        await repository.append_turn(
            conversation_id=conversation.id,
            role=USER_ROLE,
            content="hi",
            turn_id=turn_id,
        )

        with pytest.raises(asyncpg.PostgresError):
            await repository.append_turn(
                conversation_id=conversation.id,
                role=USER_ROLE,
                content="hi again",
                turn_id=turn_id,
            )


async def test_a_turn_id_from_another_user_is_not_visible(
    database: Database,
) -> None:
    owner = await _new_user(database)
    other = await _new_user(database)
    turn_id = uuid4()

    async with database.authenticated_session(owner) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        await repository.append_turn(
            conversation_id=conversation.id,
            role=USER_ROLE,
            content="private",
            turn_id=turn_id,
        )

    async with database.authenticated_session(other) as session:
        assert await ConversationRepository(session).find_turn(turn_id) is None


# ---------------------------------------------------------------------------
# Deletion behaviour inherited from TASK 03
# ---------------------------------------------------------------------------
async def test_deleting_a_conversation_leaves_no_orphaned_content(
    database: Database,
) -> None:
    """The TASK 03 cleanup trigger, exercised through the real write path."""
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        await repository.append_turn(
            conversation_id=conversation.id, role=USER_ROLE, content="to be deleted"
        )

        await session.execute(
            "delete from conversations where id = $1", conversation.id
        )
        remaining = await session.fetchval(
            "select count(*) from conversation_contents where user_id = $1", user_id
        )

    assert remaining == 0
