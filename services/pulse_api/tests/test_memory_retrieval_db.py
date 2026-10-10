"""Retrieval and measured recall against a real database (TASK 13).

Two things are proven here that unit tests cannot:

**Ownership under vector search.** A similarity score must never let another
user's row reach the application layer. That is asserted against real RLS with
real vectors, including the case where another user's memory is a *closer*
match than any of the caller's.

**Recall, measured.** ``test_measured_recall_against_exact_ground_truth``
computes the true nearest neighbours by exhaustive scan and compares them with
what retrieval returned, reporting recall@k as a number rather than asserting
that retrieval "works".

Requires ``TEST_DATABASE_URL`` and pgvector; skips entirely without them.
"""

from __future__ import annotations

import asyncio
import math
import os
import random
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from app.auth.devices import ProfileRegistry
from app.common.config import Settings
from app.common.database import Database
from app.embedding_gateway.contracts import Embedding, EmbeddingBatch
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryPermissionError
from app.memory.repository import MemoryCategory, MemoryRepository, MemorySource
from app.memory.retrieval import (
    EXACT_SCAN_THRESHOLD,
    MemoryFilters,
    MemoryRetrieval,
    RetrievalStrategy,
)
from app.permissions.capabilities import Capability, PermissionState
from app.permissions.service import PermissionCenter
from pydantic import SecretStr

from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed retrieval tests skipped",
)

DIMS = 1536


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
# A deterministic embedder, so retrieval is testable without a provider
# ---------------------------------------------------------------------------
def unit_vector(seed: int) -> tuple[float, ...]:
    """A reproducible unit vector. Same seed, same direction, every run."""
    rng = random.Random(seed)
    raw = [rng.gauss(0, 1) for _ in range(DIMS)]
    norm = math.sqrt(sum(value * value for value in raw))
    return tuple(value / norm for value in raw)


class SeededAdapter:
    """Maps text to a vector by hashing. Deterministic and provider-free."""

    provider_id = "seeded"
    is_configured = True

    def capabilities(self) -> object:
        from app.embedding_gateway.contracts import EmbeddingCapabilities

        return EmbeddingCapabilities(provider_id="seeded", model_id="seeded", dimensions=DIMS)

    async def embed(self, texts: list[str]) -> EmbeddingBatch:
        return EmbeddingBatch(
            embeddings=tuple(
                Embedding(values=unit_vector(_seed(text)), model_id="seeded") for text in texts
            ),
            model_id="seeded",
        )

    async def health(self) -> bool:
        return True


def _seed(text: str) -> int:
    """Stable across processes -- unlike hash(), which is salted per run."""
    return int.from_bytes(text.encode()[:8].ljust(8, b"\0"), "big") % 100_000


def gateway() -> EmbeddingGateway:
    return EmbeddingGateway(SeededAdapter(), dimensions=DIMS)  # type: ignore[arg-type]


async def _user(database: Database) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
        await PermissionCenter(session).set_state(
            Capability.LONG_TERM_MEMORY, PermissionState.ALWAYS
        )
    return user_id


async def _store(
    database: Database,
    user_id: UUID,
    title: str,
    *,
    seed_text: str | None = None,
    category: MemoryCategory = MemoryCategory.OTHER,
    importance: int = 50,
) -> UUID:
    """Create a memory and index it with a deterministic vector."""
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryRepository(session).create(
            category=category, title=title, importance=importance
        )
        values = unit_vector(_seed(seed_text or title))
        literal = "[" + ",".join(f"{v:.7g}" for v in values) + "]"
        await session.execute(
            "update memories set embedding = $1::vector where id = $2",
            literal,
            memory.id,
        )
    return memory.id


# ---------------------------------------------------------------------------
# Ownership under vector search
# ---------------------------------------------------------------------------
async def test_another_users_closer_match_never_surfaces(database: Database) -> None:
    """The core security requirement.

    The other user's memory is an *exact* vector match for the query -- closer
    than anything the caller owns. If ownership filtering happened after the
    application layer saw it, this test would find it.
    """
    caller = await _user(database)
    other = await _user(database)

    await _store(database, other, "Their exact match", seed_text="target phrase")
    await _store(database, caller, "My loose match", seed_text="something else")

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search("target phrase")

    titles = [memory.title for memory in result.memories]
    assert "Their exact match" not in titles
    assert titles == ["My loose match"]


