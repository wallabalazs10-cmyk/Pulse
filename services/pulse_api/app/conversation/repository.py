"""Conversation persistence.

Every read and write goes through :class:`AuthenticatedSession`, so row level
security is the ownership boundary here as everywhere else. No query in this
module trusts a client-supplied identity: ``user_id`` always comes from the
session, never from a request body.

**Persistence ordering.** A turn references its content, so content is written
first and the turn second, inside one transaction. The foreign key is
``DEFERRABLE INITIALLY DEFERRED``, so the order is not strictly forced by the
database — but writing content first means a crash between the two statements
leaves an orphaned content row rather than a turn pointing at nothing, and the
TASK 03 cleanup trigger is built for exactly that direction.

**Idempotency without a new table.** Blueprint §19 asks write endpoints to be
idempotent where practical. Rather than inventing an idempotency-key table, the
client supplies the turn's UUID. The primary key then *is* the idempotency key:
a replayed request either finds the existing row and returns it, or loses the
insert race and aborts its transaction, leaving nothing behind. Durable across
replicas and restarts, because the guarantee lives in the database rather than
in a process cache.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from app.common.database import AuthenticatedSession
from app.conversation.errors import ConversationNotFoundError

#: Roles the schema accepts (``conversation_turns_role_valid``).
USER_ROLE = "user"
ASSISTANT_ROLE = "assistant"
SYSTEM_ROLE = "system"

MAX_CONTENT_LENGTH = 32_000


@dataclass(frozen=True, slots=True)
class Conversation:
    id: UUID
    title: str | None
    started_at: datetime
    last_activity_at: datetime


@dataclass(frozen=True, slots=True)
class Turn:
    id: UUID
    conversation_id: UUID
    role: str
    content: str
    language: str | None
    created_at: datetime


class ConversationRepository:
    """Conversations, turns and contents for one authenticated user."""

    __slots__ = ("_session",)

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Conversations
    # ------------------------------------------------------------------
    async def create(self, *, title: str | None = None) -> Conversation:
        row = await self._session.fetchrow(
            "insert into conversations (user_id, title) values ($1, $2) "
            "returning id, title, started_at, last_activity_at",
            self._session.user_id,
            _clean_title(title),
        )
        if row is None:  # pragma: no cover - insert..returning always yields
            raise RuntimeError("Conversation insert returned no row.")
        return _to_conversation(row)

    async def get(self, conversation_id: UUID) -> Conversation:
        """Fetch a conversation.

        Raises :class:`ConversationNotFoundError` when it does not exist *or*
        belongs to someone else. RLS makes those the same query result, and
        they must stay the same answer — otherwise the endpoint becomes a way
        to probe for other people's conversation ids.
        """
        row = await self._session.fetchrow(
            "select id, title, started_at, last_activity_at from conversations where id = $1",
            conversation_id,
        )
        if row is None:
            raise ConversationNotFoundError("Conversation not found.")
        return _to_conversation(row)

    async def list_conversations(self, *, limit: int = 50) -> list[Conversation]:
        rows = await self._session.fetch(
            "select id, title, started_at, last_activity_at from conversations "
            "order by last_activity_at desc limit $1",
            min(max(limit, 1), 200),
        )
        return [_to_conversation(row) for row in rows]

    # ------------------------------------------------------------------
    # Turns
    # ------------------------------------------------------------------
    async def find_turn(self, turn_id: UUID) -> Turn | None:
        """Look up a turn by id, for idempotent replay."""
        row = await self._session.fetchrow(
            "select t.id, t.conversation_id, t.role, c.content, t.language, t.created_at "
            "from conversation_turns t "
            "join conversation_contents c on c.id = t.content_ref "
            "where t.id = $1",
            turn_id,
        )
        return _to_turn(row) if row is not None else None

    async def append_turn(
        self,
        *,
        conversation_id: UUID,
        role: str,
        content: str,
        language: str | None = None,
        turn_id: UUID | None = None,
    ) -> Turn:
        """Write one turn and its content, then touch the conversation.

        The caller must already hold a transaction (the authenticated session
        opens one), so all three statements commit or none do. A partially
        written turn is not a state this system can be in.
        """
        text = _validate_content(content)

        # Ownership is asserted explicitly as well as by RLS. The insert would
        # be refused anyway, but failing here gives a 404 instead of a
        # constraint error.
        await self.get(conversation_id)

        content_row = await self._session.fetchrow(
            "insert into conversation_contents (user_id, content, content_type, language) "
            "values ($1, $2, 'text', $3) returning id",
            self._session.user_id,
            text,
            language,
        )
        if content_row is None:  # pragma: no cover
            raise RuntimeError("Content insert returned no row.")
        content_id = dict(content_row)["id"]

        if turn_id is None:
            turn_row = await self._session.fetchrow(
                "insert into conversation_turns "
                "(user_id, conversation_id, role, content_ref, language) "
                "values ($1, $2, $3, $4, $5) "
                "returning id, conversation_id, role, language, created_at",
                self._session.user_id,
                conversation_id,
                role,
                content_id,
                language,
            )
        else:
            turn_row = await self._session.fetchrow(
                "insert into conversation_turns "
                "(id, user_id, conversation_id, role, content_ref, language) "
                "values ($1, $2, $3, $4, $5, $6) "
                "returning id, conversation_id, role, language, created_at",
                turn_id,
                self._session.user_id,
                conversation_id,
                role,
                content_id,
                language,
            )
        if turn_row is None:  # pragma: no cover
            raise RuntimeError("Turn insert returned no row.")

        await self._session.execute(
            "update conversations set last_activity_at = now() where id = $1",
            conversation_id,
        )

        mapping = dict(turn_row)
        return Turn(
            id=mapping["id"],
            conversation_id=mapping["conversation_id"],
            role=mapping["role"],
            content=text,
            language=mapping["language"],
            created_at=mapping["created_at"],
        )

    async def list_recent_turns(self, conversation_id: UUID, *, limit: int = 20) -> list[Turn]:
        """The most recent turns, returned oldest-first.

        Ordered **descending in SQL** and reversed in Python, which is the only
        way to get the tail of a conversation. Fetching ascending with a limit
        returns the *oldest* rows, so a caller slicing ``[-20:]`` off that gets
        the twenty oldest-of-the-first-hundred and never sees anything recent
        once a conversation passes the limit.

        Reversed after fetching because a model reads a conversation forwards,
        and handing it the tail backwards is a subtle corruption of meaning.

        ``sequence`` breaks ties between turns that share a ``created_at``
        (``now()`` is the transaction start time, so turns written in one
        transaction share it), which makes the order total and the reversal
        well defined.
        """
        await self.get(conversation_id)
        rows = await self._session.fetch(
            "select t.id, t.conversation_id, t.role, c.content, t.language, "
            "t.created_at "
            "from conversation_turns t "
            "join conversation_contents c on c.id = t.content_ref "
            "where t.conversation_id = $1 "
            "order by t.created_at desc, t.sequence desc limit $2",
            conversation_id,
            min(max(limit, 1), 500),
        )
        return [_to_turn(dict(row)) for row in reversed(rows)]

    async def list_turns(self, conversation_id: UUID, *, limit: int = 100) -> list[Turn]:
        """Turns in order. Ownership is enforced by RLS on both tables."""
        await self.get(conversation_id)
        rows = await self._session.fetch(
            "select t.id, t.conversation_id, t.role, c.content, t.language, t.created_at "
            "from conversation_turns t "
            "join conversation_contents c on c.id = t.content_ref "
            "where t.conversation_id = $1 "
            "order by t.created_at asc, t.sequence asc limit $2",
            conversation_id,
            min(max(limit, 1), 500),
        )
        return [_to_turn(row) for row in rows]


def _validate_content(content: str) -> str:
    text = content.strip()
    if not text:
        raise ValueError("Turn content cannot be empty.")
    if len(text) > MAX_CONTENT_LENGTH:
        raise ValueError("Turn content is too long.")
    return text


def _clean_title(title: str | None) -> str | None:
    if title is None:
        return None
    trimmed = title.strip()
    # The schema constrains the length; trimming here gives a clear error
    # instead of a constraint violation.
    return trimmed[:200] or None


def _to_conversation(row: object) -> Conversation:
    mapping = dict(row)  # type: ignore[call-overload]
    return Conversation(
        id=mapping["id"],
        title=mapping["title"],
        started_at=mapping["started_at"],
        last_activity_at=mapping["last_activity_at"],
    )


def _to_turn(row: object) -> Turn:
    mapping = dict(row)  # type: ignore[call-overload]
    return Turn(
        id=mapping["id"],
        conversation_id=mapping["conversation_id"],
        role=mapping["role"],
        content=mapping["content"],
        language=mapping["language"],
        created_at=mapping["created_at"],
    )


__all__ = [
    "ASSISTANT_ROLE",
    "MAX_CONTENT_LENGTH",
    "SYSTEM_ROLE",
    "USER_ROLE",
    "Conversation",
    "ConversationRepository",
    "Turn",
]
