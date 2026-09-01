"""Permission errors."""

from __future__ import annotations

from app.permissions.capabilities import Capability, DecisionReason


class PermissionError_(Exception):
    """Base class for permission failures."""


class CapabilityUnavailableError(PermissionError_):
    """A capability with no implementation was asked to be granted.

    Maps to HTTP 409. Storing a grant for something that does not exist would
    tell the user a comforting untruth and leave a row a future bug could act
    on.
    """


class CapabilityNotGrantedError(PermissionError_):
    """A protected operation was attempted without permission.

    Maps to HTTP 403. Carries the capability and the reason so the client can
    explain what to do -- Pulse asks rather than failing silently.
    """

    def __init__(self, capability: Capability, reason: DecisionReason) -> None:
        self.capability = capability
        self.reason = reason
        super().__init__(f"{capability.value} is not permitted ({reason.value}).")


__all__ = [
    "CapabilityNotGrantedError",
    "CapabilityUnavailableError",
    "PermissionError_",
]