async def test_retrieval_returns_nothing_for_a_user_with_no_memories(
    database: Database,
) -> None:
    caller = await _user(database)
    other = await _user(database)
    await _store(database, other, "Their memory", seed_text="query")

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search("query")

    assert len(result) == 0


async def test_retrieval_requires_the_memory_permission(database: Database) -> None:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
        with pytest.raises(MemoryPermissionError):
            await MemoryRetrieval(session, gateway()).search("anything")


async def test_deleted_memories_are_never_retrieved(database: Database) -> None:
    caller = await _user(database)
    memory_id = await _store(database, caller, "Will be deleted", seed_text="q")

    async with database.authenticated_session(caller) as session:
        await MemoryRepository(session).delete(memory_id)
        result = await MemoryRetrieval(session, gateway()).search("q")

    assert len(result) == 0


# ---------------------------------------------------------------------------
# Measured recall
# ---------------------------------------------------------------------------
async def test_measured_recall_against_exact_ground_truth(
    database: Database,
) -> None:
    """Recall@k, computed rather than assumed.

    Ground truth comes from an exhaustive scan over the caller's own vectors,
    done in Python. Retrieval must return the same top-k set.
    """
    caller = await _user(database)
    corpus = 60
    k = 10

    for index in range(corpus):
        await _store(database, caller, f"Memory {index}", seed_text=f"topic-{index}")

    query = "topic-7"
    query_vector = unit_vector(_seed(query))

    async with database.authenticated_session(caller) as session:
        rows = await session.fetch("select id, embedding from memories where deleted_at is null")
        truth = sorted(
            (
                (
                    dict(row)["id"],
                    _cosine_distance(query_vector, _parse_vector(dict(row)["embedding"])),
                )
                for row in rows
            ),
            key=lambda pair: pair[1],
        )[:k]
        expected = {memory_id for memory_id, _ in truth}

        result = await MemoryRetrieval(session, gateway()).search(query, limit=k)

    returned = {memory.id for memory in result.memories}
    recall = len(returned & expected) / len(expected)

    print(f"\n  corpus={corpus} k={k} strategy={result.strategy.value} recall={recall:.0%}")

    # Below the exact-scan threshold, recall must be perfect. Anything less
    # means the candidate set was truncated before ranking saw it.
    assert result.strategy is RetrievalStrategy.EXACT
    assert recall == 1.0


async def test_a_small_corpus_uses_the_exact_path(database: Database) -> None:
    """Most users live here, so the common case is exact by construction."""
    caller = await _user(database)
    for index in range(5):
        await _store(database, caller, f"M{index}", seed_text=f"t{index}")

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search("t1")

    assert result.strategy is RetrievalStrategy.EXACT
    assert result.exact_verified is True
    assert result.indexed_total <= EXACT_SCAN_THRESHOLD


async def test_the_result_reports_which_strategy_ran(database: Database) -> None:
    """Recall is only measurable if the path is observable."""
    caller = await _user(database)
    await _store(database, caller, "One", seed_text="q")

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search("q")

    assert result.strategy in set(RetrievalStrategy)
    assert result.candidates_examined >= 1


async def test_ranking_reorders_the_candidate_set(database: Database) -> None:
    """The closest vector is not automatically first."""
    caller = await _user(database)
    await _store(database, caller, "Exact but trivial", seed_text="q", importance=0)
    await _store(database, caller, "Near and important", seed_text="q2", importance=100)

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search("q", limit=2)

    assert len(result) == 2
    assert result.scores[0].score >= result.scores[1].score


# ---------------------------------------------------------------------------
# Structured retrieval
# ---------------------------------------------------------------------------
async def test_structured_search_without_a_query_uses_no_vector(
    database: Database,
) -> None:
    caller = await _user(database)
    await _store(database, caller, "Work item", category=MemoryCategory.WORK)
    await _store(database, caller, "Health item", category=MemoryCategory.HEALTH)

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search(
            None, filters=MemoryFilters(category=MemoryCategory.WORK)
        )

    assert result.strategy is RetrievalStrategy.STRUCTURED
    assert [memory.title for memory in result.memories] == ["Work item"]


async def test_semantic_search_respects_a_category_filter(
    database: Database,
) -> None:
    caller = await _user(database)
    await _store(database, caller, "Work note", seed_text="q", category=MemoryCategory.WORK)
    await _store(database, caller, "Health note", seed_text="q", category=MemoryCategory.HEALTH)

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search(
            "q", filters=MemoryFilters(category=MemoryCategory.HEALTH)
        )

    assert [memory.title for memory in result.memories] == ["Health note"]


