"""Memory routes.

Blueprint §18 uses the plural ``/v1/memories``. Blueprint §14.3's required
controls map onto them:

    GET    /v1/memories                list
    POST   /v1/memories                save
    GET    /v1/memories/{id}           inspect
    PATCH  /v1/memories/{id}           edit
    DELETE /v1/memories/{id}           delete
    DELETE /v1/memories                delete all, optionally one category
    GET    /v1/memories/{id}/revisions history
    GET    /v1/memories/{id}/explain   why this memory exists

TASK 13 adds:

    GET    /v1/memories/search         semantic and structured retrieval
    POST   /v1/memories/index          index memories that have no vector yet

Every route is gated on the LONG_TERM_MEMORY capability, which is what
"disable long-term memory" means in practice -- deny the capability and every
route here refuses, reads included.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Response,
    status,
)
from pydantic import BaseModel, Field

from app.api.dependencies import (
    get_authenticated_session,
    get_database,
    get_embedding_gateway,
    get_settings_dependency,
)
from app.common.config import Settings
from app.common.database import AuthenticatedSession, Database
from app.memory.errors import MemoryNotFoundError, MemoryPermissionError
from app.memory.ranking import MatchConfidence
from app.memory.retrieval import RetrievalStrategy
from app.memory.repository import (
    ChangedBy,
    ConfirmationState,
    Memory,
    MemoryCategory,
    MemoryConfidence,
    MemorySource,
)
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.candidates import (
    CandidateDetector,
    CandidateOutcome,
)
from app.memory.detection import CandidateConfidence, CandidateDisposition
from app.memory.indexing import MemoryIndexer, index_after_commit
from app.memory.retrieval import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MemoryFilters,
    MemoryRetrieval,
)
from app.memory.service import MemoryService
from app.permissions.capabilities import Capability, PermissionDecision
from app.permissions.guard import requires

router = APIRouter(prefix="/v1/memories", tags=["memories"])

#: Declarative gate. Refuses before the handler runs; the service checks again
#: so a non-HTTP caller cannot bypass it.
_memory_permitted = requires(Capability.LONG_TERM_MEMORY)


class MemoryResponse(BaseModel):
    """A memory as the user sees it.

    ``is_indexed`` reports whether a semantic vector exists. The vector itself
    is never exposed -- it is derived data, it would be meaningless to a user,
    and returning 1536 floats per memory would dwarf the content.
    """

    id: UUID
    category: MemoryCategory
    title: str | None
    summary: str | None
    source_type: MemorySource
    tags: list[str]
    importance: int
    confidence: MemoryConfidence
    confirmation_state: ConfirmationState
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
    revision: int
    is_indexed: bool


class SaveMemoryRequest(BaseModel):
    """A memory the user asked Pulse to remember.

    No ``user_id``, and no ``source_type``: ownership comes from the token, and
    only this route may label a memory as explicitly saved.
    """

    category: MemoryCategory = MemoryCategory.OTHER
    title: str = Field(min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=4000)
    tags: list[str] = Field(default_factory=list, max_length=32)
    importance: int = Field(default=50, ge=0, le=100)
    expires_at: datetime | None = None
    memory_id: UUID | None = Field(
        default=None,
        description="Client-supplied id. Makes a replayed save idempotent.",
    )


class EditMemoryRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=4000)
    category: MemoryCategory | None = None
    tags: list[str] | None = Field(default=None, max_length=32)
    importance: int | None = Field(default=None, ge=0, le=100)
    expires_at: datetime | None = None


class RevisionResponse(BaseModel):
    revision: int
    payload: dict[str, object]
    changed_at: datetime
    changed_by: ChangedBy


class ExplanationResponse(BaseModel):
    memory_id: UUID
    source_type: MemorySource
    reason: str
    created_at: datetime
    revision_count: int
    last_changed_at: datetime | None
    last_changed_by: ChangedBy | None
    confirmation_state: ConfirmationState
    is_indexed: bool


class DeletionResponse(BaseModel):
    deleted: int
    category: MemoryCategory | None


def _to_response(memory: Memory) -> MemoryResponse:
    return MemoryResponse(
        id=memory.id,
        category=memory.category,
        title=memory.title,
        summary=memory.summary,
        source_type=memory.source_type,
        tags=list(memory.tags),
        importance=memory.importance,
        confidence=memory.confidence,
        confirmation_state=memory.confirmation_state,
        expires_at=memory.expires_at,
        created_at=memory.created_at,
        updated_at=memory.updated_at,
        revision=memory.revision,
        is_indexed=memory.is_indexed,
    )


_NOT_FOUND = HTTPException(
    status_code=status.HTTP_404_NOT_FOUND, detail="Memory not found."
)


def _forbidden(error: MemoryPermissionError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "error": "PERMISSION_REQUIRED",
            "capability": Capability.LONG_TERM_MEMORY.value,
            "reason": getattr(error.reason, "value", str(error.reason)),
        },
    )


# ---------------------------------------------------------------------------
@router.get("", response_model=list[MemoryResponse], summary="List memories")
async def list_memories(
    category: MemoryCategory | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: PermissionDecision = Depends(_memory_permitted),
) -> list[MemoryResponse]:
    try:
        memories = await MemoryService(session).list_memories(
            category=category, limit=limit
        )
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    return [_to_response(memory) for memory in memories]


@router.post(
    "",
    response_model=MemoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Remember something",
)
async def save_memory(
    payload: SaveMemoryRequest,
    background: BackgroundTasks,
    database: Annotated[Database, Depends(get_database)],
    embeddings: Annotated[EmbeddingGateway, Depends(get_embedding_gateway)],
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: PermissionDecision = Depends(_memory_permitted),
) -> MemoryResponse:
    """Store the memory now; index it after the response.

    The session is a dependency, so its transaction commits when the handler
    returns and before the response is sent. A background task runs after
    that, which makes it the earliest point at which a new session can see
    the row. The response therefore reports ``is_indexed: false`` honestly:
    the vector does not exist yet, and a client that needs it polls or calls
    ``POST /v1/memories/index``.
    """
    try:
        memory = await MemoryService(session).save(
            category=payload.category,
            title=payload.title,
            summary=payload.summary,
            tags=tuple(payload.tags),
            importance=payload.importance,
            expires_at=payload.expires_at,
            memory_id=payload.memory_id,
        )
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    background.add_task(index_after_commit, database, embeddings, session.user_id, memory.id)
    return _to_response(memory)



class CandidateSignalResponse(BaseModel):
    type: str
    matched_text: str


class CandidateResponse(BaseModel):
    """A proposed memory. **Not stored.**

    ``source_text`` is echoed back because accepting requires it: the server
    re-derives the candidate rather than trusting a client's description of it.
    """

    title: str
    category: MemoryCategory
    confidence: CandidateConfidence
    disposition: CandidateDisposition
    outcome: CandidateOutcome
    explanation: str
    signals: list[CandidateSignalResponse]
    source_text: str
    is_temporary: bool
    is_sensitive: bool
    sensitivity_reason: str | None
    suggested_importance: int
    duplicate_of: UUID | None
    stored: bool = False


class DetectRequest(BaseModel):
    """Text to examine for a memory candidate."""

    text: str = Field(min_length=1, max_length=8000)


class AcceptCandidateRequest(BaseModel):
    """Accept a proposal, optionally edited (v0.7 §37: approve, edit, reject).

    ``source_text`` is required and re-analysed server-side. Without it a
    client could post any content and have it recorded as something Pulse
    noticed, which would make `explain` untrue.
    """

    source_text: str = Field(min_length=1, max_length=8000)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    category: MemoryCategory | None = None
    importance: int | None = Field(default=None, ge=0, le=100)


@router.post(
    "/candidates",
    response_model=CandidateResponse | None,
    summary="Detect a memory candidate (does not store anything)",
)
async def detect_candidate(
    payload: DetectRequest,
    session: AuthenticatedSession = Depends(get_authenticated_session),
    settings: Settings = Depends(get_settings_dependency),
    _: PermissionDecision = Depends(_memory_permitted),
) -> CandidateResponse | None:
    """Examine text and propose a memory, without saving it.

    Returns ``null`` when nothing was detected, which is the common and correct
    outcome -- Pulse should not try to remember everything.
    """
    review = await CandidateDetector(session, settings).review(payload.text)
    if review is None:
        return None

    candidate = review.candidate
    return CandidateResponse(
        title=candidate.title,
        category=candidate.category,
        confidence=candidate.confidence,
        disposition=candidate.disposition,
        outcome=review.outcome,
        explanation=review.explanation,
        signals=[
            CandidateSignalResponse(type=signal.type.value, matched_text=signal.matched_text)
            for signal in candidate.signals
        ],
        source_text=candidate.source_text,
        is_temporary=candidate.is_temporary,
        is_sensitive=candidate.is_sensitive,
        sensitivity_reason=candidate.sensitivity_reason,
        suggested_importance=candidate.suggested_importance,
        duplicate_of=review.duplicate_of,
        stored=review.stored,
    )


@router.post(
    "/candidates/accept",
    response_model=MemoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Accept a proposed memory",
)
async def accept_candidate(
    payload: AcceptCandidateRequest,
    session: AuthenticatedSession = Depends(get_authenticated_session),
    settings: Settings = Depends(get_settings_dependency),
    _: PermissionDecision = Depends(_memory_permitted),
) -> MemoryResponse:
    """Store a candidate the user approved.

    The source text is re-analysed here, so a memory recorded as AUTOMATIC is
    one Pulse genuinely proposed.
    """
    try:
        memory = await CandidateDetector(session, settings).accept(
            payload.source_text,
            title=payload.title,
            category=payload.category,
            importance=payload.importance,
        )
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    return _to_response(memory)


# Response models for the static routes below.
#
# Defined before the routes that reference them: a decorator argument is
# evaluated at import time, so a model declared further down the file raises
# NameError when the module is first imported -- not when the route is called.
class SearchResultEntry(BaseModel):
    """One ranked result.

    The score components are returned, not just the total: a client showing
    "why this memory?" needs them, and so does anyone debugging a bad result.
    """

    memory: MemoryResponse
    score: float
    relevance: float
    importance: float
    freshness: float


class SearchResponse(BaseModel):
    """A retrieval result plus how it was produced.

    ``strategy`` and ``exact_verified`` are exposed deliberately. Recall is only
    measurable if the path that produced a result is observable, and a silent
    approximate path is exactly how a memory system starts looking forgetful.
    """

    results: list[SearchResultEntry]
    confidence: MatchConfidence
    strategy: RetrievalStrategy
    candidates_examined: int
    exact_verified: bool


class IndexingResponse(BaseModel):
    indexed: int
    failed: int
    remaining: int


# Declared before the parameterised routes: FastAPI matches in declaration
# order, so `/{memory_id}` would otherwise swallow `/search` and `/index`
# and reject them as malformed UUIDs.
@router.get(
    "/search",
    response_model=SearchResponse,
    summary="Search memories",
)
async def search_memories(
    q: str | None = Query(default=None, description="Free text. Omit for filters only."),
    category: MemoryCategory | None = Query(default=None),
    source_type: MemorySource | None = Query(default=None),
    min_importance: int | None = Query(default=None, ge=0, le=100),
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    session: AuthenticatedSession = Depends(get_authenticated_session),
    embeddings: EmbeddingGateway = Depends(get_embedding_gateway),
    _: PermissionDecision = Depends(_memory_permitted),
) -> SearchResponse:
    """Semantic retrieval when ``q`` is given, structured filtering otherwise.

    Returns 503 rather than an empty list when embeddings are unavailable: an
    empty result means "you have nothing like that", and reporting an outage
    that way would teach a user their memories had vanished.
    """
    try:
        result = await MemoryRetrieval(session, embeddings).search(
            q,
            filters=MemoryFilters(
                category=category,
                source_type=source_type,
                min_importance=min_importance,
            ),
            limit=limit,
        )
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except EmbeddingUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=exc.user_message,
        ) from None

    scores = {scored.memory_id: scored for scored in result.scores}
    return SearchResponse(
        results=[
            SearchResultEntry(
                memory=_to_response(memory),
                score=scores[memory.id].score if memory.id in scores else 0.0,
                relevance=scores[memory.id].relevance if memory.id in scores else 0.0,
                importance=scores[memory.id].importance if memory.id in scores else 0.0,
                freshness=scores[memory.id].freshness if memory.id in scores else 0.0,
            )
            for memory in result.memories
        ],
        confidence=result.confidence,
        strategy=result.strategy,
        candidates_examined=result.candidates_examined,
        exact_verified=result.exact_verified,
    )


@router.post(
    "/index",
    response_model=IndexingResponse,
    summary="Index memories that have no vector yet",
)
async def index_memories(
    session: AuthenticatedSession = Depends(get_authenticated_session),
    embeddings: EmbeddingGateway = Depends(get_embedding_gateway),
    _: PermissionDecision = Depends(_memory_permitted),
) -> IndexingResponse:
    """Drain the indexing backlog.

    Indexing is never on the save path: a user asking Pulse to remember
    something must not wait on an embedding provider, and must not lose the
    memory if that provider is down.
    """
    result = await MemoryIndexer(session, embeddings).index_pending()
    return IndexingResponse(
        indexed=result.indexed, failed=result.failed, remaining=result.remaining
    )


@router.get("/{memory_id}", response_model=MemoryResponse, summary="Inspect a memory")
async def read_memory(
    memory_id: UUID,
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: PermissionDecision = Depends(_memory_permitted),
) -> MemoryResponse:
    try:
        return _to_response(await MemoryService(session).get(memory_id))
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except MemoryNotFoundError:
        raise _NOT_FOUND from None


@router.patch("/{memory_id}", response_model=MemoryResponse, summary="Edit a memory")
async def edit_memory(
    memory_id: UUID,
    payload: EditMemoryRequest,
    background: BackgroundTasks,
    database: Annotated[Database, Depends(get_database)],
    embeddings: Annotated[EmbeddingGateway, Depends(get_embedding_gateway)],
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: PermissionDecision = Depends(_memory_permitted),
) -> MemoryResponse:
    """Apply the edit now; rebuild the vector after the response (CML.1).

    A changed title or summary clears the embedding inside the edit's own
    transaction (``MemoryRepository.update``), so the response's ``is_indexed``
    is truthful at the moment it is sent. Re-indexing is scheduled only when a
    textual field was supplied and the returned memory has no vector -- which
    also gives a still-pending memory a catch-up attempt when its text is
    re-sent unchanged. Edits to category, tags, importance or expiry schedule
    nothing. The task runs after the response, under the caller's own session,
    through the same ``index_after_commit`` the save path uses.
    """
    try:
        memory = await MemoryService(session).edit(
            memory_id,
            title=payload.title,
            summary=payload.summary,
            category=payload.category,
            tags=tuple(payload.tags) if payload.tags is not None else None,
            importance=payload.importance,
            expires_at=payload.expires_at,
        )
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except MemoryNotFoundError:
        raise _NOT_FOUND from None
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    text_supplied = payload.title is not None or payload.summary is not None
    if text_supplied and not memory.is_indexed:
        background.add_task(index_after_commit, database, embeddings, session.user_id, memory.id)
    return _to_response(memory)


@router.delete(
    "/{memory_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a memory",
)
async def delete_memory(
    memory_id: UUID,
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: PermissionDecision = Depends(_memory_permitted),
) -> Response:
    try:
        await MemoryService(session).delete(memory_id)
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except MemoryNotFoundError:
        raise _NOT_FOUND from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("", response_model=DeletionResponse, summary="Delete all memories")
async def delete_all_memories(
    category: MemoryCategory | None = Query(
        default=None, description="Limit deletion to one category."
    ),
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: PermissionDecision = Depends(_memory_permitted),
) -> DeletionResponse:
    """Delete every memory, or every memory in one category."""
    try:
        summary = await MemoryService(session).delete_all(category=category)
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    return DeletionResponse(deleted=summary.deleted, category=summary.category)


@router.get(
    "/{memory_id}/revisions",
    response_model=list[RevisionResponse],
    summary="Edit history",
)
async def list_revisions(
    memory_id: UUID,
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: PermissionDecision = Depends(_memory_permitted),
) -> list[RevisionResponse]:
    try:
        revisions = await MemoryService(session).revisions(memory_id)
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except MemoryNotFoundError:
        raise _NOT_FOUND from None
    return [
        RevisionResponse(
            revision=revision.revision,
            payload=revision.payload,
            changed_at=revision.changed_at,
            changed_by=revision.changed_by,
        )
        for revision in revisions
    ]


@router.get(
    "/{memory_id}/explain",
    response_model=ExplanationResponse,
    summary="Why does Pulse know this?",
)
async def explain_memory(
    memory_id: UUID,
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: PermissionDecision = Depends(_memory_permitted),
) -> ExplanationResponse:
    try:
        explanation = await MemoryService(session).explain(memory_id)
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except MemoryNotFoundError:
        raise _NOT_FOUND from None
    return ExplanationResponse(
        memory_id=explanation.memory_id,
        source_type=explanation.source_type,
        reason=explanation.reason,
        created_at=explanation.created_at,
        revision_count=explanation.revision_count,
        last_changed_at=explanation.last_changed_at,
        last_changed_by=explanation.last_changed_by,
        confirmation_state=explanation.confirmation_state,
        is_indexed=explanation.is_indexed,
    )


__all__ = ["router"]
