"""Document routes (M14.1c).

    POST   /v1/documents/ask               read a file once and answer a question
                                           about it -- nothing is stored
    POST   /v1/documents                   read a file and remember it
    GET    /v1/documents                   what has been remembered
    POST   /v1/documents/{id}/ask          answer a question about a remembered one
    DELETE /v1/documents/{id}              forget it

**The file is the request body**, raw, with its name (and, for ``ask``, the
question) in percent-encoded UTF-8 headers. No multipart: it would need a
parser Pulse does not have, and a phone can send bytes just as well.

**No database connection is held while a file uploads.** A ten-megabyte upload
over a mobile link takes seconds; the permission check, the reading and the
storing are three short steps around it, not one long transaction.

**Nothing in a file is trusted.** The size is enforced as bytes arrive, the type
comes from the bytes, extraction runs in a bounded thread, and the text reaches
the model inside the untrusted fence (:mod:`app.documents.answer`).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.dependencies import (
    get_authenticated_session,
    get_current_user_id,
    get_database,
    get_embedding_gateway,
    get_model_gateway,
    require_usage,
)
from app.api.sse import SSE_HEADERS, SSE_MEDIA_TYPE, encode_stream
from app.common.database import AuthenticatedSession, Database
from app.documents.answer import (
    MAX_QUESTION_CHARS,
    answer_request,
    clean_question,
    join_excerpts,
)
from app.documents.contracts import DEFAULT_LIMITS, ExtractedDocument
from app.documents.errors import DocumentError
from app.documents.messages import error_message
from app.documents.reader import read_document
from app.documents.store import (
    DocumentService,
    DocumentSummary,
    clean_title,
    index_document,
)
from app.documents.upload import (
    decode_header_text,
    http_status,
    read_limited_body,
    request_language,
)
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.language.messages import message
from app.memory.errors import MemoryNotFoundError, MemoryPermissionError
from app.model_gateway.gateway import ModelGateway
from app.permissions.capabilities import Capability
from app.permissions.guard import requires
from app.telemetry.logging import log_event
from app.usage.limits import UsageKind

logger = logging.getLogger(__name__)

router = APIRouter(tags=["documents"])

_memory_permitted = requires(Capability.LONG_TERM_MEMORY)

#: Longest file name or header-borne question accepted, in characters.
_MAX_FILENAME_CHARS = 255
_MAX_HEADER_QUESTION_CHARS = 1_000


class RememberedResponse(BaseModel):
    document_id: UUID
    title: str
    chunks: int
    searchable: bool
    """False straight after remembering: the pieces are embedded just after the
    response. A short document can be asked about at once; a long one becomes
    searchable shortly."""


class DocumentResponse(BaseModel):
    document_id: UUID
    title: str
    chunks: int
    indexed_chunks: int
    searchable: bool
    created_at: datetime


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)


def _response(summary: DocumentSummary) -> DocumentResponse:
    return DocumentResponse(
        document_id=summary.document_id,
        title=summary.title,
        chunks=summary.chunks,
        indexed_chunks=summary.indexed_chunks,
        searchable=summary.searchable,
        created_at=summary.created_at,
    )


# ---------------------------------------------------------------------------
# Refusals -- every one carries a sentence the app can show as it is
# ---------------------------------------------------------------------------
def _rejected(error: DocumentError, language: str) -> HTTPException:
    log_event(logger, "document.rejected", level=logging.INFO, reason=error.reason.value)
    return HTTPException(
        status_code=http_status(error.reason),
        detail={
            "error": "DOCUMENT_REJECTED",
            "reason": error.reason.value,
            "message": error_message(error.reason, language),
        },
    )


def _invalid(text: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"error": "VALIDATION_ERROR", "message": text})


def _forbidden(error: MemoryPermissionError) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={
            "error": "PERMISSION_REQUIRED",
            "capability": Capability.LONG_TERM_MEMORY.value,
            "reason": getattr(error.reason, "value", str(error.reason)),
        },
    )


def _not_found(language: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={"error": "NOT_FOUND", "message": message("document_not_found", language)},
    )


def _header_text(value: str | None, *, max_chars: int, what: str) -> str | None:
    try:
        return decode_header_text(value, max_chars=max_chars)
    except ValueError:
        raise _invalid(f"The {what} header could not be read.") from None


async def _read_upload(request: Request, language: str, gateway: ModelGateway) -> ExtractedDocument:
    """The request body, size-checked as it arrives, then read as a document.

    A picture is read by the model (``gateway``); PDF and Word files are parsed.
    """
    try:
        data = await read_limited_body(
            request.stream(),
            declared_length=request.headers.get("content-length"),
            limit=DEFAULT_LIMITS.max_bytes,
        )
        return await read_document(gateway, data)
    except DocumentError as error:
        raise _rejected(error, language) from None


def _stream(
    gateway: ModelGateway, question: str, text: str, title: str | None
) -> StreamingResponse:
    """The answer, streamed as the same events a conversation reply uses."""
    request_id = uuid4()
    events = gateway.stream_events(
        answer_request(question, text, title=title), str(request_id), response_mode="TEXT"
    )
    return StreamingResponse(
        encode_stream(events),
        media_type=SSE_MEDIA_TYPE,
        headers={**SSE_HEADERS, "X-Request-Id": str(request_id)},
    )


# ---------------------------------------------------------------------------
# Read once, remember nothing
# ---------------------------------------------------------------------------
@router.post(
    "/v1/documents/ask",
    summary="Answer a question about a file, without keeping it",
    response_class=StreamingResponse,
    dependencies=[Depends(require_usage(UsageKind.DOCUMENT))],
)
async def ask_about_upload(
    request: Request,
    _: Annotated[UUID, Depends(get_current_user_id)],
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    x_pulse_question: Annotated[str | None, Header()] = None,
    x_pulse_filename: Annotated[str | None, Header()] = None,
    x_pulse_language: Annotated[str | None, Header()] = None,
    accept_language: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """Nothing is written anywhere: the text lives for this request only.

    Every refusal happens before the stream starts, as an ordinary error
    response; once the first event is sent, the model's own errors travel as
    ``error`` events, like a conversation reply.
    """
    language = request_language(x_pulse_language, accept_language)
    asked = _header_text(x_pulse_question, max_chars=_MAX_HEADER_QUESTION_CHARS, what="question")
    if asked is None:
        raise _invalid("A question is required.")
    try:
        question = clean_question(asked)
    except ValueError as error:
        raise _invalid(str(error)) from None
    name = _header_text(x_pulse_filename, max_chars=_MAX_FILENAME_CHARS, what="filename")

    document = await _read_upload(request, language, gateway)
    return _stream(gateway, question, document.text, clean_title(name) if name else None)


# ---------------------------------------------------------------------------
# Remember
# ---------------------------------------------------------------------------
@router.post(
    "/v1/documents",
    response_model=RememberedResponse,
    status_code=201,
    summary="Read a file and remember it",
    dependencies=[Depends(require_usage(UsageKind.DOCUMENT))],
)
async def remember_document(
    request: Request,
    background: BackgroundTasks,
    user_id: Annotated[UUID, Depends(get_current_user_id)],
    database: Annotated[Database, Depends(get_database)],
    embeddings: Annotated[EmbeddingGateway, Depends(get_embedding_gateway)],
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    x_pulse_filename: Annotated[str | None, Header()] = None,
    x_pulse_language: Annotated[str | None, Header()] = None,
    accept_language: Annotated[str | None, Header()] = None,
) -> RememberedResponse:
    language = request_language(x_pulse_language, accept_language)
    name = _header_text(x_pulse_filename, max_chars=_MAX_FILENAME_CHARS, what="filename")

    # Refuse before reading a ten-megabyte upload that will not be stored.
    try:
        async with database.authenticated_session(user_id) as session:
            await DocumentService(session).ensure_allowed()
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None

    document = await _read_upload(request, language, gateway)
    try:
        async with database.authenticated_session(user_id) as session:
            remembered = await DocumentService(session).remember(title=name, text=document.text)
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except DocumentError as error:
        raise _rejected(error, language) from None

    # The session above has committed, so a new session can see the pieces.
    background.add_task(index_document, database, embeddings, user_id)
    return RememberedResponse(
        document_id=remembered.document_id,
        title=remembered.title,
        chunks=remembered.chunks,
        searchable=False,
    )


# ---------------------------------------------------------------------------
# What was remembered
# ---------------------------------------------------------------------------
@router.get(
    "/v1/documents",
    response_model=list[DocumentResponse],
    summary="List remembered documents",
)
async def list_documents(
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: object = Depends(_memory_permitted),
) -> list[DocumentResponse]:
    try:
        summaries = await DocumentService(session).list_documents()
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    return [_response(summary) for summary in summaries]


@router.post(
    "/v1/documents/{document_id}/ask",
    summary="Answer a question about a remembered document",
    response_class=StreamingResponse,
    dependencies=[Depends(require_usage(UsageKind.DOCUMENT))],
)
async def ask_about_remembered(
    document_id: UUID,
    payload: AskRequest,
    user_id: Annotated[UUID, Depends(get_current_user_id)],
    database: Annotated[Database, Depends(get_database)],
    embeddings: Annotated[EmbeddingGateway, Depends(get_embedding_gateway)],
    gateway: Annotated[ModelGateway, Depends(get_model_gateway)],
    x_pulse_language: Annotated[str | None, Header()] = None,
    accept_language: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    language = request_language(x_pulse_language, accept_language)
    try:
        question = clean_question(payload.question)
    except ValueError as error:
        raise _invalid(str(error)) from None

    # Gather the pieces in a short session; the stream holds no connection.
    try:
        async with database.authenticated_session(user_id) as session:
            excerpts = await DocumentService(session).excerpts_for(
                document_id, question, embeddings
            )
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except MemoryNotFoundError:
        raise _not_found(language) from None
    except EmbeddingUnavailableError:
        excerpts = []

    if not excerpts:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "DOCUMENT_NOT_SEARCHABLE",
                "message": message("document_unreadable_answer", language),
            },
        )
    return _stream(gateway, question, join_excerpts(excerpts), None)


@router.delete(
    "/v1/documents/{document_id}",
    status_code=204,
    response_class=Response,
    summary="Forget a remembered document",
)
async def delete_document(
    document_id: UUID,
    session: AuthenticatedSession = Depends(get_authenticated_session),
    _: object = Depends(_memory_permitted),
    x_pulse_language: Annotated[str | None, Header()] = None,
    accept_language: Annotated[str | None, Header()] = None,
) -> Response:
    language = request_language(x_pulse_language, accept_language)
    try:
        await DocumentService(session).delete_document(document_id)
    except MemoryPermissionError as exc:
        raise _forbidden(exc) from None
    except MemoryNotFoundError:
        raise _not_found(language) from None
    return Response(status_code=204)


__all__ = ["router"]
