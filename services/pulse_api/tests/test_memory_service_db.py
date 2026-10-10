"""Explicit memory operations against a real database (TASK 12).

Acceptance: **every stored memory is inspectable and removable**, so
inspection, explanation and deletion carry the most weight here.

Requires ``TEST_DATABASE_URL``; skips entirely without it.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from app.auth.devices import ProfileRegistry
from app.common.config import Settings
from app.common.database import AuthenticatedSession, Database
from app.memory.errors import MemoryConflictError, MemoryNotFoundError, MemoryPermissionError
from app.memory.repository import (
    ChangedBy,
    ConfirmationState,
    MemoryCategory,
    MemoryConfidence,
    MemoryRepository,
    MemorySource,
)
from app.memory.service import MemoryService
from app.permissions.capabilities import Capability, PermissionState
from app.permissions.service import PermissionCenter
from pydantic import SecretStr

from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed memory service tests skipped",
)


@pytest.fixture(scope="module", autouse=True)
def migrated_schema() -> Iterator[None]:
    asyncio.run(_apply_migrations())
    yield


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    db = Database(Settings(_env_file=None, database_url=SecretStr(TEST_DSN)))
    await db.connect(min_size=1, max_size=5)
    try:
        yield db
    finally:
        await db.disconnect()


async def _user_with_memory_enabled(database: Database) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
        await PermissionCenter(session).set_state(
            Capability.LONG_TERM_MEMORY, PermissionState.ALWAYS
        )
    return user_id


async def _user_without_memory(database: Database) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
    return user_id


# ---------------------------------------------------------------------------
# Permission gating -- "disable long-term memory"
# ---------------------------------------------------------------------------
async def test_saving_requires_the_memory_permission(database: Database) -> None:
    user_id = await _user_without_memory(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(MemoryPermissionError):
            await MemoryService(session).save(
                category=MemoryCategory.OTHER, title="Should not be stored"
            )


async def test_reading_also_requires_the_permission(database: Database) -> None:
    """Disabling memory must hide existing memories, not merely block writes."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        await MemoryService(session).save(
            category=MemoryCategory.OTHER, title="Stored while enabled"
        )
        await PermissionCenter(session).set_state(
            Capability.LONG_TERM_MEMORY, PermissionState.DENIED
        )

        with pytest.raises(MemoryPermissionError):
            await MemoryService(session).list_memories()


