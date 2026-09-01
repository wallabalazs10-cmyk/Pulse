"""Device registration and revocation.

Every device gets its own record (Repository Blueprint §9.1), and a user can
revoke one. All of it runs through :class:`AuthenticatedSession`, so row level
security is the enforcement boundary here exactly as it is everywhere else --
no service-role credential is involved in any normal path.

**Revocation is deletion.** The TASK 03 schema has no ``revoked_at`` column, and
rather than reach back and change an approved schema, revoking removes the row.
That makes "unknown device" and "revoked device" the same state, which is the
right answer for the caller anyway: both mean *not registered*, and neither
should be distinguishable from outside.

The consequence is honest and worth stating: there is no revocation history, so
Pulse cannot later tell a user *when* they revoked a device. If that becomes a
requirement -- and for a trust-centred product it plausibly will -- it needs a
column, not a workaround here.

**What revocation does and does not do.** Deleting the record stops this
backend accepting the device on any subsequent request. It does not invalidate
the Supabase access token itself, which is a bearer credential that remains
cryptographically valid until it expires. Binding requests to a registered
device is what closes that window, which is why
:func:`ensure_device_registered` exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from app.auth.errors import DeviceNotRegisteredError
from app.common.database import AuthenticatedSession

#: Mirrors the ``devices_platform_valid`` constraint. Checked here so a bad
#: value produces a clear rejection instead of a database constraint error.
SUPPORTED_PLATFORMS: Final = ("android", "windows", "ios", "macos", "linux", "web")

MAX_DEVICE_NAME_LENGTH: Final = 120


@dataclass(frozen=True, slots=True)
class Device:
    """A registered device."""

    id: UUID
    platform: str
    device_name: str | None
    last_seen_at: datetime | None
    created_at: datetime


class DeviceRegistry:
    """Device records for one authenticated user.

    Takes a session, never a pool: the identity is fixed by the caller's
    session and cannot be widened from inside.
    """

    __slots__ = ("_session",)

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session

    async def register(
        self,
        *,
        platform: str,
        device_name: str | None = None,
        device_id: UUID | None = None,
    ) -> Device:
        """Register a device, or refresh an existing one.

        Passing a ``device_id`` the caller already owns updates that record and
        stamps ``last_seen_at``. An id belonging to someone else simply matches
        no row under RLS, so it registers a new device instead -- a guess at
        another user's device id gains nothing.
        """
        normalised_platform = _validate_platform(platform)
        name = _validate_device_name(device_name)

        if device_id is not None:
            row = await self._session.fetchrow(
                "update devices set device_name = coalesce($1, device_name), "
                "platform = $2, last_seen_at = now() "
                "where id = $3 and user_id = $4 "
                "returning id, platform, device_name, last_seen_at, created_at",
                name,
                normalised_platform,
                device_id,
                self._session.user_id,
            )
            if row is not None:
                return _to_device(row)

        row = await self._session.fetchrow(
            "insert into devices (user_id, platform, device_name, last_seen_at) "
            "values ($1, $2, $3, now()) "
            "returning id, platform, device_name, last_seen_at, created_at",
            self._session.user_id,
            normalised_platform,
            name,
        )
        if row is None:
            raise DeviceNotRegisteredError("Device could not be registered.")
        return _to_device(row)

    async def list_devices(self) -> list[Device]:
        """All devices belonging to the caller. RLS does the filtering."""
        rows = await self._session.fetch(
            "select id, platform, device_name, last_seen_at, created_at "
            "from devices order by created_at desc"
        )
        return [_to_device(row) for row in rows]

    async def revoke(self, device_id: UUID) -> None:
        """Revoke a device by deleting its record.

        Raises :class:`DeviceNotRegisteredError` when nothing was deleted --
        which covers both "already gone" and "belongs to someone else", because
        those must not be distinguishable.
        """
        result = await self._session.execute(
            "delete from devices where id = $1 and user_id = $2",
            device_id,
            self._session.user_id,
        )
        if result.strip().endswith("0"):
            raise DeviceNotRegisteredError("Device is not registered.")

    async def touch(self, device_id: UUID) -> None:
        """Record activity on a device the caller owns."""
        await self._session.execute(
            "update devices set last_seen_at = now() where id = $1 and user_id = $2",
            device_id,
            self._session.user_id,
        )

    async def ensure_device_registered(self, device_id: UUID) -> None:
        """Assert the device is still registered to the caller.

        This is what makes revocation take effect before the access token
        expires: the token stays cryptographically valid, but a request bound
        to a deleted device is refused.
        """
        exists = await self._session.fetchval(
            "select 1 from devices where id = $1 and user_id = $2",
            device_id,
            self._session.user_id,
        )
        if exists is None:
            raise DeviceNotRegisteredError("Device is not registered.")


class ProfileRegistry:
    """The caller's own profile row.

    A profile is created on first authenticated contact rather than by a
    database trigger, so profile creation goes through the same RLS policies as
    everything else and needs no elevated privilege.
    """

    __slots__ = ("_session",)

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session

    async def ensure_exists(self, *, locale: str | None = None) -> bool:
        """Create the profile if absent. Returns ``True`` when one was created.

        ``on conflict do nothing`` keeps two simultaneous first requests from
        racing into a duplicate-key error. The insert cannot create a profile
        for anyone else: the RLS ``WITH CHECK`` requires ``id`` to equal the
        authenticated identity.
        """
        row = await self._session.fetchrow(
            "insert into profiles (id, locale) values ($1, $2) "
            "on conflict (id) do nothing returning id",
            self._session.user_id,
            locale,
        )
        return row is not None


def _validate_platform(platform: str) -> str:
    normalised = platform.strip().lower()
    if normalised not in SUPPORTED_PLATFORMS:
        raise ValueError(f"Unsupported platform: {platform!r}")
    return normalised


def _validate_device_name(device_name: str | None) -> str | None:
    if device_name is None:
        return None
    trimmed = device_name.strip()
    if not trimmed:
        return None
    if len(trimmed) > MAX_DEVICE_NAME_LENGTH:
        raise ValueError("Device name is too long.")
    return trimmed


def _to_device(row: object) -> Device:
    mapping = dict(row)  # type: ignore[call-overload]
    return Device(
        id=mapping["id"],
        platform=mapping["platform"],
        device_name=mapping["device_name"],
        last_seen_at=mapping["last_seen_at"],
        created_at=mapping["created_at"],
    )


__all__ = [
    "MAX_DEVICE_NAME_LENGTH",
    "SUPPORTED_PLATFORMS",
    "Device",
    "DeviceRegistry",
    "ProfileRegistry",
]
