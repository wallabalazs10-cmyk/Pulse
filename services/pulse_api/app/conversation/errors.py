"""Conversation errors."""

from __future__ import annotations


class ConversationError(Exception):
    """Base class."""


class ConversationNotFoundError(ConversationError):
    """The conversation does not exist, or belongs to someone else.

    Deliberately one error for both. Row level security makes them the same
    query result, and they must stay the same answer -- otherwise the endpoint
    becomes a way to probe for other people's conversation ids.
    """


class TurnAlreadyExistsError(ConversationError):
    """A turn with this id was already written.

    Not a failure: it means the client replayed a request. The caller returns
    the existing turn rather than creating a second one.
    """


__all__ = [
    "ConversationError",
    "ConversationNotFoundError",
    "TurnAlreadyExistsError",
]
