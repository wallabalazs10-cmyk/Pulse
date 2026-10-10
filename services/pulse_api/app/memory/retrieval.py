"""Memory retrieval.

Semantic and structured search, ranked by relevance, importance and freshness.

---

## The recall problem this module exists to solve

An HNSW index finds approximate nearest neighbours **globally**. Row level
security then filters those neighbours down to the caller's own rows. Put those
two together naively and the failure is:

    HNSW returns k global neighbours
        -> RLS drops everyone else's
        -> far fewer than k of the user's own remain
        -> Pulse looks like it forgot something it plainly has

The failure is silent. Nothing errors; the query simply returns three rows
instead of ten, and the user experiences an assistant with holes in its memory.

Three mechanisms address it, in order of preference:

**1. Exact scan for small corpora.** Below ``EXACT_SCAN_THRESHOLD`` rows the
index is not worth using: a sequential scan over a few thousand vectors is fast
and gives *perfect* recall. Most users will live here for a long time, so the
common case is exact by construction rather than by tuning.

**2. Iterative index scans.** Above the threshold, pgvector 0.8's
``hnsw.iterative_scan`` keeps walking the index until enough rows survive the
filter, instead of stopping at the first k and letting RLS decimate them. This
is the mechanism designed for exactly this situation.

**3. Exact fallback on under-delivery.** If the approximate path still returns
fewer results than asked for while the user demonstrably has more indexed
memories, the query is redone exactly. This is the safety net that makes the
failure mode *impossible* rather than merely unlikely -- and it is measurable,
which is why the retrieval result reports which strategy ran.

---

## Ownership

Every query runs through :class:`AuthenticatedSession` under RLS, and every
statement *also* carries an explicit ``user_id`` predicate. The redundancy is
deliberate: it means a vector match belonging to another user cannot reach the
application layer even if a policy were misconfigured. No service-role access
is used anywhere in retrieval.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

from app.common.database import AuthenticatedSession
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryPermissionError
from app.memory.ranking import (
    MatchConfidence,
    RankingSignals,
    ScoredMemory,
    rank,
    score_confidence,
)
from app.memory.repository import (
    ConfirmationState,
    Memory,
    MemoryCategory,
    MemorySource,
    _to_memory,
)
from app.permissions.capabilities import Capability
from app.permissions.service import PermissionCenter

#: Below this many indexed memories, scan exactly. Perfect recall, and fast
#: enough that the index would not earn its keep.
EXACT_SCAN_THRESHOLD: Final = 2_000

#: Candidates fetched per requested result before ranking. Ranking reorders on
#: signals the index knows nothing about, so it needs more than k to work with
#: -- otherwise an important, fresh memory ranked 12th by distance can never
#: reach the top three.
CANDIDATE_MULTIPLIER: Final = 5

#: Floor for `hnsw.ef_search`. pgvector's default of 40 is tuned for unfiltered
#: search; a filtered query needs a wider beam to survive the filter.
MIN_EF_SEARCH: Final = 100
MAX_EF_SEARCH: Final = 1_000

DEFAULT_LIMIT: Final = 10
MAX_LIMIT: Final = 100


class RetrievalStrategy(StrEnum):
    """Which path produced the results. Reported, not inferred.

    Making this observable is what turns "recall is probably fine" into
    something a test can assert and an operator can watch.
    """

    EXACT = "EXACT"
    """Sequential scan. Perfect recall."""

    INDEXED = "INDEXED"
    """HNSW with iterative scan."""

    EXACT_FALLBACK = "EXACT_FALLBACK"
    """Indexed path under-delivered; redone exactly."""

    STRUCTURED = "STRUCTURED"
    """Filters only -- no query text, so no vector involved."""


@dataclass(frozen=True, slots=True)
class MemoryFilters:
    """Structured retrieval filters (Smart Memory v0.2 §10-11).

    All are optional and all narrow. Nothing here re-ranks: filters decide what
    is eligible, ranking decides what comes first.
    """

    category: MemoryCategory | None = None
    source_type: MemorySource | None = None
    confirmation_state: ConfirmationState | None = None
    min_importance: int | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None
    tags: tuple[str, ...] = ()
    include_expired: bool = True
    """Expired memories are ranked down, not removed -- the user may be asking
    precisely about the thing that lapsed."""
    include_imported: bool = False
    """Imported memories (the pieces of a remembered document) are left out
    unless asked for. Recall about the person must not be crowded out by a
    hundred paragraphs of a contract, and the document is found on purpose --
    ``source_type=IMPORTED`` with its ``doc:<id>`` tag -- not by accident.
    Naming a ``source_type`` is already a deliberate choice, so it wins."""


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """What a search returned, and how.

    ``strategy``, ``candidates_examined`` and ``exact_verified`` exist so recall
    can be measured rather than assumed.
    """

    memories: tuple[Memory, ...]
    scores: tuple[ScoredMemory, ...]
    confidence: MatchConfidence
    strategy: RetrievalStrategy
    candidates_examined: int
    indexed_total: int
    exact_verified: bool

    def __len__(self) -> int:
        return len(self.memories)

    @property
    def best(self) -> Memory | None:
        return self.memories[0] if self.memories else None


_SELECT = (
    "id, category, title, summary, source_type, tags, importance, confidence, "
    "confirmation_state, device_origin, expires_at, deleted_at, created_at, "
    "updated_at, revision, (embedding is not null) as is_indexed"
)


class MemoryRetrieval:
    """Semantic and structured retrieval for one authenticated caller."""

    __slots__ = ("_embeddings", "_permissions", "_session")

    def __init__(self, session: AuthenticatedSession, embeddings: EmbeddingGateway) -> None:
        self._session = session
        self._embeddings = embeddings
        self._permissions = PermissionCenter(session)

    # ------------------------------------------------------------------
    async def search(
        self,
        query: str | None = None,
        *,
        filters: MemoryFilters | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> RetrievalResult:
        """Retrieve memories, semantically when a query is given.

        With no query this is structured retrieval: filters and recency, no
        vector involved. With a query the vector narrows candidates and ranking
        decides order.
        """
        await self._require_permission()

        filters = filters or MemoryFilters()
        limit = min(max(limit, 1), MAX_LIMIT)

        if not query or not query.strip():
            return await self._structured(filters, limit)

        return await self._semantic(query.strip(), filters, limit)

    # ------------------------------------------------------------------
    async def _structured(self, filters: MemoryFilters, limit: int) -> RetrievalResult:
        """Filters only. Ordered by recency, then importance."""
        where, params = self._build_filters(filters)
        rows = await self._session.fetch(
            f"""
            select {_SELECT} from memories
            where user_id = ${len(params) + 1} and deleted_at is null {where}
            order by updated_at desc, importance desc
            limit ${len(params) + 2}
            """,  # noqa: S608 - `where` is assembled from parameterised fragments
            *params,
            self._session.user_id,
            limit,
        )
        memories = tuple(_to_memory(row) for row in rows)
        return RetrievalResult(
            memories=memories,
            scores=(),
            confidence=MatchConfidence.HIGH if memories else MatchConfidence.LOW,
            strategy=RetrievalStrategy.STRUCTURED,
            candidates_examined=len(memories),
            indexed_total=0,
            exact_verified=True,
        )

    async def _semantic(self, query: str, filters: MemoryFilters, limit: int) -> RetrievalResult:
        """Semantic retrieval with the recall strategy described above."""
        embedding = await self._embeddings.embed_one(query)
        vector = _to_vector_literal(embedding.values)

        indexed_total = await self._indexed_count(filters)
        want = limit * CANDIDATE_MULTIPLIER

        if indexed_total <= EXACT_SCAN_THRESHOLD:
            rows = await self._candidates(vector, filters, want, exact=True)
            strategy = RetrievalStrategy.EXACT
            exact_verified = True
        else:
            rows = await self._candidates(vector, filters, want, exact=False)
            strategy = RetrievalStrategy.INDEXED
            exact_verified = False

            # The safety net. If the approximate path returned less than asked
            # for while the user demonstrably has more indexed memories, the
            # filter ate the neighbours -- redo it exactly rather than report a
            # short answer as complete.
            if len(rows) < min(want, indexed_total):
                rows = await self._candidates(vector, filters, want, exact=True)
                strategy = RetrievalStrategy.EXACT_FALLBACK
                exact_verified = True

        candidates = [
            RankingSignals(
                memory_id=dict(row)["id"],
                distance=float(dict(row)["distance"]),
                importance=int(dict(row)["importance"]),
                updated_at=dict(row)["updated_at"],
                confirmation_state=str(dict(row)["confirmation_state"]),
                expires_at=dict(row)["expires_at"],
            )
            for row in rows
        ]
        ranked = rank(candidates)
        confidence = score_confidence(ranked)

        by_id = {dict(row)["id"]: _to_memory(row) for row in rows}
        top = ranked[:limit]

        return RetrievalResult(
            memories=tuple(by_id[item.memory_id] for item in top),
            scores=tuple(top),
            confidence=confidence,
            strategy=strategy,
            candidates_examined=len(rows),
            indexed_total=indexed_total,
            exact_verified=exact_verified,
        )

    # ------------------------------------------------------------------
    async def _candidates(
        self,
        vector: str,
        filters: MemoryFilters,
        want: int,
        *,
        exact: bool,
    ) -> list[Any]:
        """Fetch nearest candidates, exactly or through the index."""
        if exact:
            # enable_indexscan off forces a sequential scan, which is exact by
            # definition. SET LOCAL, so it dies with the transaction.
            await self._session.execute("set local enable_indexscan = off")
            await self._session.execute("set local enable_bitmapscan = off")
        else:
            ef = min(MAX_EF_SEARCH, max(MIN_EF_SEARCH, want * 2))
            await self._session.execute(f"set local hnsw.ef_search = {int(ef)}")
            # relaxed_order: keep scanning past the first batch until enough
            # rows survive the filter. Ranking reorders afterwards anyway, so
            # the relaxed ordering costs nothing here.
            await self._session.execute("set local hnsw.iterative_scan = 'relaxed_order'")

        where, params = self._build_filters(filters)
        return await self._session.fetch(
            f"""
            select {_SELECT}, (embedding <=> ${len(params) + 1}::vector) as distance
            from memories
            where user_id = ${len(params) + 2}
              and deleted_at is null
              and embedding is not null
              {where}
            order by embedding <=> ${len(params) + 1}::vector
            limit ${len(params) + 3}
            """,  # noqa: S608 - `where` is assembled from parameterised fragments
            *params,
            vector,
            self._session.user_id,
            want,
        )

    async def _indexed_count(self, filters: MemoryFilters) -> int:
        where, params = self._build_filters(filters)
        value = await self._session.fetchval(
            f"""
            select count(*) from memories
            where user_id = ${len(params) + 1}
              and deleted_at is null
              and embedding is not null
              {where}
            """,  # noqa: S608 - `where` is assembled from parameterised fragments
            *params,
            self._session.user_id,
        )
        return int(value or 0)

    def _build_filters(self, filters: MemoryFilters) -> tuple[str, list[Any]]:
        """Assemble the structured predicates.

        Every value is a bound parameter. The only interpolation is the
        placeholder numbering, which is generated here rather than supplied.
        """
        clauses: list[str] = []
        params: list[Any] = []

        def add(fragment: str, value: Any) -> None:
            params.append(value)
            clauses.append(fragment.format(n=len(params)))

        if filters.category is not None:
            add("and category = ${n}", filters.category.value)
        if filters.source_type is not None:
            add("and source_type = ${n}", filters.source_type.value)
        elif not filters.include_imported:
            add("and source_type <> ${n}", MemorySource.IMPORTED.value)
        if filters.confirmation_state is not None:
            add("and confirmation_state = ${n}", filters.confirmation_state.value)
        if filters.min_importance is not None:
            add("and importance >= ${n}", int(filters.min_importance))
        if filters.created_after is not None:
            add("and created_at >= ${n}", filters.created_after)
        if filters.created_before is not None:
            add("and created_at <= ${n}", filters.created_before)
        if filters.tags:
            add("and tags && ${n}::text[]", list(filters.tags))
        if not filters.include_expired:
            clauses.append("and (expires_at is null or expires_at > now())")

        return " ".join(clauses), params

    async def _require_permission(self) -> None:
        decision = await self._permissions.check(Capability.LONG_TERM_MEMORY)
        if not decision.allowed:
            raise MemoryPermissionError(decision.reason, "Long-term memory is turned off.")


def _to_vector_literal(values: tuple[float, ...]) -> str:
    """Render a vector for pgvector.

    Passed as a bound parameter and cast in SQL, so this is a value rather than
    injected text. asyncpg has no native vector codec, which is why the literal
    form is built here rather than handed over as a list.
    """
    return "[" + ",".join(f"{value:.7g}" for value in values) + "]"


__all__ = [
    "CANDIDATE_MULTIPLIER",
    "EXACT_SCAN_THRESHOLD",
    "MAX_EF_SEARCH",
    "MIN_EF_SEARCH",
    "MemoryFilters",
    "MemoryRetrieval",
    "RetrievalResult",
    "RetrievalStrategy",
]
