"""Remembering a document, listing what was remembered, forgetting it (M14.1).

A remembered document is not a new kind of record. It is its text, cut into
pieces (:mod:`app.documents.chunking`), each piece stored as an ordinary
memory with ``source_type = IMPORTED`` and a ``doc:<id>`` tag. That reuses what
already holds for memories -- row level security, the permission that switches
long-term memory off, tombstone deletion that destroys the content, the
embedding pipeline -- and adds no table.

Two things keep those pieces from being mistaken for what Pulse knows *about the
person*: they are excluded from ordinary recall and from the memory list (see
``MemoryFilters.include_imported``), and they carry a low importance. They are
found on purpose, by their document.

Nothing here talks to the network. Embedding the pieces is a separate step
(:func:`index_document`) run after the transaction has committed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID, uuid4

from app.common.database import AuthenticatedSession, Database
from app.documents.chunking import CHUNK_CHARS, chunk_text
from app.documents.errors import DocumentError, DocumentErrorReason
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryNotFoundError, MemoryPermissionError
from app.memory.indexing import INDEX_BATCH_SIZE, catch_up_pending
from app.memory.repository import (
    MAX_TITLE_LENGTH,
    MemoryCategory,
    MemoryConfidence,
    MemoryRepository,
    MemorySource,
)
from app.permissions.capabilities import Capability
from app.permissions.service import PermissionCenter

#: Low on purpose: importance is a ranking weight, and a paragraph of a contract
#: is not one of the few things the person would want surfaced unasked.
DOCUMENT_IMPORTANCE: Final = 10

#: Most pieces one document may become. The extraction cap keeps real documents
#: far below this; it is the store's own ceiling, not a target.
MAX_CHUNKS: Final = 400

#: The most documents one listing reads rows for (a few hundred pieces each).
_LISTING_ROW_LIMIT: Final = 20_000

DOCUMENT_TAG_PREFIX: Final = "doc:"

_PART_SUFFIX = re.compile(r"^(?P<name>.*) \((?P<part>\d+)/(?P<total>\d+)\)$", re.DOTALL)
_WHITESPACE = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_DEFAULT_TITLE: Final = "Document"
#: Sorts after every real part number.
_NO_PART: Final = 1 << 30


def document_tag(document_id: UUID) -> str:
    return f"{DOCUMENT_TAG_PREFIX}{document_id}"


def document_id_from_tags(tags: tuple[str, ...] | list[str]) -> UUID | None:
    """The document a piece belongs to, or ``None`` if it carries no such tag."""
    for tag in tags:
        if tag.startswith(DOCUMENT_TAG_PREFIX):
            try:
                return UUID(tag[len(DOCUMENT_TAG_PREFIX) :])
            except ValueError:
                return None
    return None


def clean_title(name: str | None) -> str:
    """A file name made fit to be a title: no path, no control characters.

    The name comes from the client and is shown back to the person, so it is
    trimmed to a single line and a sensible length rather than trusted.
    """
    text = _CONTROL.sub(" ", (name or "").replace("\\", "/").rsplit("/", 1)[-1])
    text = _WHITESPACE.sub(" ", text).strip()
    return text[:120] or _DEFAULT_TITLE


def chunk_title(title: str, part: int, total: int) -> str:
    """``"<title> (3/12)"``, never longer than a memory title may be."""
    suffix = f" ({part}/{total})"
    return f"{title[: MAX_TITLE_LENGTH - len(suffix)]}{suffix}"


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    """What one piece will be stored as."""

    title: str
    summary: str
    tags: tuple[str, ...]


def plan_chunks(
    document_id: UUID, title: str, text: str, *, max_chunks: int = MAX_CHUNKS
) -> list[ChunkRecord]:
    """Cut ``text`` into the records that will be stored. Pure.

    Raises ``DocumentError(TEXT_TOO_LONG)`` rather than keeping a part of a
    document: half a contract that looks whole is worse than none.
    """
    pieces = chunk_text(text, max_chars=CHUNK_CHARS)
    if not pieces:
        raise DocumentError(DocumentErrorReason.EMPTY)
    if len(pieces) > max_chunks:
        raise DocumentError(DocumentErrorReason.TEXT_TOO_LONG, f"{len(pieces)} pieces")
    name = clean_title(title)
    tag = document_tag(document_id)
    return [
        ChunkRecord(
            title=chunk_title(name, number, len(pieces)),
            summary=piece,
            tags=(tag,),
        )
        for number, piece in enumerate(pieces, start=1)
    ]


@dataclass(frozen=True, slots=True)
class RememberedDocument:
    document_id: UUID
    title: str
    chunks: int


@dataclass(frozen=True, slots=True)
class DocumentSummary:
    """One remembered document, as the person sees it in a list."""

    document_id: UUID
    title: str
    chunks: int
    indexed_chunks: int
    created_at: datetime

    @property
    def searchable(self) -> bool:
        """Every piece has a vector, so a question can reach all of it."""
        return self.chunks > 0 and self.indexed_chunks >= self.chunks


def summarise(rows: list[dict[str, Any]]) -> list[DocumentSummary]:
    """Group stored pieces into documents, newest first. Pure.

    Rows need ``title``, ``tags``, ``created_at`` and ``indexed``. A piece with
    no ``doc:`` tag is ignored. The document's name comes from the title of its
    first piece (``"<name> (1/N)"``); any piece will do if that one is gone.
    """
    grouped: dict[UUID, list[dict[str, Any]]] = {}
    for row in rows:
        document_id = document_id_from_tags(row.get("tags") or ())
        if document_id is not None:
            grouped.setdefault(document_id, []).append(row)

    summaries: list[DocumentSummary] = []
    for document_id, pieces in grouped.items():
        parsed = [(_parse_title(str(piece.get("title") or "")), piece) for piece in pieces]
        parsed.sort(key=lambda item: item[0][1])
        name = parsed[0][0][0] or _DEFAULT_TITLE
        summaries.append(
            DocumentSummary(
                document_id=document_id,
                title=name,
                chunks=len(pieces),
                indexed_chunks=sum(1 for piece in pieces if piece.get("indexed")),
                created_at=min(piece["created_at"] for piece in pieces),
            )
        )
    return sorted(
        summaries, key=lambda item: (item.created_at, str(item.document_id)), reverse=True
    )


def _parse_title(title: str) -> tuple[str, int]:
    match = _PART_SUFFIX.match(title)
    if match is None:
        return title, _NO_PART
    return match["name"], int(match["part"])


class DocumentService:
    """Remember, list and forget documents for one authenticated caller."""

    __slots__ = ("_permissions", "_repository", "_session")

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session
        self._repository = MemoryRepository(session)
        self._permissions = PermissionCenter(session)

    async def _require_memory_permission(self) -> None:
        """Remembering a document is long-term memory, and is gated like it.

        Reading and deleting are gated too, for the reason memory reads are:
        switching long-term memory off must not leave stored documents readable.
        """
        decision = await self._permissions.check(Capability.LONG_TERM_MEMORY)
        if not decision.allowed:
            raise MemoryPermissionError(decision.reason, "Long-term memory is turned off.")

    async def remember(
        self, *, title: str | None, text: str, document_id: UUID | None = None
    ) -> RememberedDocument:
        """Store ``text`` as pieces of one document, in the caller's transaction.

        Either every piece is stored or none is: the transaction is the
        request's. The pieces have no vectors yet; run :func:`index_document`
        after the commit.
        """
        await self._require_memory_permission()
        identifier = document_id or uuid4()
        records = plan_chunks(identifier, title or "", text)
        for record in records:
            await self._repository.create(
                category=MemoryCategory.OTHER,
                title=record.title,
                summary=record.summary,
                source_type=MemorySource.IMPORTED,
                tags=record.tags,
                importance=DOCUMENT_IMPORTANCE,
                confidence=MemoryConfidence.MEDIUM,
            )
        return RememberedDocument(
            document_id=identifier, title=clean_title(title), chunks=len(records)
        )

    async def list_documents(self) -> list[DocumentSummary]:
        await self._require_memory_permission()
        rows = await self._session.fetch(
            "select title, tags, created_at, (embedding is not null) as indexed "
            "from memories "
            "where user_id = $1 and source_type = $2 and deleted_at is null "
            "order by created_at desc limit $3",
            self._session.user_id,
            MemorySource.IMPORTED.value,
            _LISTING_ROW_LIMIT,
        )
        return summarise([dict(row) for row in rows])

    async def delete_document(self, document_id: UUID) -> int:
        """Forget a document: every piece loses its content. Returns how many.

        Raises ``MemoryNotFoundError`` when the person has no such document, so
        a wrong id is told apart from a successful forgetting of nothing.
        """
        await self._require_memory_permission()
        rows = await self._session.fetch(
            "select id from memories "
            "where user_id = $1 and source_type = $2 and deleted_at is null "
            "and tags @> $3::text[]",
            self._session.user_id,
            MemorySource.IMPORTED.value,
            [document_tag(document_id)],
        )
        if not rows:
            raise MemoryNotFoundError("Document not found.")
        for row in rows:
            await self._repository.delete(dict(row)["id"])
        return len(rows)


#: Most indexing rounds one call makes: the pieces of the largest document
#: divided into batches, with room for older pending memories ahead of them.
_MAX_INDEX_ROUNDS: Final = math.ceil(MAX_CHUNKS / INDEX_BATCH_SIZE) + 4


async def index_document(
    database: Database, embeddings: EmbeddingGateway, user_id: UUID
) -> tuple[int, int]:
    """Embed the owner's pending pieces after a commit. Returns ``(indexed, remaining)``.

    Uses the same drain as everything else that is pending, in batches, and
    stops at the first round that makes no progress (a provider that is down
    leaves the pieces stored and pending for the next catch-up). Never raises.
    """
    indexed = 0
    remaining = 0
    for _ in range(_MAX_INDEX_ROUNDS):
        result = await catch_up_pending(
            database, embeddings, user_id, limit=INDEX_BATCH_SIZE, trigger="document"
        )
        if result is None:
            break
        indexed += result.indexed
        remaining = result.remaining
        if result.indexed == 0 or result.remaining == 0:
            break
    return indexed, remaining


__all__ = [
    "DOCUMENT_IMPORTANCE",
    "DOCUMENT_TAG_PREFIX",
    "MAX_CHUNKS",
    "ChunkRecord",
    "DocumentService",
    "DocumentSummary",
    "RememberedDocument",
    "chunk_title",
    "clean_title",
    "document_id_from_tags",
    "document_tag",
    "index_document",
    "plan_chunks",
    "summarise",
]
