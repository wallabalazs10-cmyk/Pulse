"""Keeping an interpreted conversation, when the person asks (M13.2).

Interpreting writes nothing. The words of two people talking are not something
Pulse keeps unless one of them says so, and "save" is that saying: until it
arrives the session holds the exchanges in memory (:class:`ExchangeLog`) and
nothing else.

**What a save writes.** One conversation, titled with the languages
("Tolmácsolás · hu↔de"), and for each exchange two turns: what was said
(role ``user``, in the language it was said in) and its translation (role
``assistant``, in the language it was translated into). Only the conversation tables are touched --
no memory, no embedding, no intent: a translation is saved as a record, never
learned from.

**One transaction, and a save is repeatable.** Everything a save writes
commits together or not at all, and the log forgets the exchanges only after
the commit. A second save adds what was said since to the *same* conversation.
"""

from __future__ import annotations

from typing import Final, Protocol
from uuid import UUID

from app.common.database import Database
from app.conversation.repository import (
    ASSISTANT_ROLE,
    MAX_CONTENT_LENGTH,
    USER_ROLE,
    ConversationRepository,
)
from app.language.messages import message
from app.voice.interpreter import ExchangeBatch, InterpreterSettings

#: The longest title the schema accepts is 200; this stays well inside it.
_MAX_TITLE: Final = 120


class TranscriptSaver(Protocol):
    """Writes a batch of exchanges for one user and returns the conversation."""

    async def save(self, user_id: UUID, title: str, batch: ExchangeBatch) -> UUID: ...


def conversation_title(settings: InterpreterSettings) -> str:
    """The title, e.g. 'Interpreting · hu↔de', in the phone owner's language."""
    label = message("interpreter_title", settings.self_language)
    if settings.partner_language is None:
        return label
    pair = f"{settings.self_language}↔{settings.partner_language}"
    return f"{label} · {pair}"[:_MAX_TITLE]


class DatabaseTranscriptSaver:
    """Saves through the conversation repository, under the caller's own RLS."""

    __slots__ = ("_database",)

    def __init__(self, database: Database) -> None:
        self._database = database

    async def save(self, user_id: UUID, title: str, batch: ExchangeBatch) -> UUID:
        async with self._database.authenticated_session(user_id) as session:
            repository = ConversationRepository(session)
            if batch.conversation_id is not None:
                # Ownership is re-checked, not assumed: an id held in memory is
                # still a request to write into that conversation.
                conversation_id = (await repository.get(batch.conversation_id)).id
            else:
                conversation_id = (await repository.create(title=title)).id

            for exchange in batch.exchanges:
                original = exchange.original.strip()[:MAX_CONTENT_LENGTH]
                translation = exchange.translation.strip()[:MAX_CONTENT_LENGTH]
                if not original or not translation:
                    continue
                await repository.append_turn(
                    conversation_id=conversation_id,
                    role=USER_ROLE,
                    content=original,
                    language=exchange.source_language,
                )
                await repository.append_turn(
                    conversation_id=conversation_id,
                    role=ASSISTANT_ROLE,
                    content=translation,
                    language=exchange.target_language,
                )
            return conversation_id


__all__ = [
    "DatabaseTranscriptSaver",
    "TranscriptSaver",
    "conversation_title",
]
