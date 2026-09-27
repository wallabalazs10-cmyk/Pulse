"""Embedding generation and storage.

TASK 12 stores what the user said; this indexes it. Keeping the two separate is
what lets a save succeed while the provider is down -- the memory is real
immediately and becomes searchable when indexing catches up.

Indexing is therefore **never** on the save path. A user who asks Pulse to
remember something should not wait on an embedding API, and should certainly
not lose the memory if that API is unavailable.

**After the commit, not inside it** (Closed Memory Loop, ADR 0004). A save's
own transaction commits first; only then does :func:`index_after_commit` open
a second, short-lived session and write the vector. A failure there leaves the
memory exactly as the save left it -- stored, ``is_indexed: false``, and picked
up by the next :meth:`MemoryIndexer.index_pending` drain. The caller decides
how to run it: a request path hands it to Starlette's ``BackgroundTasks``; the
conversation turn schedules it with :func:`schedule_index_after_commit` so the
reply is not delayed by a provider round trip.

**The backlog catches up on its own** (CML.2, ADR 0004 D6/D7). Nothing in
production calls the drain route, so a memory left pending by one failure
would otherwise stay pending. Two bounded, opportunistic catch-ups close that
gap without a scheduler: after every successful post-commit index the same
owner's remaining pending memories are drained (the provider is demonstrably
healthy at that moment), and a memory question drains a small number before
recalling (see :mod:`app.memory.brain_port`). Both run under the owner's own
session, both are bounded, and a failure in either is logged and swallowed.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from app.common.database import AuthenticatedSession, Database
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryNotFoundError
from app.telemetry.logging import log_event
from app.telemetry.metrics import MEMORY_INDEXING, MEMORY_INDEXING_LATENCY, metrics

logger = logging.getLogger("pulse-api")

#: Embedded per call. Matches the adapter's batch ceiling; smaller than the
#: provider allows so one failure loses less work.
INDEX_BATCH_SIZE = 32

#: ``outcome`` label under which a catch-up run is counted; the log event
#: ``memory.index_catch_up`` carries which trigger ran it.
CATCH_UP_OUTCOME = "CATCH_UP"


@dataclass(frozen=True, slots=True)
class IndexingResult:
    """What an indexing run did.

    ``failed`` is reported separately from ``indexed`` rather than folded into
    a success count: partial progress is normal when a provider is flaky, and
    a caller needs to know there is more to do.
    """

    indexed: int
    failed: int
    remaining: int

    @property
    def complete(self) -> bool:
        return self.remaining == 0 and self.failed == 0


class MemoryIndexer:
    """Populates ``memories.embedding`` for one authenticated caller."""

    __slots__ = ("_embeddings", "_session")

    def __init__(
        self, session: AuthenticatedSession, embeddings: EmbeddingGateway
    ) -> None:
        self._session = session
        self._embeddings = embeddings

    async def index_memory(self, memory_id: UUID) -> bool:
        """Index one memory. Returns whether a vector was stored."""
        row = await self._session.fetchrow(
            "select id, title, summary from memories "
            "where id = $1 and user_id = $2 and deleted_at is null",
            memory_id,
            self._session.user_id,
        )
        if row is None:
            raise MemoryNotFoundError("Memory not found.")

        text = _indexable_text(dict(row))
        if not text:
            return False

        embedding = await self._embeddings.embed_one(text)
        await self._store(memory_id, embedding.values)
        return True

    async def index_pending(self, *, limit: int = INDEX_BATCH_SIZE) -> IndexingResult:
        """Index memories that have no vector yet.

        Ordered oldest first so a backlog drains predictably rather than
        starving older memories behind a stream of new ones.
        """
        rows = await self._session.fetch(
            "select id, title, summary from memories "
            "where user_id = $1 and deleted_at is null and embedding is null "
            "order by created_at asc limit $2",
            self._session.user_id,
            min(max(limit, 1), INDEX_BATCH_SIZE),
        )
        if not rows:
            return IndexingResult(indexed=0, failed=0, remaining=0)

        pending = [(dict(row)["id"], _indexable_text(dict(row))) for row in rows]
        indexable = [(mid, text) for mid, text in pending if text]
        skipped = len(pending) - len(indexable)

        if not indexable:
            return IndexingResult(
                indexed=0, failed=skipped, remaining=await self._pending_count()
            )

        try:
            batch = await self._embeddings.embed([text for _, text in indexable])
        except EmbeddingUnavailableError:
            # The memories are untouched and stay pending. Losing an indexing
            # pass is recoverable; losing the memory is not.
            return IndexingResult(
                indexed=0,
                failed=len(indexable) + skipped,
                remaining=await self._pending_count(),
            )

        for (memory_id, _), embedding in zip(indexable, batch.embeddings, strict=True):
            await self._store(memory_id, embedding.values)

        return IndexingResult(
            indexed=len(indexable),
            failed=skipped,
            remaining=await self._pending_count(),
        )

    async def _store(self, memory_id: UUID, values: tuple[float, ...]) -> None:
        """Write the vector without touching content or bumping the revision.

        Indexing is not an edit. Bumping ``revision`` would put a change in the
        user's history that they did not make and that says nothing about their
        memory.
        """
        literal = "[" + ",".join(f"{value:.7g}" for value in values) + "]"
        await self._session.execute(
            "update memories set embedding = $1::vector "
            "where id = $2 and user_id = $3 and deleted_at is null",
            literal,
            memory_id,
            self._session.user_id,
        )

    async def _pending_count(self) -> int:
        value = await self._session.fetchval(
            "select count(*) from memories "
            "where user_id = $1 and deleted_at is null and embedding is null",
            self._session.user_id,
        )
        return int(value or 0)


class IndexOutcome(StrEnum):
    """What one post-commit indexing attempt did."""

    INDEXED = "INDEXED"
    """A vector was stored."""

    SKIPPED = "SKIPPED"
    """Nothing to do: no provider, no indexable text, or the memory is gone."""

    FAILED = "FAILED"
    """The provider could not embed. The memory stays stored and pending."""


async def index_after_commit(
    database: Database, embeddings: EmbeddingGateway, user_id: UUID, memory_id: UUID
) -> IndexOutcome:
    """Index one memory whose save has already committed. Never raises.

    Opens its own authenticated session, so the vector is written under the
    same row level security as the save and no transaction outlives a request.
    Every failure is logged as a structured event carrying the memory id, the
    provider's reason code and whether a retry could help -- never the memory's
    content, the provider's response or a credential -- and leaves the memory
    stored and ``is_indexed: false`` for the backlog drain.
    """
    started = time.monotonic()
    status = embeddings.status()
    if not status.usable:
        reason = status.unavailability.reason.value if status.unavailability else "unknown"
        return _finish(IndexOutcome.SKIPPED, memory_id, started, reason=reason)

    try:
        async with database.authenticated_session(user_id) as session:
            stored = await MemoryIndexer(session, embeddings).index_memory(memory_id)
    except MemoryNotFoundError:
        # Deleted between the commit and now, or never this user's. Not an error.
        return _finish(IndexOutcome.SKIPPED, memory_id, started, reason="not_found")
    except EmbeddingUnavailableError as error:
        return _finish(
            IndexOutcome.FAILED,
            memory_id,
            started,
            reason=error.unavailability.reason.value,
            retryable=error.unavailability.retryable,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        # The type reaches the log through the formatter; the message does not.
        logger.exception("Post-commit indexing failed.")
        return _finish(IndexOutcome.FAILED, memory_id, started, reason="unexpected_error")

    if not stored:
        return _finish(IndexOutcome.SKIPPED, memory_id, started, reason="no_indexable_text")
    outcome = _finish(IndexOutcome.INDEXED, memory_id, started)
    # D6: the provider just worked for this owner, so drain what they still
    # have pending. Its own session, after the vector above has committed, so
    # nothing it does can undo the success just recorded.
    await catch_up_pending(database, embeddings, user_id, limit=INDEX_BATCH_SIZE, trigger="index")
    return outcome


async def catch_up_pending(
    database: Database,
    embeddings: EmbeddingGateway,
    user_id: UUID,
    *,
    limit: int,
    trigger: str,
) -> IndexingResult | None:
    """Index up to ``limit`` of one owner's pending memories. Never raises.

    The opportunistic drain behind CML.2 (ADR 0004 D6/D7). Skipped without a
    session when the gateway is unusable. Runs in its own authenticated
    session under the owner's row level security, oldest memory first, and
    reports what it did as ``memory.index_catch_up`` -- counts and a trigger
    name only -- but says nothing when there was nothing pending. ``None``
    means the run could not happen or failed; the memories are then exactly as
    they were, still pending, and the next catch-up or the drain route owns
    them.
    """
    if not embeddings.status().usable:
        return None
    try:
        async with database.authenticated_session(user_id) as session:
            result = await MemoryIndexer(session, embeddings).index_pending(limit=limit)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Pending-memory catch-up failed; memories stay pending.")
        log_event(
            logger,
            "memory.index_catch_up",
            level=logging.WARNING,
            outcome=trigger,
            reason="unexpected_error",
        )
        return None
    _record_catch_up(result, trigger)
    return result


def _record_catch_up(result: IndexingResult, trigger: str) -> None:
    if result.indexed == 0 and result.failed == 0:
        return  # nothing was pending: not worth a line
    metrics.increment(MEMORY_INDEXING, outcome=CATCH_UP_OUTCOME)
    fields: dict[str, object] = {
        "outcome": trigger,
        "count": result.indexed,
        "state": "backlog" if result.remaining else "clear",
    }
    if result.failed:
        fields["reason"] = "embed_failed"
    level = logging.WARNING if result.failed else logging.INFO
    log_event(logger, "memory.index_catch_up", level=level, **fields)


def _finish(
    outcome: IndexOutcome,
    memory_id: UUID,
    started: float,
    *,
    reason: str | None = None,
    retryable: bool | None = None,
) -> IndexOutcome:
    duration_ms = (time.monotonic() - started) * 1000
    metrics.increment(MEMORY_INDEXING, outcome=outcome.value)
    metrics.observe(MEMORY_INDEXING_LATENCY, duration_ms, outcome=outcome.value)
    fields: dict[str, object] = {"memory_id": str(memory_id), "duration_ms": round(duration_ms, 1)}
    if reason is not None:
        fields["reason"] = reason
    if retryable is not None:
        fields["retryable"] = retryable
    level = logging.WARNING if outcome is IndexOutcome.FAILED else logging.INFO
    log_event(logger, f"memory.index_{outcome.value.lower()}", level=level, **fields)
    return outcome


#: Strong references to in-flight indexing tasks. ``asyncio`` keeps only weak
#: references to tasks, so without this a task could be collected mid-flight.
_BACKGROUND: set[asyncio.Task[IndexOutcome]] = set()


def schedule_index_after_commit(
    database: Database, embeddings: EmbeddingGateway, user_id: UUID, memory_id: UUID
) -> asyncio.Task[IndexOutcome]:
    """Run :func:`index_after_commit` in the background of the current loop.

    For callers that have already committed and must not wait -- a streamed
    reply, whose ``Saved: <title>`` would otherwise arrive one provider round
    trip late. The task is tracked so it cannot be garbage-collected, and
    :func:`wait_for_background_indexing` lets shutdown and tests drain it. A
    task cancelled at shutdown leaves the memory pending, which is the same
    state a provider failure leaves it in.
    """
    task = asyncio.create_task(
        index_after_commit(database, embeddings, user_id, memory_id),
        name=f"memory-index:{memory_id}",
    )
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return task


async def wait_for_background_indexing() -> None:
    """Wait for every scheduled indexing task to finish. Never raises."""
    while _BACKGROUND:
        await asyncio.gather(*tuple(_BACKGROUND), return_exceptions=True)


def _indexable_text(row: dict[str, object]) -> str:
    """What gets embedded.

    Title and summary together: the title alone is often too terse to place
    semantically, and the summary alone loses the thing the user actually named.
    """
    title = str(row.get("title") or "").strip()
    summary = str(row.get("summary") or "").strip()
    return f"{title}\n{summary}".strip() if summary else title


__all__ = [
    "CATCH_UP_OUTCOME",
    "INDEX_BATCH_SIZE",
    "IndexOutcome",
    "IndexingResult",
    "MemoryIndexer",
    "catch_up_pending",
    "index_after_commit",
    "schedule_index_after_commit",
    "wait_for_background_indexing",
]
