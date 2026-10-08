"""The Closed Memory Loop against PostgreSQL: save -> index -> recall.

Everything below the model and the embedding provider is real: the Brain is
built exactly as a conversation turn builds it (``ConversationService._build_brain``
with an embedding gateway), the tool port commits the memory, the post-commit
follow-up indexes it under the owner's session, and a later memory question
recalls it through ``BrainMemoryPort`` -> ``MemoryRetrieval`` -> pgvector,
fenced as untrusted context in the model request.

Stand-ins: the model gateway (scripted extraction and reply) and the embedding
provider (a keyword embedder, so "tea" and a question about drinks land near
each other and far from "coffee"). No external API is called. The real
provider is exercised by the opt-in ``test_memory_loop_live.py``.

Uses the disposable database from ``TEST_DATABASE_URL`` with the same harness
as the other ``*_db.py`` modules; every test creates its own users.
"""

from __future__ import annotations

import asyncio
import copy
import math
import os
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.brain.events import BrainEvent, EventType, response_completed, response_started
from app.brain.events import text_delta as text_delta_event
from app.brain.intent import ExecutionContext
from app.brain.orchestrator import BrainOrchestrator
from app.brain.states import BrainState
from app.common.config import Settings
from app.common.database import Database
from app.conversation.service import ConversationService, _SessionScopedToolPort
from app.embedding_gateway.contracts import (
    Embedding,
    EmbeddingBatch,
    EmbeddingCapabilities,
    EmbeddingUnavailableReason,
)
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryNotFoundError
from app.memory.indexing import MemoryIndexer, wait_for_background_indexing
from app.memory.repository import Memory, MemoryCategory, MemoryRepository
from app.memory.service import MemoryService
from app.model_gateway.contracts import ModelRequest
from app.permissions.capabilities import Capability
from app.security.injection import FENCE_OPEN
from pydantic import SecretStr

from tests.test_first_tool_db import _user
from tests.test_memory_write_pipeline_db import memories_of, statuses, text
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed memory loop tests skipped",
)

DIMS = 1536
SAVE_TEXT = "Jegyezd meg, hogy szeretem a teát."
TEA = "szeretem a teát"
COFFEE = "nem szeretem a kávét"
QUESTION = "Mit szeretek inni?"

SAVE_DOCUMENT: dict[str, Any] = {
    "request_types": ["MEMORY_UPDATE"],
    "confidence": "HIGH",
    "memory": {"title": TEA, "summary": None, "category": "PREFERENCE"},
}
RECALL_DOCUMENT: dict[str, Any] = {"request_types": ["MEMORY_RETRIEVAL"], "confidence": "HIGH"}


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
def _axis_vector(weights: dict[int, float]) -> tuple[float, ...]:
    raw = [0.0] * DIMS
    for axis, weight in weights.items():
        raw[axis] = weight
    raw[DIMS - 1] = 0.05  # keep every vector non-zero
    norm = math.sqrt(sum(v * v for v in raw))
    return tuple(v / norm for v in raw)


class TopicAdapter:
    """Keyword embedder: tea-ish text near axis 0, coffee-ish near axis 1.

    Deterministic and provider-free. A question about drinks leans towards
    tea so ranking has something to decide; everything else lands elsewhere.
    """

    provider_id = "topic"
    is_configured = True

    def __init__(self, *, fail_with: EmbeddingUnavailableError | None = None) -> None:
        self.fail_with = fail_with
        self.embedded: list[str] = []

    def capabilities(self) -> EmbeddingCapabilities:
        return EmbeddingCapabilities(provider_id="topic", model_id="topic", dimensions=DIMS)

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        if self.fail_with is not None:
            raise self.fail_with
        self.embedded.extend(texts)
        return EmbeddingBatch(
            embeddings=tuple(Embedding(values=self._vector(t), model_id="topic") for t in texts),
            model_id="topic",
        )

    async def health(self) -> bool:
        return True

    @staticmethod
    def _vector(text: str) -> tuple[float, ...]:
        lowered = text.lower()
        if "teá" in lowered or "tea" in lowered:
            return _axis_vector({0: 1.0})
        if "káv" in lowered or "coffee" in lowered:
            return _axis_vector({1: 1.0})
        if "inni" in lowered or "drink" in lowered:
            return _axis_vector({0: 0.8, 1: 0.4})
        return _axis_vector({2: 1.0})


def embedding_gateway(adapter: TopicAdapter | None = None) -> EmbeddingGateway:
    return EmbeddingGateway(adapter or TopicAdapter(), dimensions=DIMS)


