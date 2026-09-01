"""Voice errors.

Every failure carries a :class:`VoiceUnavailability`, so the caller always
knows the reason and whether retrying could help. There is no bare "voice
error" that could be mistaken for silence.
"""

from __future__ import annotations

from app.voice.contracts import VoiceUnavailability, VoiceUnavailableReason


class VoiceError(Exception):
    """Base class."""


class VoiceUnavailableError(VoiceError):
    """Speech handling could not proceed.

    Raised rather than yielding an empty transcript. Silence is a real
    observation -- the user said nothing. An outage means we do not know what
    they said. Answering the first as if it were the second is how an assistant
    responds to a question it never heard.
    """

    def __init__(self, unavailability: VoiceUnavailability) -> None:
        self.unavailability = unavailability
        super().__init__(f"{unavailability.reason.value}: {unavailability.detail}")

    @property
    def retryable(self) -> bool:
        return self.unavailability.retryable

    @property
    def user_message(self) -> str:
        return self.unavailability.user_message

    @classmethod
    def of(
        cls,
        reason: VoiceUnavailableReason,
        detail: str,
        *,
        retryable: bool = False,
        user_message: str | None = None,
    ) -> VoiceUnavailableError:
        return cls(
            VoiceUnavailability(
                reason=reason,
                detail=detail,
                retryable=retryable,
                **({"user_message": user_message} if user_message else {}),
            )
        )


class InvalidVoiceStateError(VoiceError):
    """An operation was attempted from a state that does not allow it.

    Raised rather than tolerated, for the same reason the Brain rejects invalid
    transitions: a session that silently accepts an unexpected move is not a
    lifecycle, and the states exist to make the microphone indicator honest.
    """

    def __init__(self, current: object, requested: object) -> None:
        self.current = current
        self.requested = requested
        super().__init__(f"Cannot move from {current} to {requested}.")


__all__ = ["InvalidVoiceStateError", "VoiceError", "VoiceUnavailableError"]
