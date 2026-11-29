"""Export and delete a person's own data.

Two things a product that remembers people owes them: a copy of what it holds,
and a way to make it let go.

**Everything goes through the caller's own database session**, so row level
security is the ownership boundary here as everywhere else. Nothing in this
module takes a user id from a request, and nothing can read or delete another
person's rows: the same query in another person's session returns theirs.

**What an export contains.** Conversations with their turns, the long-term
memories that have not been deleted, and the permission choices. Not contained:
embedding vectors (derived, meaningless to a person, and 1536 numbers per
memory), the record of a deleted memory (deletion purges its content by design;
only an empty tombstone remains), and anything other people's sessions hold.

**What a deletion covers.** All conversations. Deleting a conversation removes
its turns, and the content rows behind them go with the turn (the lifecycle
trigger from migration 20260818000400), so nothing unreachable is left. Memories
already have their own "delete all" route and are not duplicated here. Deleting
the *account* is one call to ``pulse_auth.delete_own_account()``: the database
removes the profile (and, through ON DELETE CASCADE, everything the person
owns) and then the sign-in, using only the identity of the caller's own session.
"""

from __future__ import annotations

from typing import Any, Final

from app.common.database import AuthenticatedSession

#: Bumped when the shape of the export changes, so a file kept for years stays
#: interpretable.
EXPORT_VERSION: Final = 1

#: Upper bound on turns in one export. An export that cannot be bounded cannot
#: be served; when it is hit the export says so rather than quietly stopping.
MAX_EXPORT_TURNS: Final = 100_000


class PrivacyService:
    """Export and deletion for one authenticated user."""

    __slots__ = ("_session",)

    def __init__(self, session: AuthenticatedSession) -> None:
        self._session = session

    async def export(self) -> dict[str, Any]:
        """Everything Pulse holds about the caller, as plain data."""
        conversations = await self._session.fetch(
            "select id, title, started_at, last_activity_at from conversations "
            "order by started_at, id"
        )
        # One more than the bound, so "exactly the limit" and "more than the
        # limit" can be told apart.
        turns = await self._session.fetch(
            "select t.id, t.conversation_id, t.role, c.content, t.language, t.created_at "
            "from conversation_turns t "
            "join conversation_contents c on c.id = t.content_ref "
            "order by t.created_at, t.id limit $1",
            MAX_EXPORT_TURNS + 1,
        )
        memories = await self._session.fetch(
            "select id, category, title, summary, source_type, tags, importance, "
            "confidence, confirmation_state, expires_at, created_at, updated_at, revision "
            "from memories where deleted_at is null order by created_at, id"
        )
        permissions = await self._session.fetch(
            "select capability, scope, state, granted_at, updated_at from permissions "
            "order by capability, scope"
        )

        turns_truncated = len(turns) > MAX_EXPORT_TURNS
        kept = turns[:MAX_EXPORT_TURNS]
        by_conversation: dict[Any, list[dict[str, Any]]] = {}
        for row in kept:
            record = dict(row)
            by_conversation.setdefault(record.pop("conversation_id"), []).append(record)

        return {
            "export_version": EXPORT_VERSION,
            "conversations": [
                {**dict(row), "turns": by_conversation.get(dict(row)["id"], [])}
                for row in conversations
            ],
            "turns_truncated": turns_truncated,
            "memories": [dict(row) for row in memories],
            "permissions": [dict(row) for row in permissions],
        }

    async def delete_conversations(self) -> int:
        """Delete every conversation the caller has. Returns how many."""
        status = await self._session.execute("delete from conversations")
        return _affected(status)

    async def delete_account(self) -> None:
        """Delete the caller's account and everything it owns. Cannot be undone.

        Takes no id: the function deletes whoever the session is authenticated as,
        so there is no way to ask it to delete someone else.
        """
        await self._session.execute("select pulse_auth.delete_own_account()")


def _affected(status: str) -> int:
    """The row count in a command tag such as ``DELETE 3``; zero if unreadable."""
    tail = status.rsplit(" ", 1)[-1]
    return int(tail) if tail.isdecimal() else 0


__all__ = ["EXPORT_VERSION", "MAX_EXPORT_TURNS", "PrivacyService"]
