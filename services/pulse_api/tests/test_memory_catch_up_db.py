"""CML.2 on PostgreSQL -- pending memories become recallable without an operator.

Requires ``TEST_DATABASE_URL`` (a disposable local database); skipped otherwise.
Reuses the Closed Memory Loop harness (``TopicAdapter``, the Brain recall path)
from ``test_memory_loop_db``.

What is proven:

* D6 -- a memory left pending by an outage is indexed by the catch-up that
  follows a later successful post-commit index for the same owner, and recall
  then finds both; another user's pending memory is untouched;
* D6 never runs after a FAILED or SKIPPED index;
* a catch-up whose provider call fails leaves the INDEXED outcome intact and
  the backlog pending;
* D7 -- a memory question drains pending memories first and then recalls them,
  at most ``RECALL_CATCH_UP_LIMIT`` (8) per question, oldest first;
* D7 -- a failed catch-up does not break the recall that follows.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator, Sequence
from uuid import UUID

import pytest
from pydantic import SecretStr

from app.common.config import Settings
from app.common.database import Database
from app.embedding_gateway.adapter import NullEmbeddingAdapter
from app.embedding_gateway.contracts import EmbeddingBatch, EmbeddingUnavailableReason
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.brain_port import RECALL_CATCH_UP_LIMIT
from app.memory.indexing import IndexOutcome, index_after_commit
from app.memory.repository import Memory, MemoryCategory
from app.memory.service import MemoryService
from tests.test_first_tool_db import _user
from tests.test_memory_loop_db import (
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
    reason="TEST_DATABASE_URL is not set; database-backed catch-up tests skipped",
)

COFFEE_NOTE = "a kávét reggel iszom"  # coffee-ish: lands near axis 1
DECOY = "a bátyám Pécsen lakik"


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


# ---------------------------------------------------------------------------
# Stand-ins
# ---------------------------------------------------------------------------
def outage() -> EmbeddingUnavailableError:
    return EmbeddingUnavailableError.of(
        EmbeddingUnavailableReason.RATE_LIMITED,
        "Provider returned HTTP 429 (rate_limit_exceeded).",
        retryable=True,
    )


class ScriptedAdapter(TopicAdapter):
    """A TopicAdapter whose calls fail according to a script, then succeed."""

    def __init__(self, *fail: bool) -> None:
        super().__init__()
        self.script = list(fail)
        self.calls = 0

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        self.calls += 1
        if self.script and self.script.pop(0):
            raise outage()
        return await super().embed(texts)


def scripted(*fail: bool) -> tuple[EmbeddingGateway, ScriptedAdapter]:
    adapter = ScriptedAdapter(*fail)
    return embedding_gateway(adapter), adapter


async def save(db: Database, user_id: UUID, title: str) -> Memory:
    """Saved and committed, not indexed: exactly what an outage leaves behind."""
    async with db.authenticated_session(user_id) as session:
        return await MemoryService(session).save(category=MemoryCategory.PREFERENCE, title=title)


async def pending_count(db: Database, user_id: UUID) -> int:
    async with db.authenticated_session(user_id) as session:
        value = await session.fetchval(
            "select count(*) from memories where user_id = $1 "
            "and deleted_at is null and embedding is null",
            user_id,
        )
    return int(value or 0)


# ---------------------------------------------------------------------------
# D6: a successful index drains the owner's backlog
# ---------------------------------------------------------------------------
async def test_an_outage_leftover_is_drained_by_the_next_successful_index(
    database: Database,
) -> None:
    user_id = await _user(database)
    other = await _user(database)
    first = await save(database, user_id, TEA)
    theirs = await save(database, other, DECOY)

    # The outage: the save committed, the index failed, the memory is pending.
    failing, _ = scripted(True)
    assert await index_after_commit(database, failing, user_id, first.id) is IndexOutcome.FAILED
    assert await is_indexed(database, user_id, first.id) is False

    # Later, another save indexes fine -- and the leftover comes with it.
    second = await save(database, user_id, COFFEE_NOTE)
    working, adapter = scripted()
    assert await index_after_commit(database, working, user_id, second.id) is IndexOutcome.INDEXED

    assert await is_indexed(database, user_id, second.id) is True
    assert await is_indexed(database, user_id, first.id) is True  # D6
    assert await pending_count(database, user_id) == 0
    assert adapter.calls == 2  # the memory, then one batch for the backlog
    # The other user's pending memory is not this owner's to index.
    assert await is_indexed(database, other, theirs.id) is False
    assert await pending_count(database, other) == 1

    # Both are now recallable through the Brain on a memory question.
    _events, model = await recall_through_conversation(database, working, user_id)
    prompt = fenced_memories_in(model)
    assert TEA in prompt and COFFEE_NOTE in prompt
    assert DECOY not in prompt


async def test_no_catch_up_after_a_failed_or_skipped_index(database: Database) -> None:
    user_id = await _user(database)
    leftover = await save(database, user_id, TEA)
    new = await save(database, user_id, COFFEE_NOTE)

    failing, adapter = scripted(True)
    assert await index_after_commit(database, failing, user_id, new.id) is IndexOutcome.FAILED
    assert adapter.calls == 1  # no second attempt for the backlog
    assert await pending_count(database, user_id) == 2

    unusable = EmbeddingGateway(NullEmbeddingAdapter(), dimensions=1536)
    assert await index_after_commit(database, unusable, user_id, new.id) is IndexOutcome.SKIPPED
    assert await pending_count(database, user_id) == 2
    assert await is_indexed(database, user_id, leftover.id) is False


async def test_a_failing_catch_up_leaves_the_indexed_outcome_and_the_backlog(
    database: Database,
) -> None:
    user_id = await _user(database)
    leftover = await save(database, user_id, TEA)
    new = await save(database, user_id, COFFEE_NOTE)

    # First call (the memory) succeeds; second call (the backlog batch) fails.
    flaky, adapter = scripted(False, True)
    outcome = await index_after_commit(database, flaky, user_id, new.id)

    assert outcome is IndexOutcome.INDEXED
    assert adapter.calls == 2
    assert await is_indexed(database, user_id, new.id) is True
    assert await is_indexed(database, user_id, leftover.id) is False  # still pending ...
    assert await pending_count(database, user_id) == 1  # ... and still drainable


# ---------------------------------------------------------------------------
# D7: a memory question catches up first, then recalls
# ---------------------------------------------------------------------------
async def test_a_memory_question_drains_a_pending_memory_and_recalls_it(
    database: Database,
) -> None:
    user_id = await _user(database)
    leftover = await save(database, user_id, TEA)
    assert await is_indexed(database, user_id, leftover.id) is False

    working, adapter = scripted()
    _events, model = await recall_through_conversation(database, working, user_id)

    assert TEA in fenced_memories_in(model)  # recalled in the same question
    assert await is_indexed(database, user_id, leftover.id) is True
    assert adapter.calls == 2  # the catch-up batch, then the query


async def test_a_memory_question_indexes_at_most_the_cap_oldest_first(
    database: Database,
) -> None:
    user_id = await _user(database)
    backlog = [await save(database, user_id, f"memory {n:02d}") for n in range(10)]
    assert await pending_count(database, user_id) == 10

    working, adapter = scripted()
    await recall_through_conversation(database, working, user_id)

    assert RECALL_CATCH_UP_LIMIT == 8
    assert await pending_count(database, user_id) == 10 - RECALL_CATCH_UP_LIMIT
    indexed = [await is_indexed(database, user_id, m.id) for m in backlog]
    assert indexed == [True] * 8 + [False] * 2  # oldest first
    assert adapter.calls == 2  # one bounded batch, then the query


async def test_a_failed_catch_up_does_not_break_the_recall(database: Database) -> None:
    user_id = await _user(database)
    indexed_memory = await save(database, user_id, TEA)
    working, _ = scripted()
    outcome = await index_after_commit(database, working, user_id, indexed_memory.id)
    assert outcome is IndexOutcome.INDEXED
    leftover = await save(database, user_id, COFFEE_NOTE)

    # The catch-up's provider call fails; the query's succeeds.
    flaky, adapter = scripted(True, False)
    _events, model = await recall_through_conversation(database, flaky, user_id)

    prompt = fenced_memories_in(model)
    assert TEA in prompt  # what was indexed is still recalled
    assert COFFEE_NOTE not in prompt
    assert await is_indexed(database, user_id, leftover.id) is False  # pending, drainable
    assert adapter.calls == 2