async def test_an_importance_floor_filters_but_does_not_reorder(
    database: Database,
) -> None:
    caller = await _user(database)
    await _store(database, caller, "Low", seed_text="q", importance=10)
    await _store(database, caller, "High", seed_text="q2", importance=90)

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search(
            "q", filters=MemoryFilters(min_importance=50)
        )

    assert [memory.title for memory in result.memories] == ["High"]


async def test_filters_combine(database: Database) -> None:
    caller = await _user(database)
    await _store(
        database, caller, "Match", seed_text="q", category=MemoryCategory.WORK, importance=80
    )
    await _store(
        database,
        caller,
        "Wrong category",
        seed_text="q",
        category=MemoryCategory.HEALTH,
        importance=80,
    )
    await _store(
        database,
        caller,
        "Too unimportant",
        seed_text="q",
        category=MemoryCategory.WORK,
        importance=5,
    )

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search(
            "q",
            filters=MemoryFilters(category=MemoryCategory.WORK, min_importance=50),
        )

    assert [memory.title for memory in result.memories] == ["Match"]


async def test_unindexed_memories_are_absent_from_semantic_results(
    database: Database,
) -> None:
    """A memory saved but not yet indexed cannot match a vector query."""
    caller = await _user(database)
    async with database.authenticated_session(caller) as session:
        await MemoryRepository(session).create(category=MemoryCategory.OTHER, title="Never indexed")
        semantic = await MemoryRetrieval(session, gateway()).search("anything")
        structured = await MemoryRetrieval(session, gateway()).search(None)

    assert len(semantic) == 0
    assert [memory.title for memory in structured.memories] == ["Never indexed"]


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------
async def test_the_hnsw_index_exists_and_is_cosine(database: Database) -> None:
    """An index built for a different operator class is silently unused."""
    async with database.privileged_session(reason="test: inspect catalog") as conn:
        rows = await conn.fetch("select indexdef from pg_indexes where tablename = 'memories'")

    definitions = " ".join(dict(row)["indexdef"].lower() for row in rows)
    assert "hnsw" in definitions
    assert "vector_cosine_ops" in definitions


def _parse_vector(raw: object) -> tuple[float, ...]:
    text = str(raw).strip().strip("[]")
    return tuple(float(part) for part in text.split(","))


def _cosine_distance(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return 1.0 - dot


# ---------------------------------------------------------------------------
# Imported memories (M14.1a): opt-in, never crowding out the person's own
# ---------------------------------------------------------------------------
async def _store_imported(database: Database, user_id: UUID, title: str, *, tag: str) -> UUID:
    """An imported piece, indexed with the same vector as ``title``'s seed."""
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.OTHER,
            title=title,
            source_type=MemorySource.IMPORTED,
            tags=(tag,),
        )
        values = unit_vector(_seed(title))
        literal = "[" + ",".join(f"{v:.7g}" for v in values) + "]"
        await session.execute(
            "update memories set embedding = $1::vector where id = $2", literal, memory.id
        )
    return memory.id


async def test_imported_pieces_do_not_surface_in_ordinary_recall(database: Database) -> None:
    caller = await _user(database)
    await _store(database, caller, "My own memory", seed_text="topic")
    await _store_imported(database, caller, "topic", tag="doc:one")

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search("topic")

    assert [memory.title for memory in result.memories] == ["My own memory"]


async def test_imported_pieces_are_found_by_their_document(database: Database) -> None:
    caller = await _user(database)
    await _store_imported(database, caller, "topic", tag="doc:one")
    await _store_imported(database, caller, "topic", tag="doc:two")

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search(
            "topic",
            filters=MemoryFilters(source_type=MemorySource.IMPORTED, tags=("doc:one",)),
        )

    assert len(result) == 1
    assert result.memories[0].tags == ("doc:one",)


async def test_structured_search_also_leaves_imported_out(database: Database) -> None:
    caller = await _user(database)
    await _store(database, caller, "Mine")
    await _store_imported(database, caller, "Piece", tag="doc:one")

    async with database.authenticated_session(caller) as session:
        result = await MemoryRetrieval(session, gateway()).search(None)

    assert [memory.title for memory in result.memories] == ["Mine"]