async def test_a_paused_permission_also_refuses(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        await PermissionCenter(session).pause_all()

        with pytest.raises(MemoryPermissionError):
            await MemoryService(session).list_memories()


async def test_nothing_is_written_when_permission_is_missing(
    database: Database,
) -> None:
    """Fail closed: the refusal must happen before any row is created."""
    user_id = await _user_without_memory(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(MemoryPermissionError):
            await MemoryService(session).save(category=MemoryCategory.OTHER, title="Nope")
        assert await MemoryRepository(session).count(include_deleted=True) == 0


async def test_is_memory_enabled_reports_the_state(database: Database) -> None:
    enabled = await _user_with_memory_enabled(database)
    disabled = await _user_without_memory(database)

    async with database.authenticated_session(enabled) as session:
        assert await MemoryService(session).is_memory_enabled() is True
    async with database.authenticated_session(disabled) as session:
        assert await MemoryService(session).is_memory_enabled() is False


# ---------------------------------------------------------------------------
# Save and inspect
# ---------------------------------------------------------------------------
async def test_an_explicit_save_is_labelled_and_confirmed(
    database: Database,
) -> None:
    """The user said it outright: strongest signal available."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryService(session).save(
            category=MemoryCategory.PREFERENCE, title="Prefers tea"
        )

    assert memory.source_type is MemorySource.EXPLICIT
    assert memory.confidence is MemoryConfidence.HIGH
    assert memory.confirmation_state is ConfirmationState.CONFIRMED


async def test_the_save_request_cannot_forge_its_source(database: Database) -> None:
    """`save` has no source_type parameter, so `explain` cannot be gamed."""
    import inspect

    assert "source_type" not in inspect.signature(MemoryService.save).parameters


async def test_every_saved_memory_is_inspectable(database: Database) -> None:
    """The acceptance criterion, directly."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        saved = [
            await service.save(category=MemoryCategory.OTHER, title=f"Item {i}") for i in range(3)
        ]

        for memory in saved:
            fetched = await service.get(memory.id)
            assert fetched.title == memory.title
        assert len(await service.list_memories()) == 3


async def test_a_new_memory_is_not_indexed(database: Database) -> None:
    """TASK 12 stores content; TASK 13 indexes it. The two are distinct."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryService(session).save(
            category=MemoryCategory.OTHER, title="Not yet indexed"
        )

    assert memory.is_indexed is False


async def test_listing_filters_by_category(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        await service.save(category=MemoryCategory.WORK, title="Work thing")
        await service.save(category=MemoryCategory.HEALTH, title="Health thing")

        work = await service.list_memories(category=MemoryCategory.WORK)

    assert [m.title for m in work] == ["Work thing"]


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------
async def test_editing_appends_a_revision(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await service.save(category=MemoryCategory.OTHER, title="First")

        edited = await service.edit(memory.id, title="Second")
        history = await service.revisions(memory.id)

    assert edited.title == "Second"
    assert [r.payload["title"] for r in history] == ["Second", "First"]
    assert history[0].changed_by is ChangedBy.USER


async def test_a_user_edit_reconfirms_the_memory(database: Database) -> None:
    """A corrected memory is what the user means; leaving it doubtful is wrong."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.OTHER,
            title="Guessed",
            source_type=MemorySource.AUTOMATIC,
            confirmation_state=ConfirmationState.UNCONFIRMED,
        )

        edited = await service.edit(memory.id, title="Corrected")

    assert edited.confirmation_state is ConfirmationState.CONFIRMED


