"""Authentication routes.

Endpoint names follow Repository & Implementation Blueprint §18.

    POST   /v1/auth/session          establish a session, register the device
    GET    /v1/auth/session          who the caller currently is
    GET    /v1/auth/devices          list registered devices
    DELETE /v1/auth/devices/{id}     revoke a device

There is no sign-in or sign-up endpoint here, and that is not an omission.
Supabase Auth issues tokens directly to the client; the backend's job is to
verify them (Blueprint §9). Adding a credential-accepting endpoint would put
Pulse in the password-handling business for no benefit.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.dependencies import get_authenticated_session, get_verified_identity
from app.auth.devices import (
    SUPPORTED_PLATFORMS,
    Device,
    DeviceRegistry,
    ProfileRegistry,
)
from app.auth.errors import DeviceNotRegisteredError
from app.auth.tokens import VerifiedIdentity
from app.common.database import AuthenticatedSession
from app.permissions.service import PermissionCenter

router = APIRouter(prefix="/v1/auth", tags=["auth"])


class DeviceResponse(BaseModel):
    id: UUID
    platform: str
    device_name: str | None
    last_seen_at: datetime | None
    created_at: datetime


class SessionRequest(BaseModel):
    """Device details for the session being established.

    There is deliberately no ``user_id`` field. Ownership comes from the
    verified token; accepting it from the body would make it a client claim.
    """

    platform: str = Field(description=f"One of: {', '.join(SUPPORTED_PLATFORMS)}")
    device_name: str | None = Field(default=None, max_length=120)
    device_id: UUID | None = Field(
        default=None,
        description="Existing device to refresh. Ignored when it is not yours.",
    )
    locale: str | None = Field(default=None, max_length=35)


class SessionResponse(BaseModel):
    user_id: UUID
    device: DeviceResponse
    profile_created: bool
    expires_at: datetime | None


class IdentityResponse(BaseModel):
    user_id: UUID
    expires_at: datetime | None


def _device(record: Device) -> DeviceResponse:
    """Map a registered device onto its response model.

    Fields listed explicitly rather than splatted from ``__dict__``. ``Device``
    is a ``slots=True`` dataclass and therefore has no ``__dict__`` -- the
    previous form raised ``AttributeError`` on every call, so establishing a
    session and listing devices both returned 500.

    Same defect and same fix as ``_conversation``/``_turn``. A repository-wide
    sweep confirms these were the last two occurrences.
    """
    return DeviceResponse(
        id=record.id,
        platform=record.platform,
        device_name=record.device_name,
        last_seen_at=record.last_seen_at,
        created_at=record.created_at,
    )


@router.post(
    "/session",
    response_model=SessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Establish a session and register the device",
)
async def create_session(
    payload: SessionRequest,
    identity: VerifiedIdentity = Depends(get_verified_identity),
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> SessionResponse:
    """Verify the token, ensure a profile exists and register the device.

    Called on first launch and whenever the client wants to refresh its device
    record. Both operations run under row level security as the caller, so no
    elevated privilege is used.
    """
    try:
        profile_created = await ProfileRegistry(session).ensure_exists(
            locale=payload.locale
        )
        # A SESSION-state grant means "for this session". The schema has no
        # column tying a grant to one, so establishing a new session is where
        # that boundary is drawn (TASK 05).
        await PermissionCenter(session).expire_session_grants()
        device = await DeviceRegistry(session).register(
            platform=payload.platform,
            device_name=payload.device_name,
            device_id=payload.device_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None

    return SessionResponse(
        user_id=identity.user_id,
        device=_device(device),
        profile_created=profile_created,
        expires_at=identity.expires_at,
    )


@router.get("/session", response_model=IdentityResponse, summary="Current identity")
async def read_session(
    identity: VerifiedIdentity = Depends(get_verified_identity),
) -> IdentityResponse:
    """Report the verified caller. Useful to the client for checking validity."""
    return IdentityResponse(user_id=identity.user_id, expires_at=identity.expires_at)


@router.get(
    "/devices",
    response_model=list[DeviceResponse],
    summary="List registered devices",
)
async def list_devices(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> list[DeviceResponse]:
    devices = await DeviceRegistry(session).list_devices()
    return [_device(device) for device in devices]


@router.delete(
    "/devices/{device_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a device",
)
async def revoke_device(
    device_id: UUID,
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> None:
    """Revoke a device by deleting its record.

    Returns 404 whether the device never existed or belongs to another user:
    the two must not be distinguishable, or the endpoint becomes a way to probe
    for other people's device ids.
    """
    try:
        await DeviceRegistry(session).revoke(device_id)
    except DeviceNotRegisteredError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Device not found."
        ) from None


__all__ = ["router"]
