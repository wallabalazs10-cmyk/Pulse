"""Database access layer.

The one rule this module exists to enforce: **user data is only ever reachable
through an authenticated session**.

Row Level Security is set per transaction. The backend connects as its own
database user, then assumes the ``authenticated`` role and sets the JWT claim
for the duration of one transaction, so ``pulse_auth.current_user_id()``
resolves and every policy applies. ``SET LOCAL`` is transaction-scoped: a query
issued outside that transaction runs with no claim and, because
``user_id = NULL`` is never true, sees nothing -- but it also runs *without the
authenticated role*, which is the dangerous case if the connecting user were
ever privileged. Rather than rely on getting that right every time, the raw
connection is never handed out: the only way to obtain something you can query
with is :meth:`Database.authenticated_session`, and it requires a user id.

Compatible with transaction-mode pooling (Supavisor, PgBouncer): all state is
set with ``SET LOCAL`` inside an explicit transaction and is discarded at
commit, so no session state leaks between pooled clients.

TASK 03 provides the boundary only. Repositories, and the request dependency
that supplies the authenticated identity, arrive with TASK 04.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import TracebackType
from typing import Any, Final, cast
from uuid import UUID

import asyncpg

from app.common.config import Settings

#: Role assumed for user-data access. Must not own the tables and must not have
#: BYPASSRLS, or policies would be silently skipped.
AUTHENTICATED_ROLE: Final = "authenticated"

#: Claim key read by ``pulse_auth.current_user_id()``.
_JWT_CLAIMS_SETTING: Final = "request.jwt.claims"


class DatabaseNotConfiguredError(RuntimeError):
    """``DATABASE_URL`` is absent, so no connection can be established."""


class UnauthenticatedQueryError(RuntimeError):
    """A protected query was attempted without an authenticated identity.

    Raised instead of quietly returning an empty result, because an empty
    result looks like "this user has no data" rather than "this code forgot to
    establish an identity".
    """


class AuthenticatedSession:
    """A database connection scoped to exactly one authenticated user.

    Cannot be constructed without a user id, and cannot outlive the transaction
    it was created in. Repositories take one of these; they never take a raw
    connection or a pool.
    """

    __slots__ = ("_connection", "_user_id")

    def __init__(self, connection: asyncpg.Connection[Any], user_id: UUID) -> None:
        self._connection = connection
        self._user_id = user_id

    @property
    def user_id(self) -> UUID:
        """Identity every query in this session runs as."""
        return self._user_id

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        """Run a query. RLS restricts the result to this user's rows."""
        return await self._connection.fetch(query, *args)

    async def fetchrow(self, query: str, *args: Any) -> asyncpg.Record | None:
        return await self._connection.fetchrow(query, *args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        return await self._connection.fetchval(query, *args)

    async def execute(self, query: str, *args: Any) -> str:
        return await self._connection.execute(query, *args)

    async def verify_identity(self) -> UUID | None:
        """Ask the database who it thinks the caller is.

        Used by the security tests to prove the claim actually reached the
        connection rather than being assumed.
        """
        value = await self._connection.fetchval("select pulse_auth.current_user_id()")
        return UUID(str(value)) if value is not None else None


class Database:
    """Connection pool and the authenticated session boundary."""

    __slots__ = ("_pool", "_settings")

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._pool: asyncpg.Pool[Any] | None = None

    # -- lifecycle -----------------------------------------------------
    async def connect(self, *, min_size: int = 1, max_size: int = 10) -> None:
        """Open the pool. Called once at application startup."""
        if self._pool is not None:
            return
        dsn = self._settings.database_url
        if dsn is None or not dsn.get_secret_value().strip():
            raise DatabaseNotConfiguredError(
                "DATABASE_URL is not configured. See docs/environments.md."
            )
        self._pool = await asyncpg.create_pool(
            dsn=dsn.get_secret_value(),
            min_size=min_size,
            max_size=max_size,
            # Transaction-mode poolers (Supavisor, PgBouncer) hand each statement
            # to a different server connection, so asyncpg's prepared-statement
            # cache raises "prepared statement ... already exists". No cache.
            statement_cache_size=0,
        )

    async def disconnect(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @property
    def is_connected(self) -> bool:
        return self._pool is not None

    async def __aenter__(self) -> Database:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.disconnect()

    # -- the only way to reach user data --------------------------------
    @asynccontextmanager
    async def authenticated_session(
        self, user_id: UUID | None
    ) -> AsyncIterator[AuthenticatedSession]:
        """Open a transaction bound to ``user_id`` and yield a session.

        Everything inside runs under RLS as that user. On leaving the block the
        transaction commits (or rolls back on error) and all ``SET LOCAL`` state
        is discarded -- which is what makes this safe under transaction-mode
        pooling.

        Raises :class:`UnauthenticatedQueryError` when ``user_id`` is ``None``,
        so a missing identity fails loudly at the boundary instead of producing
        an empty result set deeper in the call stack.
        """
        if user_id is None:
            raise UnauthenticatedQueryError(
                "A protected user-data query requires an authenticated identity."
            )
        if self._pool is None:
            raise DatabaseNotConfiguredError("Database pool is not connected.")

        async with self._pool.acquire() as proxy:
            # The pool hands out a proxy that forwards every Connection method;
            # typed as the connection it stands for.
            connection = cast("asyncpg.Connection[Any]", proxy)
            async with connection.transaction():
                await _apply_authenticated_context(connection, user_id)
                yield AuthenticatedSession(connection, user_id)

    @asynccontextmanager
    async def privileged_session(self, reason: str) -> AsyncIterator[asyncpg.Connection[Any]]:
        """Escape hatch for explicitly privileged operations.

        Runs **without** an authenticated identity, so RLS policies match no
        rows unless the connecting role bypasses them. Reserved for migrations,
        scheduled maintenance and cross-user administrative work.

        ``reason`` is required and unused on purpose: it forces every call site
        to state its justification in code, and makes the whole set greppable
        during security review. Never call this from a request path.
        """
        if self._pool is None:
            raise DatabaseNotConfiguredError("Database pool is not connected.")
        del reason
        async with self._pool.acquire() as proxy:
            connection = cast("asyncpg.Connection[Any]", proxy)  # as above
            async with connection.transaction():
                yield connection


async def _apply_authenticated_context(connection: asyncpg.Connection[Any], user_id: UUID) -> None:
    """Assume the authenticated role and publish the identity claim.

    Order matters: the claim is set first, then the role is assumed. Both use
    ``SET LOCAL``, so both are reverted at the end of the transaction.

    The claim is passed as a bound parameter to ``set_config`` rather than
    interpolated into SQL. ``SET LOCAL`` cannot take parameters, and building
    that string by hand is how injection gets in.
    """
    claims = json.dumps({"sub": str(user_id), "role": AUTHENTICATED_ROLE})
    await connection.execute("select set_config($1, $2, true)", _JWT_CLAIMS_SETTING, claims)
    await connection.execute(f"set local role {AUTHENTICATED_ROLE}")


__all__ = [
    "AUTHENTICATED_ROLE",
    "AuthenticatedSession",
    "Database",
    "DatabaseNotConfiguredError",
    "UnauthenticatedQueryError",
]
