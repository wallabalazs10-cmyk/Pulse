"""Privacy routes: a copy of your data, and deleting your conversations.

    GET    /v1/privacy/export          everything Pulse holds, as one JSON file
    DELETE /v1/privacy/conversations   delete every conversation
    DELETE /v1/privacy/account         delete the account and everything it owns

Memories already have ``DELETE /v1/memories``. Both belong to the signed-in
person only: ownership comes from the token and the database enforces it.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.dependencies import get_authenticated_session
from app.common.database import AuthenticatedSession
from app.privacy.service import PrivacyService

router = APIRouter(prefix="/v1/privacy", tags=["privacy"])


class ConversationsDeletedResponse(BaseModel):
    deleted: int


@router.get("/export", summary="Download a copy of your data")
async def export_data(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> JSONResponse:
    """Everything Pulse holds about the caller, as a downloadable JSON file."""
    data = await PrivacyService(session).export()
    return JSONResponse(
        content=jsonable_encoder(data),
        headers={
            "Content-Disposition": 'attachment; filename="pulse-export.json"',
            # A copy of someone's whole history is the last thing a shared
            # cache should keep.
            "Cache-Control": "no-store",
        },
    )


@router.delete(
    "/conversations",
    response_model=ConversationsDeletedResponse,
    summary="Delete all your conversations",
)
async def delete_conversations(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> ConversationsDeletedResponse:
    deleted = await PrivacyService(session).delete_conversations()
    return ConversationsDeletedResponse(deleted=deleted)


@router.delete(
    "/account",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete your account and all your data",
)
async def delete_account(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> Response:
    await PrivacyService(session).delete_account()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = ["router"]
