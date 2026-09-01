"""Row level security matrix (TASK 03 §12).

Proves ownership is enforced by PostgreSQL, not by FastAPI. Every test runs
through the same authenticated-session boundary the application uses, so what
is verified here is the real access path.

Requires a live PostgreSQL instance. Set ``TEST_DATABASE_URL`` to run:

    createdb pulse_test
    TEST_DATABASE_URL=postgresql://postgres@localhost:5432/pulse_test pytest

Without it the whole module skips. It must never point at staging or
production: the fixtures create and delete rows.

``TEST_DATABASE_URL`` is read at import time on purpose. The autouse
``isolated_settings`` fixture clears every registered variable before each
test, so reading it later would always find nothing.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from app.common.config import Settings
from app.common.database import AuthenticatedSession, Database

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; row level security tests skipped",
)

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "supabase" / "migrations"

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", ""})


def _assert_disposable(dsn: str) -> None:
    """Refuse to run against anything that might not be disposable.

    ``_apply_migrations`` drops the ``public`` schema. Pointed at a shared
    database that would destroy it, so the target is checked rather than merely
    documented: a warning in a docstring is not a control.

    Accepted: a local host, or a database whose name contains ``test``. A
    managed Supabase host is refused outright even if it satisfies the name
    rule, because no Supabase project is disposable enough to be worth the risk.
    """
    parsed = urlparse(dsn)
    host = (parsed.hostname or "").lower()
    database_name = (parsed.path or "").lstrip("/").lower()

    if "supabase.co" in host or "supabase.com" in host:
        raise RuntimeError(
            "TEST_DATABASE_URL points at a Supabase project. These tests drop "
            "the public schema and must only run against a disposable local "
            "database."
        )

    is_local = host in _LOCAL_HOSTS or host.startswith(("192.168.", "10.", "172."))
    if not is_local and "test" not in database_name:
        raise RuntimeError(
            "TEST_DATABASE_URL must point at a local host or at a database "
            "whose name contains 'test'. These tests drop the public schema."
        )


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
async def _apply_migrations() -> None:
    """Apply every migration in filename order to a clean schema.

    Deterministic and repeatable: the schema is dropped first, so a rerun
    always produces the same starting state.
    """
    _assert_disposable(TEST_DSN)
    connection = await asyncpg.connect(dsn=TEST_DSN)
    try:
        await connection.execute("drop schema if exists public cascade")
        await connection.execute("drop schema if exists pulse_auth cascade")
        await connection.execute("create schema public")
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            await connection.execute(path.read_text(encoding="utf-8"))
    finally:
        await connection.close()


@pytest.fixture(scope="session", autouse=True)
def migrated_schema() -> Iterator[None]:
    """Build the schema once for the module.

    Synchronous by design: a session-scoped async fixture would have to agree
    with pytest-asyncio about event-loop scope, and this avoids that entirely.
    """
    asyncio.run(_apply_migrations())
    yield


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    settings = Settings(_env_file=None, database_url=SecretStr(TEST_DSN))
    db = Database(settings)
    await db.connect(min_size=1, max_size=5)
    try:
        yield db
    finally:
        await db.disconnect()


# ---------------------------------------------------------------------------
# Two users
# ---------------------------------------------------------------------------
class Actor:
    """A user plus the ids they own, for readable assertions."""

    def __init__(self, user_id: UUID) -> None:
        self.user_id = user_id
        self.conversation_id: UUID
        self.content_id: UUID
        self.turn_id: UUID
        self.spare_content_id: UUID


async def _seed(database: Database, actor: Actor) -> None:
    """Create one conversation, one content, one turn, a device and a permission."""
    async with database.authenticated_session(actor.user_id) as session:
        await session.execute(
            "insert into profiles (id, display_name, locale) values ($1, $2, $3)",
            actor.user_id,
            "Test user",
            "hu",
        )
        actor.conversation_id = await session.fetchval(
            "insert into conversations (user_id, title) values ($1, $2) returning id",
            actor.user_id,
            "Test conversation",
        )
        actor.content_id = await session.fetchval(
            "insert into conversation_contents (user_id, content, language) "
            "values ($1, $2, $3) returning id",
            actor.user_id,
            "secret payload",
            "hu",
        )
        # A second content row that no turn references, so tests that target the
        # RLS policy are not intercepted by the unique constraint on content_ref.
        actor.spare_content_id = await session.fetchval(
            "insert into conversation_contents (user_id, content) "
            "values ($1, $2) returning id",
            actor.user_id,
            "unreferenced payload",
        )
        actor.turn_id = await session.fetchval(
            "insert into conversation_turns "
            "(user_id, conversation_id, role, content_ref, language) "
            "values ($1, $2, $3, $4, $5) returning id",
            actor.user_id,
            actor.conversation_id,
            "user",
            actor.content_id,
            "hu",
        )
        await session.execute(
            "insert into devices (user_id, platform, device_name) values ($1, $2, $3)",
            actor.user_id,
            "android",
            "Pixel",
        )
        await session.execute(
            "insert into permissions (user_id, capability, scope, state, granted_at) "
            "values ($1, $2, $3, $4, now())",
            actor.user_id,
            "MICROPHONE",
            "GLOBAL",
            "ALWAYS",
        )


@pytest.fixture
async def actors(database: Database) -> AsyncIterator[tuple[Actor, Actor]]:
    """User A and User B, each with a full set of owned rows."""
    a, b = Actor(uuid4()), Actor(uuid4())
    await _seed(database, a)
    await _seed(database, b)
    try:
        yield a, b
    finally:
        # Teardown is an explicitly privileged operation, not a user action.
        async with database.privileged_session(
            reason="test teardown: remove both test users and all owned data"
        ) as connection:
            await connection.execute(
                "delete from profiles where id = any($1::uuid[])",
                [a.user_id, b.user_id],
            )


# ---------------------------------------------------------------------------
# TEST 1-3: a user can work with their own data
# ---------------------------------------------------------------------------
async def test_01_user_creates_a_profile(database: Database) -> None:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await session.execute(
            "insert into profiles (id, display_name) values ($1, $2)",
            user_id,
            "Fresh user",
        )
        assert await session.fetchval("select count(*) from profiles") == 1
        assert await session.verify_identity() == user_id

    async with database.privileged_session(reason="test teardown") as connection:
        await connection.execute("delete from profiles where id = $1", user_id)


async def test_02_user_creates_a_conversation(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, _ = actors
    async with database.authenticated_session(a.user_id) as session:
        new_id = await session.fetchval(
            "insert into conversations (user_id, title) values ($1, $2) returning id",
            a.user_id,
            "Second conversation",
        )
    assert new_id is not None


async def test_03_user_reads_their_own_conversation(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, _ = actors
    async with database.authenticated_session(a.user_id) as session:
        rows = await session.fetch(
            "select id from conversations where id = $1", a.conversation_id
        )
    assert len(rows) == 1


# ---------------------------------------------------------------------------
# TEST 4-7: another user's rows are unreachable even when the id is known
# ---------------------------------------------------------------------------
async def test_04_user_cannot_read_another_users_conversation(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        rows = await session.fetch(
            "select id from conversations where id = $1", b.conversation_id
        )
        assert rows == []
        assert await session.fetchval("select count(*) from conversations") == 1


async def test_05_user_cannot_insert_a_row_owned_by_another_user(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into conversations (user_id, title) values ($1, $2)",
                b.user_id,
                "Planted by A",
            )


async def test_06_user_cannot_update_another_users_conversation(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        result = await session.execute(
            "update conversations set title = $1 where id = $2",
            "Hijacked",
            b.conversation_id,
        )
        assert result.endswith("0")

    async with database.authenticated_session(b.user_id) as session:
        title = await session.fetchval(
            "select title from conversations where id = $1", b.conversation_id
        )
    assert title == "Test conversation"


async def test_07_user_cannot_delete_another_users_conversation(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        result = await session.execute(
            "delete from conversations where id = $1", b.conversation_id
        )
        assert result.endswith("0")

    async with database.authenticated_session(b.user_id) as session:
        assert (
            await session.fetchval(
                "select count(*) from conversations where id = $1", b.conversation_id
            )
            == 1
        )


# ---------------------------------------------------------------------------
# TEST 8-11: foreign keys must not become an ownership bypass
# ---------------------------------------------------------------------------
async def test_08_known_content_ref_does_not_grant_access(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    """A leaked content id is worthless without ownership."""
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        rows = await session.fetch(
            "select content from conversation_contents where id = $1", b.content_id
        )
    assert rows == []


async def test_09_known_conversation_id_does_not_expose_turns(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        rows = await session.fetch(
            "select id from conversation_turns where conversation_id = $1",
            b.conversation_id,
        )
    assert rows == []


async def test_10_turn_cannot_reference_another_users_conversation(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    """A owns the turn and the content, but not the conversation."""
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into conversation_turns "
                "(user_id, conversation_id, role, content_ref) values ($1, $2, $3, $4)",
                a.user_id,
                b.conversation_id,
                "user",
                a.spare_content_id,
            )


async def test_11_turn_cannot_reference_another_users_content(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    """A owns the turn and the conversation, but not the content.

    Uses B's unreferenced content row so the unique constraint on content_ref
    cannot mask the policy under test.
    """
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into conversation_turns "
                "(user_id, conversation_id, role, content_ref) values ($1, $2, $3, $4)",
                a.user_id,
                a.conversation_id,
                "user",
                b.spare_content_id,
            )


# ---------------------------------------------------------------------------
# TEST 12-13: devices and permissions
# ---------------------------------------------------------------------------
async def test_12_user_sees_only_their_own_devices(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, _ = actors
    async with database.authenticated_session(a.user_id) as session:
        rows = await session.fetch("select user_id from devices")
    assert len(rows) == 1
    assert rows[0]["user_id"] == a.user_id


async def test_13_user_sees_only_their_own_permissions(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    a, _ = actors
    async with database.authenticated_session(a.user_id) as session:
        rows = await session.fetch("select user_id, capability from permissions")
    assert len(rows) == 1
    assert rows[0]["user_id"] == a.user_id


# ---------------------------------------------------------------------------
# Supporting guarantees
# ---------------------------------------------------------------------------
async def test_ownership_cannot_be_reassigned(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    """Rewriting user_id must be rejected, not silently move the row away."""
    a, b = actors
    async with database.authenticated_session(a.user_id) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "update conversations set user_id = $1 where id = $2",
                b.user_id,
                a.conversation_id,
            )


async def test_unauthenticated_context_sees_nothing(database: Database) -> None:
    """No claim means no rows, because user_id = NULL is never true."""
    async with database.privileged_session(
        reason="test: verify the fail-closed default with no identity"
    ) as connection:
        await connection.execute("set local role authenticated")
        rows = await connection.fetch("select id from conversations")
        identity = await connection.fetchval("select pulse_auth.current_user_id()")
    assert rows == []
    assert identity is None


async def test_rls_is_enabled_and_forced_on_every_user_table(
    database: Database,
) -> None:
    """Guards against a future table shipping without protection."""
    expected = {
        "profiles",
        "devices",
        "permissions",
        "conversations",
        "conversation_contents",
        "conversation_turns",
    }
    async with database.privileged_session(reason="test: inspect catalog") as connection:
        rows = await connection.fetch(
            "select relname, relrowsecurity, relforcerowsecurity "
            "from pg_class where relname = any($1::text[])",
            list(expected),
        )
    assert {row["relname"] for row in rows} == expected
    for row in rows:
        assert row["relrowsecurity"], f"RLS not enabled on {row['relname']}"
        assert row["relforcerowsecurity"], f"RLS not forced on {row['relname']}"


async def test_deleting_a_turn_removes_its_orphaned_content(
    database: Database, actors: tuple[Actor, Actor]
) -> None:
    """Deleting a conversation must not leave unreachable payloads behind."""
    a, _ = actors
    async with database.authenticated_session(a.user_id) as session:
        await session.execute(
            "delete from conversation_turns where id = $1", a.turn_id
        )
        remaining = await session.fetchval(
            "select count(*) from conversation_contents where id = $1", a.content_id
        )
    assert remaining == 0


async def test_deleting_a_profile_removes_all_owned_data(database: Database) -> None:
    """Complete deletion, with no orphaned rows and no deferred-FK failure."""
    user_id = uuid4()
    actor = Actor(user_id)
    await _seed(database, actor)

    async with database.privileged_session(
        reason="account deletion: privileged operation by design"
    ) as connection:
        await connection.execute("delete from profiles where id = $1", user_id)
        for table in (
            "devices",
            "permissions",
            "conversations",
            "conversation_contents",
            "conversation_turns",
        ):
            remaining = await connection.fetchval(
                f"select count(*) from {table} where user_id = $1", user_id  # noqa: S608
            )
            assert remaining == 0, f"{table} still holds rows for the deleted user"


def test_destructive_harness_refuses_non_disposable_targets() -> None:
    """The guard on _apply_migrations must actually refuse."""
    for dsn in (
        "postgresql://postgres:pw@db.abcdefgh.supabase.co:5432/postgres",
        "postgresql://postgres:pw@prod-db.example.com:5432/postgres",
    ):
        with pytest.raises(RuntimeError):
            _assert_disposable(dsn)

    for dsn in (
        "postgresql://postgres@localhost:5432/pulse_test",
        "postgresql://postgres@127.0.0.1:5432/anything",
        "postgresql://postgres@ci-runner.internal:5432/pulse_test",
    ):
        _assert_disposable(dsn)


async def test_session_identity_reaches_the_database(database: Database) -> None:
    """The claim is genuinely applied, not merely assumed by the caller."""
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        assert isinstance(session, AuthenticatedSession)
        assert await session.verify_identity() == user_id
