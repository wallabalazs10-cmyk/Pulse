"""Permission Center routes.

Endpoint names follow Repository & Implementation Blueprint §18:

    GET    /v1/permissions
    PATCH  /v1/permissions/{capability}

Two additions, both required by Product Specification v0.6's emergency privacy
controls, which have no other home in the task order:

    POST   /v1/permissions/pause      stop everything with one call
    POST   /v1/permissions/resume     lift the pause

The client UI for all of this belongs to TASK 22.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.dependencies import get_authenticated_session
from app.common.database import AuthenticatedSession
from app.permissions.capabilities import (
    Capability,
    PermissionScope,
    PermissionState,
)
from app.permissions.errors import CapabilityUnavailableError
from app.permissions.service import PermissionCenter, PermissionRecord

router = APIRouter(prefix="/v1/permissions", tags=["permissions"])


class PermissionResponse(BaseModel):
    """One capability's authorization, with the explanation the user is owed."""

    capability: Capability
    scope: PermissionScope
    state: PermissionState
    granted_at: datetime | None
    updated_at: datetime | None
    purpose: str
    available: bool = Field(
        description="False for capabilities with no implementation in this version."
    )


class PermissionUpdateRequest(BaseModel):
    """A requested state change.

    No user_id field: ownership comes from the verified token. No capability
    field either -- it is in the path, so a body cannot disagree with it.
    """

    state: PermissionState
    scope: PermissionScope = PermissionScope.GLOBAL


class BulkResultResponse(BaseModel):
    affected: int


def _to_response(record: PermissionRecord) -> PermissionResponse:
    return PermissionResponse(
        capability=record.capability,
        scope=record.scope,
        state=record.state,
        granted_at=record.granted_at,
        updated_at=record.updated_at,
        purpose=record.purpose,
        available=record.available,
    )


@router.get(
    "",
    response_model=list[PermissionResponse],
    summary="List every capability and its state",
)
async def list_permissions(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> list[PermissionResponse]:
    """Every capability, including ones never touched.

    Capabilities with no stored row are reported as DENIED rather than omitted,
    so the Permission Center shows a complete picture. Unavailable capabilities
    are included and flagged, because hiding them would be less honest than
    saying plainly that they do nothing yet.
    """
    records = await PermissionCenter(session).list_all()
    return [_to_response(record) for record in records]


@router.patch(
    "/{capability}",
    response_model=PermissionResponse,
    summary="Grant, deny, pause or resume a capability",
)
async def update_permission(
    capability: Capability,
    payload: PermissionUpdateRequest,
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> PermissionResponse:
    """Change one capability's state.

    Granting a capability with no implementation returns 409 rather than
    silently storing a grant that nothing honours.
    """
    try:
        record = await PermissionCenter(session).set_state(
            capability, payload.state, payload.scope
        )
    except CapabilityUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from None
    return _to_response(record)


@router.post(
    "/pause",
    response_model=BulkResultResponse,
    summary="Pause every granted capability",
)
async def pause_all(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> BulkResultResponse:
    """Emergency stop. Pauses everything currently granted."""
    return BulkResultResponse(affected=await PermissionCenter(session).pause_all())


@router.post(
    "/resume",
    response_model=BulkResultResponse,
    summary="Lift a pause",
)
async def resume_all(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> BulkResultResponse:
    """Restore paused capabilities to SESSION.

    Not to ALWAYS: the schema does not record what a permission was before it
    was paused, so restoring the weaker state is the only safe choice.
    """
    return BulkResultResponse(affected=await PermissionCenter(session).resume_all())


__all__ = ["router"]