async def test_editing_an_unknown_memory_is_not_found(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(MemoryNotFoundError):
            await MemoryService(session).edit(uuid4(), title="X")


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------
async def test_every_saved_memory_is_removable(database: Database) -> None:
    """The other half of the acceptance criterion."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await service.save(category=MemoryCategory.OTHER, title="Temporary")

        await service.delete(memory.id)

        with pytest.raises(MemoryNotFoundError):
            await service.get(memory.id)
        assert await service.list_memories() == []


async def test_deleting_twice_reports_not_found(database: Database) -> None:
    """Removing something that is not there is worth saying out loud."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await service.save(category=MemoryCategory.OTHER, title="Once")
        await service.delete(memory.id)

        with pytest.raises(MemoryNotFoundError):
            await service.delete(memory.id)


async def test_a_deleted_memory_is_not_returned_as_an_empty_shell(
    database: Database,
) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await service.save(category=MemoryCategory.OTHER, title="Gone")
        await service.delete(memory.id)

        with pytest.raises(MemoryNotFoundError):
            await service.get(memory.id)


async def test_delete_all_removes_everything(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        for index in range(4):
            await service.save(category=MemoryCategory.OTHER, title=f"M{index}")

        summary = await service.delete_all()

        assert summary.deleted == 4
        assert await service.list_memories() == []


async def test_delete_all_can_target_one_category(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        await service.save(category=MemoryCategory.HEALTH, title="Health")
        await service.save(category=MemoryCategory.WORK, title="Work")

        summary = await service.delete_all(category=MemoryCategory.HEALTH)
        remaining = await service.list_memories()

    assert summary.deleted == 1
    assert [m.title for m in remaining] == ["Work"]


async def test_delete_all_purges_content_not_just_visibility(
    database: Database,
) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        await service.save(category=MemoryCategory.OTHER, title="Sensitive")

        await service.delete_all()
        rows = await session.fetch("select title, summary, tags from memories")

    assert all(dict(row)["title"] is None for row in rows)


async def test_delete_all_does_not_touch_another_user(database: Database) -> None:
    owner = await _user_with_memory_enabled(database)
    other = await _user_with_memory_enabled(database)

    async with database.authenticated_session(owner) as session:
        await MemoryService(session).save(category=MemoryCategory.OTHER, title="Owner's")

    async with database.authenticated_session(other) as session:
        summary = await MemoryService(session).delete_all()
        assert summary.deleted == 0

    async with database.authenticated_session(owner) as session:
        assert len(await MemoryService(session).list_memories()) == 1


# ---------------------------------------------------------------------------
# Explainability
# ---------------------------------------------------------------------------
async def test_an_explicit_memory_explains_itself(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await service.save(category=MemoryCategory.OTHER, title="Tea")

        explanation = await service.explain(memory.id)

    assert explanation.source_type is MemorySource.EXPLICIT
    assert "asked" in explanation.reason.lower()
    assert explanation.revision_count == 1


async def test_an_automatic_memory_explains_itself_differently(
    database: Database,
) -> None:
    """Smart Memory v0.3 §16: explicit, automatic and imported must differ."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.OTHER,
            title="Noticed",
            source_type=MemorySource.AUTOMATIC,
        )

        explanation = await MemoryService(session).explain(memory.id)

    assert explanation.source_type is MemorySource.AUTOMATIC
    assert "noticed" in explanation.reason.lower()


async def test_the_explanation_tracks_edits(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await service.save(category=MemoryCategory.OTHER, title="A")
        await service.edit(memory.id, title="B")

        explanation = await service.explain(memory.id)

    assert explanation.revision_count == 2
    assert explanation.last_changed_by is ChangedBy.USER


async def test_explaining_a_deleted_memory_is_not_found(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        memory = await service.save(category=MemoryCategory.OTHER, title="Gone")
        await service.delete(memory.id)

        with pytest.raises(MemoryNotFoundError):
            await service.explain(memory.id)


# ---------------------------------------------------------------------------
# Cross-user isolation
# ---------------------------------------------------------------------------
async def test_another_users_memory_cannot_be_read(database: Database) -> None:
    owner = await _user_with_memory_enabled(database)
    other = await _user_with_memory_enabled(database)

    async with database.authenticated_session(owner) as session:
        memory = await MemoryService(session).save(
            category=MemoryCategory.PERSONAL, title="Private"
        )

    async with database.authenticated_session(other) as session:
        with pytest.raises(MemoryNotFoundError):
            await MemoryService(session).get(memory.id)


async def test_another_users_memory_cannot_be_edited_or_deleted(
    database: Database,
) -> None:
    owner = await _user_with_memory_enabled(database)
    attacker = await _user_with_memory_enabled(database)

    async with database.authenticated_session(owner) as session:
        memory = await MemoryService(session).save(
            category=MemoryCategory.PERSONAL, title="Untouchable"
        )

    async with database.authenticated_session(attacker) as session:
        service = MemoryService(session)
        with pytest.raises(MemoryNotFoundError):
            await service.edit(memory.id, title="Hijacked")
        with pytest.raises(MemoryNotFoundError):
            await service.delete(memory.id)

    async with database.authenticated_session(owner) as session:
        assert (await MemoryService(session).get(memory.id)).title == "Untouchable"


async def test_another_users_explanation_is_not_available(
    database: Database,
) -> None:
    owner = await _user_with_memory_enabled(database)
    other = await _user_with_memory_enabled(database)

    async with database.authenticated_session(owner) as session:
        memory = await MemoryService(session).save(
            category=MemoryCategory.PERSONAL, title="Private"
        )

    async with database.authenticated_session(other) as session:
        with pytest.raises(MemoryNotFoundError):
            await MemoryService(session).explain(memory.id)


async def test_a_supplied_memory_id_makes_a_save_idempotent(
    database: Database,
) -> None:
    """M8.1: same id + same content returns the row; different content is refused."""
    user_id = await _user_with_memory_enabled(database)
    memory_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        created = await service.save(
            category=MemoryCategory.OTHER, title="Once", summary="kept", memory_id=memory_id
        )
        assert created.id == memory_id

        again = await service.save(
            category=MemoryCategory.OTHER, title=" Once ", summary="kept ", memory_id=memory_id
        )
        assert again.id == memory_id
        assert again.revision == created.revision  # nothing was written
        assert len(await service.revisions(memory_id)) == 1

        with pytest.raises(MemoryConflictError):  # different title
            await service.save(category=MemoryCategory.OTHER, title="Twice", memory_id=memory_id)
        with pytest.raises(MemoryConflictError):  # different summary
            await service.save(
                category=MemoryCategory.OTHER, title="Once", summary="changed", memory_id=memory_id
            )
        with pytest.raises(MemoryConflictError):  # different category
            await service.save(
                category=MemoryCategory.PERSONAL, title="Once", summary="kept", memory_id=memory_id
            )
        assert len(await service.revisions(memory_id)) == 1  # a refusal writes nothing


async def test_a_supplied_memory_id_never_crosses_users(database: Database) -> None:
    """Another user's memory under the same id is invisible, so the id is simply taken."""
    owner = await _user_with_memory_enabled(database)
    other = await _user_with_memory_enabled(database)
    memory_id = uuid4()
    async with database.authenticated_session(owner) as session:
        await MemoryService(session).save(
            category=MemoryCategory.OTHER, title="Mine", memory_id=memory_id
        )

    import asyncpg

    async with database.authenticated_session(other) as session:
        # RLS hides the owner's row, so the lookup finds nothing and the insert
        # meets the primary key: refused, and the owner's memory untouched.
        with pytest.raises(asyncpg.PostgresError):
            await MemoryService(session).save(
                category=MemoryCategory.OTHER, title="Mine", memory_id=memory_id
            )

    async with database.authenticated_session(owner) as session:
        assert (await MemoryService(session).get(memory_id)).title == "Mine"
    async with database.authenticated_session(other) as session:
        with pytest.raises(MemoryNotFoundError):
            await MemoryService(session).get(memory_id)


async def test_concurrent_identical_saves_leave_exactly_one_memory(database: Database) -> None:
    """The documented get-then-create race: one winner, the loser sees the primary key."""
    import asyncpg

    user_id = await _user_with_memory_enabled(database)
    memory_id = uuid4()

    async def attempt() -> BaseException | None:
        try:
            async with database.authenticated_session(user_id) as session:
                await MemoryService(session).save(
                    category=MemoryCategory.OTHER, title="Race", memory_id=memory_id
                )
        except asyncpg.PostgresError as error:
            return error
        return None

    outcomes = await asyncio.gather(*(attempt() for _ in range(4)))

    assert sum(outcome is None for outcome in outcomes) >= 1
    assert all(o is None or isinstance(o, asyncpg.PostgresError) for o in outcomes)
    async with database.authenticated_session(user_id) as session:
        count = await session.fetchval("select count(*) from memories where id = $1", memory_id)
    assert count == 1


async def _import_pieces(session: AuthenticatedSession, count: int) -> None:
    repository = MemoryRepository(session)
    for index in range(count):
        await repository.create(
            category=MemoryCategory.OTHER,
            title=f"Piece {index}",
            source_type=MemorySource.IMPORTED,
            tags=("doc:one",),
        )


async def test_the_memory_list_leaves_imported_pieces_out(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        await service.save(category=MemoryCategory.OTHER, title="Mine")
        await _import_pieces(session, 3)

        titles = [memory.title for memory in await service.list_memories()]

    assert titles == ["Mine"]


async def test_delete_all_removes_imported_pieces_too(database: Database) -> None:
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        service = MemoryService(session)
        await service.save(category=MemoryCategory.OTHER, title="Mine")
        await _import_pieces(session, 3)

        summary = await service.delete_all()
        live = await session.fetchval("select count(*) from memories where deleted_at is null")

    assert summary.deleted == 4
    assert live == 0


async def test_delete_all_does_not_stop_at_one_batch(database: Database) -> None:
    """A large remembered document must not leave the rest of it behind."""
    user_id = await _user_with_memory_enabled(database)
    async with database.authenticated_session(user_id) as session:
        await _import_pieces(session, 520)

        summary = await MemoryService(session).delete_all()
        live = await session.fetchval("select count(*) from memories where deleted_at is null")

    assert summary.deleted == 520
    assert live == 0
