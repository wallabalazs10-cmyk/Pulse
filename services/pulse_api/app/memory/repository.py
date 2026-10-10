"""Memory persistence.

TASK 11's repository layer: the data access primitives the later memory tasks
build on. **No retrieval, no ranking, no similarity** — TASK 13 owns those.
Nothing here reads the vector; the embedding column is written only to *clear*
it — when a delete purges the content, and when an edit changes the title or
summary the vector was built from (CML.1, ADR 0004 addendum). A cleared vector
is the same pending state a fresh save has, and the same post-commit indexing
rebuilds it.

Every operation runs through :class:`AuthenticatedSession`, so row level
security is the ownership boundary. No query trusts a client-supplied identity:
``user_id`` always comes from the session.

Two behaviours worth stating up front, because they are the ones the acceptance
criterion turns on:

**Every edit appends a revision.** Nothing is silently overwritten, so "why does
Pulse think this?" always has an answer (Smart Memory v0.3 §16). The revision
and the update are one transaction — a memory whose history disagrees with it is
not a state this system can be in.

**Deletion purges content and keeps a tombstone.** The row survives so peers can
converge (TASK 26); the title, summary, tags and embedding do not. The database
enforces the purge with a constraint rather than trusting this code to remember.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.common.database import AuthenticatedSession
from app.memory.errors import MemoryNotFoundError

MAX_TITLE_LENGTH = 200
MAX_SUMMARY_LENGTH = 4_000
MAX_TAGS = 32


class MemoryCategory(StrEnum):
    """Matches ``memories_category_valid``."""

    PERSONAL = "PERSONAL"
    PREFERENCE = "PREFERENCE"
    RELATIONSHIP = "RELATIONSHIP"
    TASK = "TASK"
    HEALTH = "HEALTH"
    WORK = "WORK"
    LOCATION = "LOCATION"
    OTHER = "OTHER"


class MemorySource(StrEnum):
    EXPLICIT = "EXPLICIT"
    AUTOMATIC = "AUTOMATIC"
    IMPORTED = "IMPORTED"


class MemoryConfidence(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class ConfirmationState(StrEnum):
    UNCONFIRMED = "UNCONFIRMED"
    CONFIRMED = "CONFIRMED"
    SUPERSEDED = "SUPERSEDED"


class ChangedBy(StrEnum):
    USER = "USER"
    SYSTEM = "SYSTEM"
    IMPORT = "IMPORT"


@dataclass(frozen=True, slots=True)
class Memory:
    """A stored memory.

    The vector itself is deliberately absent. ``is_indexed`` reports whether
    one exists; the values are never loaded, so no caller can read or write a
    vector outside the Embedding Gateway.
    """

    id: UUID
    category: MemoryCategory
    title: str | None
    summary: str | None
    source_type: MemorySource
    tags: tuple[str, ...]
    importance: int
    confidence: MemoryConfidence
    confirmation_state: ConfirmationState
    device_origin: UUID | None
    expires_at: datetime | None
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    revision: int
    is_indexed: bool = False
    """Whether a semantic vector exists. Populated by TASK 13, not here."""

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None


@dataclass(frozen=True, slots=True)
class MemoryRevision:
    """One recorded change."""

    id: UUID
    memory_id: UUID
    revision: int
    payload: dict[str, Any]
    changed_at: datetime
    changed_by: ChangedBy


#: The vector itself is never selected. ``embedding is not null`` reports
#: whether a memory has been indexed without loading 1536 floats into the
#: process or letting a caller read them -- TASK 12 must distinguish memory
#: content from embedding state, and this is that distinction.
_COLUMNS = (
    "id, category, title, summary, source_type, tags, importance, confidence, "
    "confirmation_state, device_origin, expires_at, deleted_at, created_at, "
    "updated_at, revision, (embedding is not null) as is_indexed"
)


class MemoryRepository:
    """Memory persistence for one authenticated user."""

    __slots__ = ("_session",)

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    async def create(
        self,
        *,
        category: MemoryCategory,
        title: str,
        summary: str | None = None,
        source_type: MemorySource = MemorySource.EXPLICIT,
        tags: tuple[str, ...] = (),
        importance: int = 50,
        confidence: MemoryConfidence = MemoryConfidence.MEDIUM,
        confirmation_state: ConfirmationState = ConfirmationState.UNCONFIRMED,
        device_origin: UUID | None = None,
        expires_at: datetime | None = None,
        memory_id: UUID | None = None,
    ) -> Memory:
        """Store a memory and its first revision.

        ``memory_id`` may be supplied by the caller, which makes the write
        idempotent under replay: the primary key rejects a duplicate rather
        than producing a second memory.
        """
        clean_title = _validate_title(title)
        clean_summary = _validate_summary(summary)
        clean_tags = _validate_tags(tags)
        _validate_importance(importance)

        row = await self._session.fetchrow(
            f"""
            insert into memories (
              {"id, " if memory_id else ""}user_id, category, title, summary,
              source_type, tags, importance, confidence, confirmation_state,
              device_origin, expires_at
            ) values (
              {"$12, " if memory_id else ""}$1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11
            )
            returning {_COLUMNS}
            """,  # noqa: S608 - the interpolation is a literal chosen by a flag
            self._session.user_id,
            category.value,
            clean_title,
            clean_summary,
            source_type.value,
            list(clean_tags),
            importance,
            confidence.value,
            confirmation_state.value,
            device_origin,
            expires_at,
            *([memory_id] if memory_id else []),
        )
        if row is None:  # pragma: no cover - insert..returning always yields
            raise RuntimeError("Memory insert returned no row.")

        memory = _to_memory(row)
        await self._append_revision(memory, ChangedBy.USER)
        return memory

    async def update(
        self,
        memory_id: UUID,
        *,
        title: str | None = None,
        summary: str | None = None,
        category: MemoryCategory | None = None,
        tags: tuple[str, ...] | None = None,
        importance: int | None = None,
        confidence: MemoryConfidence | None = None,
        confirmation_state: ConfirmationState | None = None,
        expires_at: datetime | None = None,
        changed_by: ChangedBy = ChangedBy.USER,
    ) -> Memory:
        """Apply an edit and append a revision.

        Both happen in the caller's transaction, so a memory whose history
        disagrees with it is not reachable.

        A deleted memory cannot be edited: resurrecting a tombstone would
        undo a deletion the user asked for and, worse, might do so on one
        device while another still shows it gone.

        A change to the title or the summary clears the embedding in the same
        statement: the vector was computed from that text, so keeping it would
        let recall rank the memory by words the user has replaced. The returned
        row then reports ``is_indexed=False`` truthfully, and the caller
        re-indexes after the commit exactly as it does after a save. Edits to
        category, tags, importance or expiry leave the vector alone.
        """
        current = await self.get(memory_id)
        if current.is_deleted:
            raise MemoryNotFoundError("Memory not found.")
        text_changed = (title is not None and title != current.title) or (
            summary is not None and summary != current.summary
        )

        if title is not None:
            _validate_title(title)
        if summary is not None:
            _validate_summary(summary)
        if tags is not None:
            _validate_tags(tags)
        if importance is not None:
            _validate_importance(importance)

        row = await self._session.fetchrow(
            f"""
            update memories set
              title = coalesce($2, title),
              summary = coalesce($3, summary),
              category = coalesce($4, category),
              tags = coalesce($5, tags),
              importance = coalesce($6, importance),
              confidence = coalesce($7, confidence),
              confirmation_state = coalesce($8, confirmation_state),
              expires_at = coalesce($9, expires_at),
              embedding = case when $11 then null else embedding end,
              revision = revision + 1
            where id = $1 and user_id = $10 and deleted_at is null
            returning {_COLUMNS}
            """,  # noqa: S608 - _COLUMNS is a module constant
            memory_id,
            title,
            summary,
            category.value if category else None,
            list(tags) if tags is not None else None,
            importance,
            confidence.value if confidence else None,
            confirmation_state.value if confirmation_state else None,
            expires_at,
            self._session.user_id,
            text_changed,
        )
        if row is None:
            raise MemoryNotFoundError("Memory not found.")

        memory = _to_memory(row)
        await self._append_revision(memory, changed_by)
        return memory

    async def delete(self, memory_id: UUID) -> Memory:
        """Purge the content and leave a tombstone.

        The content is destroyed here, not merely hidden. What survives is the
        fact that a memory existed and was deleted, which is what lets other
        devices converge on the deletion instead of resurrecting the row.

        Revisions go with it: they hold the memory's content, so leaving them
        would defeat the purge entirely.
        """
        await self.get(memory_id)

        await self._session.execute(
            "delete from memory_revisions where memory_id = $1 and user_id = $2",
            memory_id,
            self._session.user_id,
        )

        row = await self._session.fetchrow(
            f"""
            update memories set
              title = null,
              summary = null,
              tags = '{{}}',
              embedding = null,
              deleted_at = now(),
              revision = revision + 1
            where id = $1 and user_id = $2
            returning {_COLUMNS}
            """,  # noqa: S608 - _COLUMNS is a module constant
            memory_id,
            self._session.user_id,
        )
        if row is None:
            raise MemoryNotFoundError("Memory not found.")
        return _to_memory(row)

    async def purge(self, memory_id: UUID) -> None:
        """Remove the tombstone as well.

        Separate from :meth:`delete` because the two answer different
        questions. Deleting stops the memory being used and lets peers
        converge; purging removes the trace, which is only correct once
        convergence no longer matters -- account deletion, or a retention
        sweep. TASK 26 decides when that is.
        """
        result = await self._session.execute(
            "delete from memories where id = $1 and user_id = $2",
            memory_id,
            self._session.user_id,
        )
        if result.strip().endswith("0"):
            raise MemoryNotFoundError("Memory not found.")

    # ------------------------------------------------------------------
    # Reads
    #
    # Listing by recency and category only. Semantic search is TASK 13.
    # ------------------------------------------------------------------
    async def get(self, memory_id: UUID, *, include_deleted: bool = True) -> Memory:
        """Fetch one memory.

        Raises when it does not exist *or* belongs to someone else. RLS makes
        those the same query result and they must stay the same answer.
        """
        row = await self._session.fetchrow(
            f"select {_COLUMNS} from memories where id = $1",  # noqa: S608
            memory_id,
        )
        if row is None:
            raise MemoryNotFoundError("Memory not found.")
        memory = _to_memory(row)
        if memory.is_deleted and not include_deleted:
            raise MemoryNotFoundError("Memory not found.")
        return memory

    async def list_memories(
        self,
        *,
        category: MemoryCategory | None = None,
        include_deleted: bool = False,
        include_imported: bool = False,
        limit: int = 100,
    ) -> list[Memory]:
        """List memories, newest first. Tombstones excluded by default.

        **Imported memories are excluded by default** (M14). A document the
        person asked Pulse to remember is stored as many ``IMPORTED`` pieces; in
        the list of things Pulse knows *about them* those pieces would drown the
        few that matter. Callers that must reach every row -- deleting all of a
        person's data -- say so with ``include_imported=True``.
        """
        rows = await self._session.fetch(
            f"""
            select {_COLUMNS} from memories
            where ($1::text is null or category = $1)
              and ($2 or deleted_at is null)
              and ($4 or source_type <> $5)
            order by created_at desc
            limit $3
            """,  # noqa: S608 - _COLUMNS is a module constant
            category.value if category else None,
            include_deleted,
            min(max(limit, 1), 500),
            include_imported,
            MemorySource.IMPORTED.value,
        )
        return [_to_memory(row) for row in rows]

    async def count(self, *, include_deleted: bool = False) -> int:
        value = await self._session.fetchval(
            "select count(*) from memories where ($1 or deleted_at is null)",
            include_deleted,
        )
        return int(value or 0)

    async def list_revisions(self, memory_id: UUID) -> list[MemoryRevision]:
        """History for one memory, newest first."""
        await self.get(memory_id)
        rows = await self._session.fetch(
            "select id, memory_id, revision, payload_json, changed_at, changed_by "
            "from memory_revisions where memory_id = $1 order by revision desc",
            memory_id,
        )
        return [_to_revision(row) for row in rows]

    # ------------------------------------------------------------------
    async def _append_revision(self, memory: Memory, changed_by: ChangedBy) -> None:
        """Record the memory as it now stands.

        ``on conflict do nothing`` keeps a retried write from failing on the
        uniqueness constraint: recording the same revision twice is a no-op,
        not an error.
        """
        await self._session.execute(
            "insert into memory_revisions "
            "(user_id, memory_id, revision, payload_json, changed_by) "
            "values ($1, $2, $3, $4::jsonb, $5) "
            "on conflict (memory_id, revision) do nothing",
            self._session.user_id,
            memory.id,
            memory.revision,
            json.dumps(_revision_payload(memory)),
            changed_by.value,
        )


# ---------------------------------------------------------------------------
def _revision_payload(memory: Memory) -> dict[str, Any]:
    """The snapshot stored in a revision.

    Only fields a user would recognise as *their* memory. No embedding: a
    vector is derived data, it would bloat every revision, and it tells a
    reader nothing about what changed.
    """
    return {
        "category": memory.category.value,
        "title": memory.title,
        "summary": memory.summary,
        "tags": list(memory.tags),
        "importance": memory.importance,
        "confidence": memory.confidence.value,
        "confirmation_state": memory.confirmation_state.value,
        "expires_at": memory.expires_at.isoformat() if memory.expires_at else None,
    }


def _validate_title(title: str) -> str:
    text = title.strip()
    if not text:
        raise ValueError("A memory needs a title.")
    if len(text) > MAX_TITLE_LENGTH:
        raise ValueError("Memory title is too long.")
    return text


def _validate_summary(summary: str | None) -> str | None:
    if summary is None:
        return None
    text = summary.strip()
    if not text:
        return None
    if len(text) > MAX_SUMMARY_LENGTH:
        raise ValueError("Memory summary is too long.")
    return text


def _validate_tags(tags: tuple[str, ...]) -> tuple[str, ...]:
    cleaned = tuple(dict.fromkeys(tag.strip().lower() for tag in tags if tag.strip()))
    if len(cleaned) > MAX_TAGS:
        raise ValueError("Too many tags.")
    if any(len(tag) > 64 for tag in cleaned):
        raise ValueError("A tag is too long.")
    return cleaned


def _validate_importance(importance: int) -> None:
    if not 0 <= importance <= 100:
        raise ValueError("Importance must be between 0 and 100.")


def _to_memory(row: object) -> Memory:
    m = dict(row)  # type: ignore[call-overload]
    return Memory(
        id=m["id"],
        category=MemoryCategory(m["category"]),
        title=m["title"],
        summary=m["summary"],
        source_type=MemorySource(m["source_type"]),
        tags=tuple(m["tags"] or ()),
        importance=int(m["importance"]),
        confidence=MemoryConfidence(m["confidence"]),
        confirmation_state=ConfirmationState(m["confirmation_state"]),
        device_origin=m["device_origin"],
        expires_at=m["expires_at"],
        deleted_at=m["deleted_at"],
        created_at=m["created_at"],
        updated_at=m["updated_at"],
        revision=int(m["revision"]),
        is_indexed=bool(m.get("is_indexed", False)),
    )


def _to_revision(row: object) -> MemoryRevision:
    r = dict(row)  # type: ignore[call-overload]
    payload = r["payload_json"]
    return MemoryRevision(
        id=r["id"],
        memory_id=r["memory_id"],
        revision=int(r["revision"]),
        payload=json.loads(payload) if isinstance(payload, str) else dict(payload),
        changed_at=r["changed_at"],
        changed_by=ChangedBy(r["changed_by"]),
    )


__all__ = [
    "ChangedBy",
    "ConfirmationState",
    "Memory",
    "MemoryCategory",
    "MemoryConfidence",
    "MemoryRepository",
    "MemoryRevision",
    "MemorySource",
]
