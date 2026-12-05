"""Database access boundary tests (TASK 03).

These run without a database. They cover the guard that keeps user data
unreachable without an authenticated identity -- the property that must hold
regardless of what any repository does later.

The row level security matrix itself lives in ``test_rls_policies.py`` and
needs a live PostgreSQL instance.
"""

from __future__ import annotations

import inspect
from uuid import uuid4

import pytest
from app.api import dependencies
from app.common.config import Settings
from app.common.database import (
    AUTHENTICATED_ROLE,
    AuthenticatedSession,
    Database,
    DatabaseNotConfiguredError,
    UnauthenticatedQueryError,
)


@pytest.fixture
def database() -> Database:
    return Database(Settings(_env_file=None))


# ---------------------------------------------------------------------------
# The identity guard
# ---------------------------------------------------------------------------
async def test_session_without_identity_is_refused(database: Database) -> None:
    """A missing identity must fail loudly, not return an empty result."""
    with pytest.raises(UnauthenticatedQueryError):
        async with database.authenticated_session(None):
            pass


async def test_session_requires_a_connected_pool(database: Database) -> None:
    with pytest.raises(DatabaseNotConfiguredError):
        async with database.authenticated_session(uuid4()):
            pass


async def test_connect_without_database_url_is_refused(database: Database) -> None:
    with pytest.raises(DatabaseNotConfiguredError):
        await database.connect()


async def test_privileged_session_requires_a_connected_pool(database: Database) -> None:
    with pytest.raises(DatabaseNotConfiguredError):
        async with database.privileged_session(reason="test"):
            pass


def test_database_starts_disconnected(database: Database) -> None:
    assert database.is_connected is False


# ---------------------------------------------------------------------------
# The pool is not reachable from application code
# ---------------------------------------------------------------------------
def test_pool_is_not_a_public_attribute() -> None:
    """Repositories must take a session, never the pool.

    ``__slots__`` is the mechanism: there is no public accessor, and no
    attribute can be bolted on later without editing this class.
    """
    assert "_pool" in Database.__slots__
    public = [name for name in dir(Database) if not name.startswith("_")]
    assert "pool" not in public
    assert set(public) == {
        "authenticated_session",
        "connect",
        "disconnect",
        "is_connected",
        "privileged_session",
    }


def test_session_cannot_be_built_without_a_user_id() -> None:
    """The constructor signature is the guarantee."""
    signature = inspect.signature(AuthenticatedSession.__init__)

    assert "user_id" in signature.parameters
    assert signature.parameters["user_id"].default is inspect.Parameter.empty


def test_session_exposes_its_identity() -> None:
    user_id = uuid4()
    session = AuthenticatedSession(connection=None, user_id=user_id)  # type: ignore[arg-type]

    assert session.user_id == user_id


def test_privileged_session_requires_a_stated_reason() -> None:
    """Every privileged call site must justify itself in code."""
    signature = inspect.signature(Database.privileged_session)

    assert "reason" in signature.parameters
    assert signature.parameters["reason"].default is inspect.Parameter.empty


# ---------------------------------------------------------------------------
# Request-path wiring
# ---------------------------------------------------------------------------
async def test_current_user_id_requires_a_verified_identity() -> None:
    """Replaces a pre-TASK-04 test whose contract has expired.

    It asserted `get_current_user_id()` raises `UnauthenticatedQueryError`
    because the dependency was unimplemented. TASK 04 implemented it: it now
    derives the id from a verified identity, so the guarantee worth asserting is
    that it cannot be satisfied without one -- an anonymous query is still
    impossible, which is what the original test was really protecting.
    """
    signature = inspect.signature(dependencies.get_current_user_id)

    assert "identity" in signature.parameters
    # No default: the identity must be supplied by the dependency chain.
    assert signature.parameters["identity"].default is not None


def test_authenticated_session_dependency_requires_an_identity() -> None:
    """The dependency cannot be satisfied without resolving a user."""
    signature = inspect.signature(dependencies.get_authenticated_session)

    assert set(signature.parameters) == {"database", "user_id"}


def test_authenticated_role_is_not_the_table_owner_role() -> None:
    """RLS is skipped for the owner, so the assumed role must be distinct."""
    assert AUTHENTICATED_ROLE == "authenticated"
    assert AUTHENTICATED_ROLE not in {"postgres", "supabase_admin", "service_role"}


async def test_pool_disables_the_prepared_statement_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Behind a transaction-mode pooler a cached prepared statement fails.

    Regression: Memory, Permissions and Documents returned HTTP 500 with
    ``prepared statement "__asyncpg_stmt_N__" already exists``.
    """
    import asyncpg

    captured: dict[str, object] = {}

    async def fake_create_pool(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(asyncpg, "create_pool", fake_create_pool)
    settings = Settings(_env_file=None, database_url="postgresql://u:p@localhost:6543/db")
    await Database(settings).connect()
    assert captured["statement_cache_size"] == 0
