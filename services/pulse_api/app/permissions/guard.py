"""Server-side permission enforcement for routes.

Later tasks protect their operations with this. It exists in TASK 05 so that
every capability-using task from TASK 08 onward has one obvious way to enforce
authorization, rather than each inventing its own check.

Usage:

    @router.post("/v1/voice/session")
    async def open_voice_session(
        _: PermissionDecision = Depends(requires(Capability.MICROPHONE)),
    ) -> ...:

The dependency raises 403 before the route body runs. A protected capability
therefore fails closed even if the handler forgets to check -- the handler
never executes.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, HTTPException, status

from app.api.dependencies import get_authenticated_session
from app.common.database import AuthenticatedSession
from app.permissions.capabilities import (
    Capability,
    PermissionDecision,
    PermissionScope,
)
from app.permissions.service import DEFAULT_SCOPE, PermissionCenter


def requires(
    capability: Capability, scope: PermissionScope = DEFAULT_SCOPE
) -> Callable[..., Coroutine[Any, Any, PermissionDecision]]:
    """Build a dependency that enforces ``capability``.

    The 403 body names the capability and the reason, because the user needs to
    know *which* permission to grant. That is not an information leak: the
    caller is already authenticated and it is their own permission state.
    """

    async def dependency(
        session: AuthenticatedSession = Depends(get_authenticated_session),
    ) -> PermissionDecision:
        decision = await PermissionCenter(session).check(capability, scope)
        if not decision.allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "error": "PERMISSION_REQUIRED",
                    "capability": capability.value,
                    "reason": decision.reason.value,
                },
            )
        return decision

    return dependency


__all__ = ["requires"]
