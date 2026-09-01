"""Embedding generation and storage.

TASK 12 stores what the user said; this indexes it. Keeping the two separate is
what lets a save succeed while the provider is down -- the memory is real
immediately and becomes searchable when indexing catches up.

Indexing is therefore **never** on the save path. A user who asks Pulse to
remember something should not wait on an embedding API, and should certainly
not lose the memory if that API is unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.common.database import AuthenticatedSession
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryNotFoundError

#: Embedded per call. Matches the adapter's batch ceiling; smaller than the
#: provider allows so one failure loses less work.
INDEX_BATCH_SIZE = 32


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


def _indexable_text(row: dict[str, object]) -> str:
    """What gets embedded.

    Title and summary together: the title alone is often too terse to place
    semantically, and the summary alone loses the thing the user actually named.
    """
    title = str(row.get("title") or "").strip()
    summary = str(row.get("summary") or "").strip()
    return f"{title}\n{summary}".strip() if summary else title


__all__ = ["INDEX_BATCH_SIZE", "IndexingResult", "MemoryIndexer"]
