"""Permission Center.

Stores and enforces Pulse-level authorization. Every read and write goes
through :class:`AuthenticatedSession`, so row level security is the boundary
here as everywhere else -- no service-role credential is involved.

Server-side authorization is authoritative (Blueprint §9.1). The client may
display permission state and request changes, but it never decides.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from app.common.database import AuthenticatedSession
from app.telemetry.validation import TrustSignal, record_trust_signal
from app.permissions.capabilities import (
    Capability,
    PermissionDecision,
    PermissionScope,
    PermissionState,
    evaluate,
    is_available,
    purpose_of,
)
from app.permissions.errors import CapabilityUnavailableError

#: Scope used when a caller does not specify one.
DEFAULT_SCOPE: Final = PermissionScope.GLOBAL


@dataclass(frozen=True, slots=True)
class PermissionRecord:
    """One capability's stored authorization, plus what it is for."""

    capability: Capability
    scope: PermissionScope
    state: PermissionState
    granted_at: datetime | None
    updated_at: datetime | None
    purpose: str
    available: bool


class PermissionCenter:
    """Permission state for one authenticated user."""

    __slots__ = ("_session",)

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    async def get_state(
        self, capability: Capability, scope: PermissionScope = DEFAULT_SCOPE
    ) -> PermissionState | None:
        """Stored state, or ``None`` when no row exists.

        ``None`` is meaningful and must not be collapsed into ``DENIED`` here:
        the caller distinguishes "never asked" from "asked and refused", and
        :func:`evaluate` treats both as a denial anyway.
        """
        value = await self._session.fetchval(
            "select state from permissions "
            "where user_id = $1 and capability = $2 and scope = $3",
            self._session.user_id,
            capability.value,
            scope.value,
        )
        return PermissionState(value) if value is not None else None

    async def check(
        self, capability: Capability, scope: PermissionScope = DEFAULT_SCOPE
    ) -> PermissionDecision:
        """Evaluate a capability. This is the server-side authorization check."""
        return evaluate(capability, await self.get_state(capability, scope))

    async def list_all(self) -> list[PermissionRecord]:
        """Every capability, including ones with no stored row.

        Capabilities the user has never touched are reported as ``DENIED``
        rather than omitted, so the Permission Center can show a complete and
        honest picture instead of an incomplete one.
        """
        rows = await self._session.fetch(
            "select capability, scope, state, granted_at, updated_at "
            "from permissions where user_id = $1",
            self._session.user_id,
        )
        stored = {
            (row["capability"], row["scope"]): row
            for row in rows
            if row["capability"] in set(Capability)
        }

        records: list[PermissionRecord] = []
        for capability in Capability:
            row = stored.get((capability.value, DEFAULT_SCOPE.value))
            records.append(
                PermissionRecord(
                    capability=capability,
                    scope=DEFAULT_SCOPE,
                    state=(
                        PermissionState(row["state"])
                        if row is not None
                        else PermissionState.DENIED
                    ),
                    granted_at=row["granted_at"] if row is not None else None,
                    updated_at=row["updated_at"] if row is not None else None,
                    purpose=purpose_of(capability),
                    available=is_available(capability),
                )
            )
        return records

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    async def set_state(
        self,
        capability: Capability,
        state: PermissionState,
        scope: PermissionScope = DEFAULT_SCOPE,
    ) -> PermissionRecord:
        """Grant, deny, pause or resume a capability.

        Granting a capability that has no implementation is refused. Storing
        ``ALWAYS`` for Vision would be a lie to the user and a row that a future
        bug could act on, so it is rejected at the boundary rather than stored
        and ignored.

        ``granted_at`` is set only for granting states, which is what the
        ``permissions_granted_at_consistent`` constraint requires.
        """
        if state in (PermissionState.SESSION, PermissionState.ALWAYS) and not is_available(
            capability
        ):
            raise CapabilityUnavailableError(
                f"{capability.value} is not available in this version."
            )

        granted_at_sql = (
            "now()" if state is not PermissionState.DENIED else "null"
        )
        row = await self._session.fetchrow(
            f"""
            insert into permissions (user_id, capability, scope, state, granted_at)
            values ($1, $2, $3, $4, {granted_at_sql})
            on conflict (user_id, capability, scope) do update
              set state = excluded.state,
                  granted_at = excluded.granted_at
            returning capability, scope, state, granted_at, updated_at
            """,  # noqa: S608 - granted_at_sql is a literal chosen from two constants
            self._session.user_id,
            capability.value,
            scope.value,
            state.value,
        )
        if row is None:  # pragma: no cover - insert..returning always yields a row
            raise RuntimeError("Permission update returned no row.")

        # Trust is measured by what people withdraw, not by what they say.
        record_trust_signal(
            TrustSignal.PERMISSION_REVOKED
            if state is PermissionState.DENIED
            else TrustSignal.PERMISSION_GRANTED
        )
        return _to_record(row)

    async def revoke(
        self, capability: Capability, scope: PermissionScope = DEFAULT_SCOPE
    ) -> PermissionRecord:
        """Revoke a capability. Equivalent to setting ``DENIED``."""
        return await self.set_state(capability, PermissionState.DENIED, scope)

    async def pause_all(self) -> int:
        """Emergency stop: pause every currently granted capability.

        Product Specification v0.6 requires a single control that disables
        everything. Pausing rather than denying keeps the fact that something
        *was* granted, which is the difference between "stop now" and "forget
        that I ever agreed".

        Returns the number of capabilities paused.
        """
        rows = await self._session.fetch(
            "update permissions set state = $1 "
            "where user_id = $2 and state = any($3::text[]) "
            "returning capability",
            PermissionState.PAUSED.value,
            self._session.user_id,
            [PermissionState.SESSION.value, PermissionState.ALWAYS.value],
        )

        if rows:
            # The emergency control. Only a signal when it actually paused
            # something -- pausing when nothing was granted says nothing.
            record_trust_signal(TrustSignal.ALL_PAUSED)
        return len(rows)

    async def resume_all(self) -> int:
        """Lift a pause, restoring paused capabilities to ``SESSION``.

        Deliberately restores the **weaker** of the two states a paused
        capability could have held. The schema does not record what a
        permission was before it was paused, so a faithful restore is not
        possible; given that, under-granting is the only safe direction. An
        ``ALWAYS`` permission comes back as ``SESSION`` and the user re-confirms
        it, whereas the reverse would silently upgrade a one-session grant into
        a permanent one.

        Restoring the prior state faithfully needs a column to remember it.
        Recorded as a future requirement rather than worked around here.
        """
        rows = await self._session.fetch(
            "update permissions set state = $1, granted_at = now() "
            "where user_id = $2 and state = $3 returning capability",
            PermissionState.SESSION.value,
            self._session.user_id,
            PermissionState.PAUSED.value,
        )
        return len(rows)

    async def expire_session_grants(self) -> int:
        """Drop ``SESSION`` grants, called when a new session is established.

        This is what makes ``SESSION`` mean anything. The schema has no column
        tying a grant to a particular session, so the boundary is drawn at
        session establishment: a grant made for "this session" does not survive
        into the next one.

        The limitation worth stating: a grant persists until the client next
        calls ``POST /v1/auth/session``. A client that never calls it again
        keeps the grant alive longer than the name suggests.
        """
        rows = await self._session.fetch(
            "update permissions set state = $1, granted_at = null "
            "where user_id = $2 and state = $3 returning capability",
            PermissionState.DENIED.value,
            self._session.user_id,
            PermissionState.SESSION.value,
        )
        return len(rows)


def _to_record(row: object) -> PermissionRecord:
    mapping = dict(row)  # type: ignore[call-overload]
    capability = Capability(mapping["capability"])
    return PermissionRecord(
        capability=capability,
        scope=PermissionScope(mapping["scope"]),
        state=PermissionState(mapping["state"]),
        granted_at=mapping["granted_at"],
        updated_at=mapping["updated_at"],
        purpose=purpose_of(capability),
        available=is_available(capability),
    )


__all__ = ["DEFAULT_SCOPE", "PermissionCenter", "PermissionRecord"]
