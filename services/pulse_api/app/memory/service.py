"""Explicit memory operations.

TASK 12: the user-requested operations from Blueprint §14.3 — list, edit,
delete, delete all, disable long-term memory, and explain why a memory exists.

**Search is not here.** Blueprint §14.3 lists it, but the canonical task order
gives "semantic/structured search and relevance ranking" to TASK 13. Listing
supports the filters the schema already indexes — category, deleted state — and
nothing more.

**No embeddings are generated.** TASK 12 stores what the user said; TASK 13
indexes it. The service reports whether a memory *is* indexed, which is a
different fact from its content and is why :class:`Memory` carries
``is_indexed`` rather than a vector.

**Fail-closed, twice.** The route guard refuses an unpermitted request before
the handler runs, and the service checks again. The duplication is deliberate:
the guard makes the failure declarative and early for HTTP callers, and the
service check means a non-HTTP caller — TASK 14's candidate detection, TASK 15's
context resolution — cannot reach memory by skipping a decorator.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.common.database import AuthenticatedSession
from app.memory.errors import MemoryConflictError, MemoryNotFoundError, MemoryPermissionError
from app.memory.repository import (
    ChangedBy,
    ConfirmationState,
    Memory,
    MemoryCategory,
    MemoryConfidence,
    MemoryRepository,
    MemoryRevision,
    MemorySource,
)
from app.permissions.capabilities import Capability
from app.permissions.service import PermissionCenter
from app.telemetry.validation import (
    TrustSignal,
    record_memory_stored,
    record_trust_signal,
)


@dataclass(frozen=True, slots=True)
class MemoryExplanation:
    """Why a memory exists.

    Smart Memory v0.3 §16: a user can ask why Pulse knows something, and the
    answer must distinguish an explicit save from an automatic detection or an
    import. A system that cannot answer this is asking to be trusted on faith.
    """

    memory_id: UUID
    source_type: MemorySource
    reason: str
    created_at: datetime
    first_recorded_by: ChangedBy | None
    revision_count: int
    last_changed_at: datetime | None
    last_changed_by: ChangedBy | None
    confirmation_state: ConfirmationState
    is_indexed: bool


@dataclass(frozen=True, slots=True)
class DeletionSummary:
    """Result of a bulk deletion."""

    deleted: int
    category: MemoryCategory | None = None


#: One round deletes up to this many; the loop repeats until nothing is left.
_DELETE_BATCH = 500
#: A ceiling on the loop only, so a fault cannot spin forever (500 x 200 rows).
_MAX_DELETE_ROUNDS = 200

_SOURCE_REASONS: dict[MemorySource, str] = {
    MemorySource.EXPLICIT: "You asked Pulse to remember this.",
    MemorySource.AUTOMATIC: (
        "Pulse noticed this during a conversation and your settings allowed it to be saved."
    ),
    MemorySource.IMPORTED: "This came from a source you connected to Pulse.",
}


class MemoryService:
    """User-requested memory operations for one authenticated caller."""

    __slots__ = ("_permissions", "_repository", "_session")

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session
        self._repository = MemoryRepository(session)
        self._permissions = PermissionCenter(session)

    # ------------------------------------------------------------------
    # Permission
    # ------------------------------------------------------------------
    async def _require_memory_permission(self) -> None:
        """Long-term memory must be granted before any memory is touched.

        This is what "disable long-term memory" means operationally: the
        capability is denied, and every path here refuses — reads included.
        Refusing writes only would leave the user's existing memories readable
        by a feature they just switched off.
        """
        decision = await self._permissions.check(Capability.LONG_TERM_MEMORY)
        if not decision.allowed:
            raise MemoryPermissionError(
                decision.reason,
                "Long-term memory is turned off.",
            )

    async def is_memory_enabled(self) -> bool:
        """Whether long-term memory is currently permitted."""
        return (await self._permissions.check(Capability.LONG_TERM_MEMORY)).allowed

    # ------------------------------------------------------------------
    # Create and edit
    # ------------------------------------------------------------------
    async def save(
        self,
        *,
        category: MemoryCategory,
        title: str,
        summary: str | None = None,
        tags: tuple[str, ...] = (),
        importance: int = 50,
        expires_at: datetime | None = None,
        device_origin: UUID | None = None,
        memory_id: UUID | None = None,
    ) -> Memory:
        """Save a memory the user explicitly asked Pulse to remember.

        ``source_type`` is fixed to ``EXPLICIT`` and is not a parameter. A
        caller that could label its own writes as explicit would make the
        explanation in :meth:`explain` meaningless — automatic detection
        (TASK 14) uses the repository directly with its own source type.

        Confidence is ``HIGH`` and confirmation ``CONFIRMED``: the user said it
        in so many words, which is the strongest signal available.

        **A supplied ``memory_id`` makes the save idempotent** (M8.1): if a
        memory with that id already exists for this user with the same title,
        summary and category, it is returned as it is -- no second row, no new
        revision. The same id with different content raises
        :class:`MemoryConflictError`. Get-then-create, not an upsert, so the
        repository stays a plain insert; two identical saves racing for the
        same id leave exactly one memory and the loser sees the primary key
        refuse it.
        """
        await self._require_memory_permission()

        if memory_id is not None:
            existing = await self._find_same(memory_id, category, title, summary)
            if existing is not None:
                return existing

        memory = await self._repository.create(
            category=category,
            title=title,
            summary=summary,
            source_type=MemorySource.EXPLICIT,
            tags=tags,
            importance=importance,
            confidence=MemoryConfidence.HIGH,
            confirmation_state=ConfirmationState.CONFIRMED,
            device_origin=device_origin,
            expires_at=expires_at,
            memory_id=memory_id,
        )

        # After the write, never before: an operation that failed is not
        # an operation that happened.
        record_memory_stored(source=memory.source_type.value)
        return memory

    async def _find_same(
        self, memory_id: UUID, category: MemoryCategory, title: str, summary: str | None
    ) -> Memory | None:
        """The memory already stored under ``memory_id``, if it says the same thing.

        Absent (or another user's, which row level security makes the same
        thing) -> ``None`` and the caller creates it. Present with the same
        title, summary and category -> returned. Present with anything else,
        or already deleted -> :class:`MemoryConflictError`.
        """
        try:
            existing = await self._repository.get(memory_id, include_deleted=True)
        except MemoryNotFoundError:
            return None
        same = (
            not existing.is_deleted
            and existing.category is category
            and (existing.title or "") == title.strip()
            and (existing.summary or None) == ((summary or "").strip() or None)
        )
        if not same:
            raise MemoryConflictError("A different memory already has this id.")
        return existing

    async def edit(
        self,
        memory_id: UUID,
        *,
        title: str | None = None,
        summary: str | None = None,
        category: MemoryCategory | None = None,
        tags: tuple[str, ...] | None = None,
        importance: int | None = None,
        expires_at: datetime | None = None,
    ) -> Memory:
        """Edit a memory. Appends a revision rather than overwriting.

        A user edit re-confirms the memory: if they corrected it, the corrected
        version is what they mean, and leaving it unconfirmed would let a later
        task treat a deliberately fixed memory as doubtful.
        """
        await self._require_memory_permission()

        return await self._repository.update(
            memory_id,
            title=title,
            summary=summary,
            category=category,
            tags=tags,
            importance=importance,
            confirmation_state=ConfirmationState.CONFIRMED,
            expires_at=expires_at,
            changed_by=ChangedBy.USER,
        )

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    async def get(self, memory_id: UUID) -> Memory:
        """Fetch one memory. Tombstones are not returned to a user.

        A deleted memory has no content left, so returning it would show an
        empty shell where a memory used to be — worse than saying it is gone.
        """
        await self._require_memory_permission()
        return await self._repository.get(memory_id, include_deleted=False)

    async def list_memories(
        self,
        *,
        category: MemoryCategory | None = None,
        limit: int = 100,
    ) -> list[Memory]:
        """List memories, newest first.

        Filters are limited to what the schema indexes. Free-text and semantic
        search are TASK 13.
        """
        await self._require_memory_permission()
        return await self._repository.list_memories(
            category=category, include_deleted=False, limit=limit
        )

    async def revisions(self, memory_id: UUID) -> list[MemoryRevision]:
        """Full edit history for one memory."""
        await self._require_memory_permission()
        await self._repository.get(memory_id, include_deleted=False)
        return await self._repository.list_revisions(memory_id)

    async def explain(self, memory_id: UUID) -> MemoryExplanation:
        """Explain why a memory exists (Smart Memory v0.3 §16)."""
        await self._require_memory_permission()

        memory = await self._repository.get(memory_id, include_deleted=False)
        history = await self._repository.list_revisions(memory_id)
        oldest = history[-1] if history else None
        newest = history[0] if history else None

        return MemoryExplanation(
            memory_id=memory.id,
            source_type=memory.source_type,
            reason=_SOURCE_REASONS[memory.source_type],
            created_at=memory.created_at,
            first_recorded_by=oldest.changed_by if oldest else None,
            revision_count=len(history),
            last_changed_at=newest.changed_at if newest else None,
            last_changed_by=newest.changed_by if newest else None,
            confirmation_state=memory.confirmation_state,
            is_indexed=memory.is_indexed,
        )

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------
    async def delete(self, memory_id: UUID) -> Memory:
        """Delete one memory. Content and history are purged; a tombstone stays.

        Deleting an already-deleted memory reports not-found rather than
        succeeding quietly: the caller asked to remove something that is not
        there, and saying so is more useful than a silent success.
        """
        await self._require_memory_permission()

        existing = await self._repository.get(memory_id)
        if existing.is_deleted:
            raise MemoryNotFoundError("Memory not found.")
        deleted = await self._repository.delete(memory_id)
        record_trust_signal(TrustSignal.MEMORY_DELETED)
        return deleted

    async def delete_all(self, *, category: MemoryCategory | None = None) -> DeletionSummary:
        """Delete every memory, or every memory in one category.

        Smart Memory v0.1 §6: a user may delete individual memories, entire
        categories, or all of them.

        Runs in the caller's transaction, so it either removes everything it
        reported or nothing at all. A partial bulk deletion is the worst
        possible outcome — the user believes their data is gone and some of it
        is not.
        """
        await self._require_memory_permission()

        deleted = 0
        for _ in range(_MAX_DELETE_ROUNDS):
            # Imported pieces (a remembered document) are the person's data
            # too, and there can be hundreds of them: one fixed-size batch
            # would stop short and report success. Tombstoned rows leave the
            # listing, so each round sees only what is still there.
            targets = await self._repository.list_memories(
                category=category,
                include_deleted=False,
                include_imported=True,
                limit=_DELETE_BATCH,
            )
            if not targets:
                break
            for memory in targets:
                await self._repository.delete(memory.id)
            deleted += len(targets)

        record_trust_signal(TrustSignal.ALL_MEMORIES_DELETED)
        return DeletionSummary(deleted=deleted, category=category)


__all__ = [
    "DeletionSummary",
    "MemoryExplanation",
    "MemoryService",
]
