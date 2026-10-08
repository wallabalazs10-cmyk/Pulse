"""The Closed Memory Loop against the REAL embedding provider. Opt-in only.

Skipped unless all of these hold:

* ``PULSE_LIVE_EMBEDDING_TEST=1`` -- the explicit opt-in; never set in CI;
* ``TEST_DATABASE_URL`` -- the disposable local database the other ``*_db.py``
  modules use (never the Supabase project);
* ``services/pulse_api/.env`` configures a usable embedding provider.

The credential is read by ``Settings`` from ``.env`` and handed to the
production gateway. It is never read, printed, asserted on or compared here.
Each run makes a handful of real embedding requests (three short texts).

What it proves that the fake-embedder loop cannot: with real vectors, a
Hungarian question about drinks recalls the Hungarian tea memory ahead of an
unrelated memory -- save -> post-commit index -> semantic recall, end to end.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from app.brain.events import EventType
from app.common.config import Settings
from app.common.database import Database
from app.embedding_gateway.gateway import EmbeddingGateway, build_embedding_gateway
from app.memory.indexing import MemoryIndexer, wait_for_background_indexing
from app.memory.repository import MemoryCategory
from app.memory.retrieval import MemoryRetrieval
from app.memory.service import MemoryService
from pydantic import SecretStr

from tests.test_first_tool_db import _user
from tests.test_memory_loop_db import (
    QUESTION,
    TEA,
    fenced_memories_in,
    is_indexed,
    recall_through_conversation,
    save_through_conversation,
)
from tests.test_memory_write_pipeline_db import memories_of
from tests.test_rls_policies import _apply_migrations

SERVICE_ROOT = Path(__file__).resolve().parents[1]
TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()
OPTED_IN = os.environ.get("PULSE_LIVE_EMBEDDING_TEST", "").strip() == "1"
DECOY = "a bátyám Pécsen lakik"

pytestmark = pytest.mark.skipif(
    not (OPTED_IN and TEST_DSN),
    reason="live embedding test needs PULSE_LIVE_EMBEDDING_TEST=1 and TEST_DATABASE_URL",
)


@pytest.fixture(scope="module", autouse=True)
def migrated_schema() -> Iterator[None]:
    asyncio.run(_apply_migrations())
    yield


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    # The database settings deliberately do not read .env: the disposable DSN
    # is the only one this module may touch.
    db = Database(Settings(_env_file=None, database_url=SecretStr(TEST_DSN)))
    await db.connect(min_size=1, max_size=5)
    try:
        yield db
    finally:
        await db.disconnect()


@pytest.fixture
def embeddings() -> EmbeddingGateway:
    """The production gateway, configured from .env exactly as the app is."""
    gateway = build_embedding_gateway(Settings(_env_file=str(SERVICE_ROOT / ".env")))
    status = gateway.status()
    if not status.usable:
        reason = status.unavailability.reason.value if status.unavailability else "unknown"
        pytest.skip(f"embedding provider not usable: {reason}")
    return gateway


async def test_a_real_embedding_closes_the_loop(
    database: Database, embeddings: EmbeddingGateway
) -> None:
    user_id = await _user(database)

    # A decoy the question should not prefer; indexed by the backlog drain.
    async with database.authenticated_session(user_id) as session:
        decoy = await MemoryService(session).save(category=MemoryCategory.PERSONAL, title=DECOY)

    # The explicit save through the conversation path, indexed post-commit.
    await save_through_conversation(database, embeddings, user_id)
    await wait_for_background_indexing()
    tea_memory = next(m for m in await memories_of(database, user_id) if m.title == TEA)
    assert tea_memory.is_indexed is True

    async with database.authenticated_session(user_id) as session:
        drained = await MemoryIndexer(session, embeddings).index_pending()
    assert drained.remaining == 0
    assert await is_indexed(database, user_id, decoy.id) is True

    # Direct retrieval: the tea memory ranks first for a question about drinks.
    async with database.authenticated_session(user_id) as session:
        result = await MemoryRetrieval(session, embeddings).search(QUESTION, limit=2)
    assert next(m.title for m in result.memories) == TEA

    # And through the Brain: the same memory reaches the model, fenced, first.
    events, model = await recall_through_conversation(database, embeddings, user_id)
    assert [e.type for e in events][-1] is EventType.RESPONSE_COMPLETED
    prompt = fenced_memories_in(model)
    assert TEA in prompt
    assert DECOY not in prompt or prompt.index(TEA) < prompt.index(DECOY)
