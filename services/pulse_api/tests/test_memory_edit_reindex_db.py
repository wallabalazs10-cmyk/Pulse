"""CML.1 on PostgreSQL -- an edit clears the vector atomically and the loop rebuilds it.

Requires ``TEST_DATABASE_URL`` (a disposable local database); skipped otherwise.
Reuses the Closed Memory Loop harness: the keyword ``TopicAdapter`` (tea near
axis 0, coffee near axis 1, everything else elsewhere), the owner-session
helpers and the Brain recall path from ``test_memory_loop_db``.

What is proven:

* editing the title clears the embedding in the edit's own transaction, bumps
  the revision, appends a revision row, and the row is then absent from
  semantic search until ``index_after_commit`` rebuilds it -- after which
  recall (direct and through the Brain) reflects the new text, not the old;
* an importance-only edit keeps the stored vector byte for byte;
* another user can neither edit nor re-index the memory;
* a provider failure after an edit leaves the memory pending, with its new
  text, and the drain finishes the job;
* the invalidation is transactional: a rolled-back edit keeps the old vector.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID

import pytest
from pydantic import SecretStr

from app.common.config import Settings
from app.common.database import Database
from app.embedding_gateway.contracts import EmbeddingUnavailableReason
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryNotFoundError
from app.memory.indexing import IndexOutcome, MemoryIndexer, index_after_commit
from app.memory.repository import Memory, MemoryCategory, MemoryRepository
from app.memory.retrieval import MemoryRetrieval
from app.memory.service import MemoryService
from tests.test_first_tool_db import _user
from tests.test_memory_loop_db import (
    COFFEE,
    TEA,
    TopicAdapter,
    embedding_gateway,
    fenced_memories_in,
    is_indexed,
    recall_through_conversation,
)
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed edit re-index tests skipped",
)

DECOY = "a bátyám Pécsen lakik"  # lands on the "everything else" axis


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


async def saved_and_indexed(
    db: Database, embeddings: EmbeddingGateway, user_id: UUID
) -> tuple[Memory, Memory]:
    """A tea memory and a decoy, both saved by the user and indexed."""
    async with db.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await service.save(category=MemoryCategory.PREFERENCE, title=TEA)
        decoy = await service.save(category=MemoryCategory.RELATIONSHIP, title=DECOY)
    for saved in (memory, decoy):
        assert await index_after_commit(db, embeddings, user_id, saved.id) is IndexOutcome.INDEXED
    return memory, decoy


async def edit_title(db: Database, user_id: UUID, memory_id: UUID, title: str) -> Memory:
    async with db.authenticated_session(user_id) as session:
        return await MemoryService(session).edit(memory_id, title=title)


async def first_semantic_hit(
    db: Database, embeddings: EmbeddingGateway, user_id: UUID, query: str
) -> Memory | None:
    async with db.authenticated_session(user_id) as session:
        result = await MemoryRetrieval(session, embeddings).search(query, limit=5)
    return result.memories[0] if result.memories else None


async def semantic_ids(
    db: Database, embeddings: EmbeddingGateway, user_id: UUID, query: str
) -> set[UUID]:
    async with db.authenticated_session(user_id) as session:
        result = await MemoryRetrieval(session, embeddings).search(query, limit=5)
    return {m.id for m in result.memories}


async def stored_vector_text(db: Database, user_id: UUID, memory_id: UUID) -> str | None:
    """The vector as PostgreSQL prints it; ``None`` when there is none."""
    async with db.authenticated_session(user_id) as session:
        value = await session.fetchval(
            "select embedding::text from memories where id = $1 and user_id = $2",
            memory_id,
            user_id,
        )
    return None if value is None else str(value)


async def revision_count(db: Database, user_id: UUID, memory_id: UUID) -> int:
    async with db.authenticated_session(user_id) as session:
        return len(await MemoryRepository(session).list_revisions(memory_id))


# ---------------------------------------------------------------------------
# The edit path
# ---------------------------------------------------------------------------
async def test_a_title_edit_clears_the_vector_and_reindexing_makes_recall_follow_the_new_text(
    database: Database,
) -> None:
    user_id = await _user(database)
    embeddings = embedding_gateway()
    memory, decoy = await saved_and_indexed(database, embeddings, user_id)
    revisions_before = await revision_count(database, user_id, memory.id)

    # Before the edit the tea memory is what a tea question finds.
    hit = await first_semantic_hit(database, embeddings, user_id, "tea")
    assert hit is not None and hit.id == memory.id

    edited = await edit_title(database, user_id, memory.id, COFFEE)

    # Cleared in the same statement as the edit: the returned row already says so.
    assert edited.title == COFFEE
    assert edited.is_indexed is False
    assert edited.revision == memory.revision + 1
    assert await is_indexed(database, user_id, memory.id) is False
    assert await revision_count(database, user_id, memory.id) == revisions_before + 1
    # No stale vector can mislead: an unindexed row is simply absent from semantic search.
    assert memory.id not in await semantic_ids(database, embeddings, user_id, "tea")

    # The same post-commit step the save path uses rebuilds it under the owner.
    outcome = await index_after_commit(database, embeddings, user_id, memory.id)
    assert outcome is IndexOutcome.INDEXED
    assert await is_indexed(database, user_id, memory.id) is True

    # Direct recall follows the new text ...
    hit = await first_semantic_hit(database, embeddings, user_id, "kávé")
    assert hit is not None and hit.id == memory.id and hit.title == COFFEE
    assert decoy.id != hit.id
    # ... and so does the Brain: a drinks question now surfaces the coffee memory.
    _events, model = await recall_through_conversation(database, embeddings, user_id)
    prompt = fenced_memories_in(model)
    assert COFFEE in prompt
    assert TEA not in prompt


async def test_an_importance_only_edit_keeps_the_stored_vector(database: Database) -> None:
    user_id = await _user(database)
    embeddings = embedding_gateway()
    memory, _ = await saved_and_indexed(database, embeddings, user_id)
    before = await stored_vector_text(database, user_id, memory.id)
    assert before is not None

    async with database.authenticated_session(user_id) as session:
        edited = await MemoryService(session).edit(memory.id, importance=90)

    assert edited.importance == 90
    assert edited.is_indexed is True
    assert edited.revision == memory.revision + 1  # still an edit, still a revision
    assert await stored_vector_text(database, user_id, memory.id) == before


async def test_re_sending_the_same_title_keeps_the_stored_vector(database: Database) -> None:
    user_id = await _user(database)
    embeddings = embedding_gateway()
    memory, _ = await saved_and_indexed(database, embeddings, user_id)
    before = await stored_vector_text(database, user_id, memory.id)

    edited = await edit_title(database, user_id, memory.id, TEA)

    assert edited.is_indexed is True
    assert await stored_vector_text(database, user_id, memory.id) == before


async def test_another_user_can_neither_edit_nor_reindex_it(database: Database) -> None:
    owner = await _user(database)
    other = await _user(database)
    embeddings = embedding_gateway()
    memory, _ = await saved_and_indexed(database, embeddings, owner)
    before = await stored_vector_text(database, owner, memory.id)

    with pytest.raises(MemoryNotFoundError):
        await edit_title(database, other, memory.id, COFFEE)
    assert await index_after_commit(database, embeddings, other, memory.id) is IndexOutcome.SKIPPED

    async with database.authenticated_session(owner) as session:
        untouched = await MemoryRepository(session).get(memory.id)
    assert untouched.title == TEA
    assert untouched.revision == memory.revision
    assert await stored_vector_text(database, owner, memory.id) == before


async def test_a_provider_failure_after_an_edit_leaves_it_pending_and_drainable(
    database: Database,
) -> None:
    user_id = await _user(database)
    working = embedding_gateway()
    memory, _ = await saved_and_indexed(database, working, user_id)
    outage = embedding_gateway(
        TopicAdapter(
            fail_with=EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.RATE_LIMITED,
                "Provider returned HTTP 429 (rate_limit_exceeded).",
                retryable=True,
            )
        )
    )

    edited = await edit_title(database, user_id, memory.id, COFFEE)
    assert edited.is_indexed is False
    assert await index_after_commit(database, outage, user_id, memory.id) is IndexOutcome.FAILED

    # Edited and reported, not indexed -- and exactly what the drain looks for.
    async with database.authenticated_session(user_id) as session:
        current = await MemoryRepository(session).get(memory.id)
    assert current.title == COFFEE
    assert current.is_indexed is False
    async with database.authenticated_session(user_id) as session:
        drained = await MemoryIndexer(session, working).index_pending()
    assert (drained.indexed, drained.failed, drained.remaining) == (1, 0, 0)

    hit = await first_semantic_hit(database, working, user_id, "kávé")
    assert hit is not None and hit.id == memory.id and hit.title == COFFEE


async def test_the_invalidation_rolls_back_with_the_edit(database: Database) -> None:
    user_id = await _user(database)
    embeddings = embedding_gateway()
    memory, _ = await saved_and_indexed(database, embeddings, user_id)
    before = await stored_vector_text(database, user_id, memory.id)

    class Abort(Exception):
        pass

    with pytest.raises(Abort):
        async with database.authenticated_session(user_id) as session:
            edited = await MemoryService(session).edit(memory.id, title=COFFEE)
            assert edited.is_indexed is False  # inside the transaction ...
            raise Abort  # ... which never commits

    async with database.authenticated_session(user_id) as session:
        current = await MemoryRepository(session).get(memory.id)
    assert current.title == TEA
    assert current.revision == memory.revision
    assert current.is_indexed is True
    assert await stored_vector_text(database, user_id, memory.id) == before