class ScriptedModelGateway:
    """Scripted extraction documents, captured reply requests, scripted reply."""

    def __init__(self, *documents: dict[str, Any]) -> None:
        self.documents = list(documents)
        self.reply_requests: list[ModelRequest] = []

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]:
        if not self.documents:
            raise AssertionError("no scripted extraction left")
        return copy.deepcopy(self.documents.pop(0))

    async def stream_events(
        self, request: ModelRequest, trace_id: str, *, response_mode: str = "TEXT"
    ) -> AsyncIterator[BrainEvent]:
        self.reply_requests.append(request)
        yield response_started(trace_id, response_mode=response_mode)
        yield text_delta_event(trace_id, "Teát szeretsz inni.")
        yield response_completed(trace_id, state="COMPLETE")


def brain(
    database: Database, model: ScriptedModelGateway, embeddings: EmbeddingGateway, user_id: UUID
) -> BrainOrchestrator:
    """The orchestrator a real turn gets for ``user_id``, with recall wired."""
    service = ConversationService(database, model, embeddings)  # type: ignore[arg-type]
    orchestrator = service._build_brain(user_id, [])
    assert isinstance(orchestrator._ports.tools, _SessionScopedToolPort)
    return orchestrator


def context(user_id: UUID) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=user_id)


async def save_through_conversation(
    database: Database, embeddings: EmbeddingGateway, user_id: UUID
) -> None:
    """One explicit save turn. Returns before background indexing has run."""
    model = ScriptedModelGateway(SAVE_DOCUMENT)
    result = await brain(database, model, embeddings, user_id).handle(SAVE_TEXT, context(user_id))
    assert result.final_state is BrainState.COMPLETE
    assert text(result.events) == f"Saved: {TEA}"
    assert statuses(result.events) == ["started", "completed"]
    assert model.reply_requests == []  # no model call for the deterministic reply


async def the_only_memory(database: Database, user_id: UUID) -> Memory:
    [memory] = await memories_of(database, user_id)
    return memory


async def recall_through_conversation(
    database: Database, embeddings: EmbeddingGateway, user_id: UUID
) -> tuple[list[BrainEvent], ScriptedModelGateway]:
    model = ScriptedModelGateway(RECALL_DOCUMENT)
    orchestrator = brain(database, model, embeddings, user_id)
    events = [e async for e in orchestrator.stream(QUESTION, context(user_id))]
    return events, model


def fenced_memories_in(model: ScriptedModelGateway) -> str:
    """The system prompt of the reply request: where recalled memories go."""
    [request] = model.reply_requests
    return request.system or ""


async def is_indexed(database: Database, user_id: UUID, memory_id: UUID) -> bool:
    async with database.authenticated_session(user_id) as session:
        return (await MemoryRepository(session).get(memory_id)).is_indexed


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------
async def test_a_saved_memory_is_indexed_after_the_turn_commits(database: Database) -> None:
    user_id = await _user(database)
    adapter = TopicAdapter()
    embeddings = embedding_gateway(adapter)

    await save_through_conversation(database, embeddings, user_id)
    assert adapter.embedded == []  # the reply did not wait for the provider
    await wait_for_background_indexing()

    memory = await the_only_memory(database, user_id)
    assert memory.is_indexed is True
    assert adapter.embedded == [TEA]
    async with database.authenticated_session(user_id) as session:
        width = await session.fetchval(
            "select vector_dims(embedding) from memories where id = $1", memory.id
        )
    assert width == DIMS


async def test_a_memory_question_recalls_the_saved_memory_fenced(database: Database) -> None:
    user_id = await _user(database)
    embeddings = embedding_gateway()
    await save_through_conversation(database, embeddings, user_id)
    await wait_for_background_indexing()

    events, model = await recall_through_conversation(database, embeddings, user_id)

    assert [e.type for e in events][-1] is EventType.RESPONSE_COMPLETED
    prompt = fenced_memories_in(model)
    assert TEA in prompt
    assert f"{FENCE_OPEN} source=MEMORY" in prompt


async def test_handle_gathers_the_same_recall(database: Database) -> None:
    user_id = await _user(database)
    embeddings = embedding_gateway()
    await save_through_conversation(database, embeddings, user_id)
    await wait_for_background_indexing()

    model = ScriptedModelGateway(RECALL_DOCUMENT)
    result = await brain(database, model, embeddings, user_id).handle(QUESTION, context(user_id))

    assert result.information is not None
    assert any(TEA in item for item in result.information.memories)


