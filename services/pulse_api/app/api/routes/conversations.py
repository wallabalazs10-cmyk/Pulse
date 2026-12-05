"""Conversation routes.

Blueprint §18:

    POST   /v1/conversations
    GET    /v1/conversations/{id}
    POST   /v1/conversations/{id}/turns

Plus three additions, each with a reason:

    GET    /v1/conversations              list, so a client can resume
    GET    /v1/conversations/{id}/turns   history, so a client can render it
    POST   /v1/conversations/{id}/turns/stream
                                          the SSE path Master §21 requires
    POST   /v1/streams/{request_id}/cancel
                                          server-side termination, Master §21

Ownership comes from the verified token on every route. No request model
carries a user id, and a structural test asserts none ever gains one.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.dependencies import get_conversation_service, get_current_user_id, require_usage
from app.api.sse import SSE_HEADERS, SSE_MEDIA_TYPE, encode_stream
from app.conversation.calendar_read import MAX_ENTRIES
from app.conversation.errors import ConversationNotFoundError
from app.conversation.local_time import MAX_LOCAL_TIME_LENGTH, parse_local_time
from app.conversation.repository import Conversation, Turn
from app.conversation.service import ConversationService, DeviceResult, TurnRequest
from app.conversation.streams import StreamRegistry
from app.usage.limits import UsageKind

router = APIRouter(tags=["conversations"])


class ConversationResponse(BaseModel):
    id: UUID
    title: str | None
    started_at: datetime
    last_activity_at: datetime


class CreateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class TurnResponse(BaseModel):
    id: UUID
    conversation_id: UUID
    role: str
    content: str
    language: str | None
    created_at: datetime


class CreateTurnRequest(BaseModel):
    """One user message.

    ``turn_id`` is the idempotency key. Supplying it makes a replayed request
    safe: the primary key rejects the duplicate rather than producing a second
    turn and a second model call.
    """

    text: str = Field(min_length=1, max_length=32_000)
    language: str | None = Field(default=None, max_length=35)
    local_time: str | None = Field(default=None, max_length=MAX_LOCAL_TIME_LENGTH)
    """The phone's own clock, ISO-8601 with its UTC offset ("2026-11-22T17:43:00+01:00").

    Optional, and never a reason to refuse the message: one that is missing or
    unusable simply leaves the turn without a date to work from.
    """
    car_mode: bool = False
    """The person is in a car and speaks to its cabin controls ("22 degrees").

    Off unless the client says so. It only changes how this one request is read
    (the cabin controls become possible); the model cannot set it, and what comes
    back is still a request to the phone, which decides what to do with it.
    """
    turn_id: UUID | None = None


class CalendarEntryBody(BaseModel):
    """One calendar entry as the phone read it: five fields, nothing else.

    Lengths are bounded here as well as trimmed later, so an oversized body is
    refused before it is read at all. Extra fields are ignored, never kept.
    """

    title: str = Field(default="", max_length=500)
    start: str = Field(max_length=40)
    end: str | None = Field(default=None, max_length=40)
    all_day: bool = False
    location: str = Field(default="", max_length=500)


class DeviceResultRequest(BaseModel):
    """What the phone found when asked to read the calendar (the second leg)."""

    query_id: str = Field(min_length=1, max_length=64)
    status: Literal["ok", "denied", "cancelled", "permission_required", "unavailable"]
    entries: list[CalendarEntryBody] = Field(default_factory=list, max_length=MAX_ENTRIES)
    language: str | None = Field(default=None, max_length=35)
    local_time: str | None = Field(default=None, max_length=MAX_LOCAL_TIME_LENGTH)


class TurnResultResponse(BaseModel):
    request_id: UUID
    user_turn: TurnResponse
    assistant_turn: TurnResponse | None
    completed: bool


def _conversation(record: Conversation) -> ConversationResponse:
    """Map a stored conversation onto its response model.

    Fields are listed explicitly rather than splatted from ``__dict__``.
    ``Conversation`` is a ``slots=True`` dataclass and therefore **has no**
    ``__dict__`` -- the previous form raised ``AttributeError`` on every call,
    so each conversation route returned a 500.

    Explicit over ``dataclasses.asdict()`` for two reasons: ``asdict`` deep-
    copies and recurses, which is wasted work for four scalars, and naming the
    fields means adding one to the dataclass cannot silently widen the API
    response.
    """
    return ConversationResponse(
        id=record.id,
        title=record.title,
        started_at=record.started_at,
        last_activity_at=record.last_activity_at,
    )


def _turn(record: Turn) -> TurnResponse:
    """Map a stored turn onto its response model. See :func:`_conversation`."""
    return TurnResponse(
        id=record.id,
        conversation_id=record.conversation_id,
        role=record.role,
        content=record.content,
        language=record.language,
        created_at=record.created_at,
    )


_NOT_FOUND = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------
@router.post(
    "/v1/conversations",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a conversation",
)
async def create_conversation(
    payload: CreateConversationRequest,
    user_id: UUID = Depends(get_current_user_id),
    service: ConversationService = Depends(get_conversation_service),
) -> ConversationResponse:
    return _conversation(await service.create_conversation(user_id, title=payload.title))


@router.get(
    "/v1/conversations",
    response_model=list[ConversationResponse],
    summary="List conversations",
)
async def list_conversations(
    user_id: UUID = Depends(get_current_user_id),
    service: ConversationService = Depends(get_conversation_service),
) -> list[ConversationResponse]:
    return [_conversation(item) for item in await service.list_conversations(user_id)]


@router.get(
    "/v1/conversations/{conversation_id}",
    response_model=ConversationResponse,
    summary="Read a conversation",
)
async def read_conversation(
    conversation_id: UUID,
    user_id: UUID = Depends(get_current_user_id),
    service: ConversationService = Depends(get_conversation_service),
) -> ConversationResponse:
    try:
        return _conversation(await service.get_conversation(user_id, conversation_id))
    except ConversationNotFoundError:
        raise _NOT_FOUND from None


@router.get(
    "/v1/conversations/{conversation_id}/turns",
    response_model=list[TurnResponse],
    summary="Read conversation history",
)
async def list_turns(
    conversation_id: UUID,
    user_id: UUID = Depends(get_current_user_id),
    service: ConversationService = Depends(get_conversation_service),
) -> list[TurnResponse]:
    try:
        return [_turn(turn) for turn in await service.list_turns(user_id, conversation_id)]
    except ConversationNotFoundError:
        raise _NOT_FOUND from None


# ---------------------------------------------------------------------------
# Turns
# ---------------------------------------------------------------------------
@router.post(
    "/v1/conversations/{conversation_id}/turns",
    response_model=TurnResultResponse,
    summary="Send a message and wait for the full reply",
    dependencies=[Depends(require_usage(UsageKind.TURN))],
)
async def create_turn(
    conversation_id: UUID,
    payload: CreateTurnRequest,
    response: Response,
    user_id: UUID = Depends(get_current_user_id),
    service: ConversationService = Depends(get_conversation_service),
) -> TurnResultResponse:
    """Non-streaming turn.

    Returns ``completed = false`` when the reply did not finish, rather than
    returning a truncated answer that looks whole.
    """
    request_id = uuid4()
    response.headers["X-Request-Id"] = str(request_id)

    try:
        result = await service.run_turn(
            user_id,
            TurnRequest(
                conversation_id=conversation_id,
                text=payload.text,
                language=payload.language,
                local_time=parse_local_time(payload.local_time),
                car_mode=payload.car_mode,
                turn_id=payload.turn_id,
            ),
            request_id=request_id,
        )
    except ConversationNotFoundError:
        raise _NOT_FOUND from None
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None

    if result.replayed:
        response.status_code = status.HTTP_200_OK

    return TurnResultResponse(
        request_id=request_id,
        user_turn=_turn(result.user_turn),
        assistant_turn=_turn(result.assistant_turn) if result.assistant_turn else None,
        completed=result.completed,
    )


@router.post(
    "/v1/conversations/{conversation_id}/turns/stream",
    summary="Send a message and stream the reply",
    response_class=StreamingResponse,
    dependencies=[Depends(require_usage(UsageKind.TURN))],
)
async def stream_turn(
    conversation_id: UUID,
    payload: CreateTurnRequest,
    request: Request,
    user_id: UUID = Depends(get_current_user_id),
    service: ConversationService = Depends(get_conversation_service),
) -> StreamingResponse:
    """Stream the reply as server-sent events.

    The request id is returned in a header *before* the body starts, so a
    client can cancel a stream it has only just begun receiving.
    """
    request_id = uuid4()
    registry: StreamRegistry = request.app.state.stream_registry
    cancelled = registry.register(user_id, request_id)

    turn = TurnRequest(
        conversation_id=conversation_id,
        text=payload.text,
        language=payload.language,
        local_time=parse_local_time(payload.local_time),
        car_mode=payload.car_mode,
        turn_id=payload.turn_id,
    )

    async def events() -> object:
        try:
            source = service.stream_turn(user_id, turn, request_id=request_id)
            async for frame in encode_stream(source):
                if cancelled.is_set():
                    # Stop emitting immediately. The generator's own cleanup
                    # runs on close, so no assistant turn is written.
                    break
                yield frame
        finally:
            registry.release(user_id, request_id)

    return StreamingResponse(
        events(),  # type: ignore[arg-type]
        media_type=SSE_MEDIA_TYPE,
        headers={**SSE_HEADERS, "X-Request-Id": str(request_id)},
    )


@router.post(
    "/v1/conversations/{conversation_id}/device-results/stream",
    summary="Answer from what the phone read, and stream the reply",
    response_class=StreamingResponse,
)
async def stream_device_result(
    conversation_id: UUID,
    payload: DeviceResultRequest,
    request: Request,
    user_id: UUID = Depends(get_current_user_id),
    service: ConversationService = Depends(get_conversation_service),
) -> StreamingResponse:
    """The second leg of a calendar question.

    The body is the person's own schedule for the days they asked about. It is
    used for one model call and then gone: nothing here writes it, logs it or
    stores the answer. See :mod:`app.conversation.calendar_read`.
    """
    request_id = uuid4()
    registry: StreamRegistry = request.app.state.stream_registry
    cancelled = registry.register(user_id, request_id)

    result = DeviceResult(
        conversation_id=conversation_id,
        query_id=payload.query_id,
        status=payload.status,
        entries=tuple(entry.model_dump() for entry in payload.entries),
        language=payload.language,
        local_time=parse_local_time(payload.local_time),
    )

    async def events() -> object:
        try:
            source = service.answer_device_result(user_id, result, request_id=request_id)
            async for frame in encode_stream(source):
                if cancelled.is_set():
                    break
                yield frame
        finally:
            registry.release(user_id, request_id)

    return StreamingResponse(
        events(),  # type: ignore[arg-type]
        media_type=SSE_MEDIA_TYPE,
        headers={**SSE_HEADERS, "X-Request-Id": str(request_id)},
    )


@router.post(
    "/v1/streams/{request_id}/cancel",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Cancel an in-flight stream",
)
async def cancel_stream(
    request_id: UUID,
    request: Request,
    user_id: UUID = Depends(get_current_user_id),
) -> None:
    """Terminate a stream the caller owns.

    Returns 404 when no such stream is held by this caller — a miss is
    reported as a miss, because telling a client the stream stopped when it did
    not is the same class of untruth as reporting a failed action as complete.
    """
    registry: StreamRegistry = request.app.state.stream_registry
    if not registry.cancel(user_id, request_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such active stream.")


__all__ = ["router"]