async def test_recall_ranks_the_relevant_memory_first(database: Database) -> None:
    user_id = await _user(database)
    embeddings = embedding_gateway()
    async with database.authenticated_session(user_id) as session:
        await MemoryService(session).save(category=MemoryCategory.PREFERENCE, title=COFFEE)
    model = ScriptedModelGateway(SAVE_DOCUMENT)
    await brain(database, model, embeddings, user_id).handle(SAVE_TEXT, context(user_id))
    await wait_for_background_indexing()
    # The coffee memory was saved outside a turn, so it waits for the drain.
    async with database.authenticated_session(user_id) as session:
        result = await MemoryIndexer(session, embeddings).index_pending()
    assert result.remaining == 0

    _events, model = await recall_through_conversation(database, embeddings, user_id)

    prompt = fenced_memories_in(model)
    assert prompt.index(TEA) < prompt.index(COFFEE)


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------
async def test_another_user_cannot_recall_it(database: Database) -> None:
    owner = await _user(database)
    other = await _user(database)
    embeddings = embedding_gateway()
    await save_through_conversation(database, embeddings, owner)
    await wait_for_background_indexing()

    events, model = await recall_through_conversation(database, embeddings, other)

    assert [e.type for e in events][-1] is EventType.RESPONSE_COMPLETED
    assert TEA not in fenced_memories_in(model)
    assert await memories_of(database, other) == []


async def test_another_user_cannot_index_it_either(database: Database) -> None:
    owner = await _user(database)
    other = await _user(database)
    embeddings = embedding_gateway()
    await save_through_conversation(database, embeddings, owner)
    await wait_for_background_indexing()
    memory = await the_only_memory(database, owner)

    async with database.authenticated_session(other) as session:
        with pytest.raises(MemoryNotFoundError):
            await MemoryIndexer(session, embeddings).index_memory(memory.id)
        drained = await MemoryIndexer(session, embeddings).index_pending()
    assert drained.indexed == 0


async def test_recall_without_the_permission_never_reaches_retrieval(database: Database) -> None:
    user_id = await _user(database, memory=False)
    adapter = TopicAdapter()
    model = ScriptedModelGateway(RECALL_DOCUMENT)

    result = await brain(database, model, embedding_gateway(adapter), user_id).handle(
        QUESTION, context(user_id)
    )

    assert result.missing_permissions == frozenset({Capability.LONG_TERM_MEMORY})
    assert adapter.embedded == []


# ---------------------------------------------------------------------------
# Provider failure: saved, pending, drainable
# ---------------------------------------------------------------------------
async def test_a_provider_failure_keeps_the_memory_and_leaves_it_pending(
    database: Database,
) -> None:
    user_id = await _user(database)
    outage = TopicAdapter(
        fail_with=EmbeddingUnavailableError.of(
            EmbeddingUnavailableReason.QUOTA_EXHAUSTED,
            "Provider returned HTTP 429 (insufficient_quota).",
            retryable=False,
        )
    )

    await save_through_conversation(database, embedding_gateway(outage), user_id)
    await wait_for_background_indexing()

    # Saved and reported, but not indexed -- and still there to index later.
    memory = await the_only_memory(database, user_id)
    assert memory.title == TEA
    assert memory.is_indexed is False
    async with database.authenticated_session(user_id) as session:
        pending = await session.fetchval(
            "select count(*) from memories where embedding is null and deleted_at is null"
        )
    assert pending == 1

    # The backlog drain with a working provider finishes the job.
    working = embedding_gateway()
    async with database.authenticated_session(user_id) as session:
        drained = await MemoryIndexer(session, working).index_pending()
    assert (drained.indexed, drained.failed, drained.remaining) == (1, 0, 0)
    assert await is_indexed(database, user_id, memory.id) is True

    _events, model = await recall_through_conversation(database, working, user_id)
    assert TEA in fenced_memories_in(model)


async def test_an_unindexed_memory_is_not_recalled_but_the_turn_still_answers(
    database: Database,
) -> None:
    user_id = await _user(database)
    outage = TopicAdapter(
        fail_with=EmbeddingUnavailableError.of(
            EmbeddingUnavailableReason.PROVIDER_ERROR, "Provider returned HTTP 503.", retryable=True
        )
    )
    await save_through_conversation(database, embedding_gateway(outage), user_id)
    await wait_for_background_indexing()

    # The provider is still down when the question comes: the recall-time
    # catch-up (CML.2, D7) cannot index it either, and the turn still answers.
    # With a working provider that question would catch up and recall it --
    # proven in test_memory_catch_up_db.
    events, model = await recall_through_conversation(database, embedding_gateway(outage), user_id)

    assert [e.type for e in events][-1] is EventType.RESPONSE_COMPLETED
    assert TEA not in fenced_memories_in(model)
    memory = await the_only_memory(database, user_id)
    assert await is_indexed(database, user_id, memory.id) is False
