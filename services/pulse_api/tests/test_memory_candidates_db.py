"""Candidate lifecycle against a real database (TASK 14).

The rule these prove: **a candidate is never stored without authorization.**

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
from app.common.database import Database
from app.memory.candidates import CandidateDetector, CandidateOutcome, SaveMode
from app.memory.errors import MemoryPermissionError
from app.memory.repository import (
    ConfirmationState,
    MemoryCategory,
    MemoryRepository,
    MemorySource,
)
from app.permissions.capabilities import Capability, PermissionState
from app.permissions.service import PermissionCenter
from pydantic import SecretStr

from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed candidate tests skipped",
)

EXPLICIT = "Remember that my favourite restaurant is Kéhli."
COMMITMENT = "Tomorrow I have a dentist appointment at 3pm."
SENSITIVE = "Remember that my password is hunter2."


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


def settings(*, auto: bool = False) -> Settings:
    return Settings(_env_file=None, feature_auto_memory=auto)


async def _user(database: Database, *, memory_enabled: bool = True) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
        if memory_enabled:
            await PermissionCenter(session).set_state(
                Capability.LONG_TERM_MEMORY, PermissionState.ALWAYS
            )
    return user_id


# ---------------------------------------------------------------------------
# Nothing is stored without authorization
# ---------------------------------------------------------------------------
async def test_reviewing_never_stores_a_memory(database: Database) -> None:
    """The central rule of TASK 14."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        review = await CandidateDetector(session, settings()).review(EXPLICIT)

        assert review is not None
        assert review.stored is False
        assert await MemoryRepository(session).count(include_deleted=True) == 0


async def test_even_a_high_confidence_candidate_stores_nothing(
    database: Database,
) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        review = await CandidateDetector(session, settings(auto=True)).review(EXPLICIT)

        assert review is not None
        assert review.outcome is CandidateOutcome.ELIGIBLE_AUTOMATIC
        assert await MemoryRepository(session).count(include_deleted=True) == 0


async def test_automatic_saving_is_off_by_canonical_default(
    database: Database,
) -> None:
    """FEATURE_AUTO_MEMORY ships false, so the effective mode is ASK."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        detector = CandidateDetector(session, settings())

        assert detector.save_mode is SaveMode.ASK
        review = await detector.review(EXPLICIT)
        assert review is not None
        assert review.outcome is CandidateOutcome.AWAITING_CONFIRMATION


# ---------------------------------------------------------------------------
# Permission gating
# ---------------------------------------------------------------------------
async def test_detection_is_blocked_without_the_memory_permission(
    database: Database,
) -> None:
    user_id = await _user(database, memory_enabled=False)
    async with database.authenticated_session(user_id) as session:
        review = await CandidateDetector(session, settings(auto=True)).review(EXPLICIT)

        assert review is not None
        assert review.outcome is CandidateOutcome.BLOCKED_NO_PERMISSION


async def test_a_paused_permission_also_blocks(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        await PermissionCenter(session).pause_all()
        review = await CandidateDetector(session, settings(auto=True)).review(EXPLICIT)

        assert review is not None
        assert review.outcome is CandidateOutcome.BLOCKED_NO_PERMISSION


async def test_confidence_never_overrides_permission(database: Database) -> None:
    """v0.7 §36, stated outright."""
    user_id = await _user(database, memory_enabled=False)
    async with database.authenticated_session(user_id) as session:
        review = await CandidateDetector(session, settings(auto=True)).review(EXPLICIT)

        assert review is not None
        assert review.candidate.confidence.value == "HIGH"
        assert review.outcome is CandidateOutcome.BLOCKED_NO_PERMISSION


async def test_accepting_requires_the_permission(database: Database) -> None:
    user_id = await _user(database, memory_enabled=False)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(MemoryPermissionError):
            await CandidateDetector(session, settings()).accept(EXPLICIT)


# ---------------------------------------------------------------------------
# Sensitive and temporary content
# ---------------------------------------------------------------------------
async def test_sensitive_content_is_never_eligible_for_automatic_saving(
    database: Database,
) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        review = await CandidateDetector(session, settings(auto=True)).review(SENSITIVE)

        assert review is not None
        assert review.candidate.is_sensitive is True
        assert review.outcome is not CandidateOutcome.ELIGIBLE_AUTOMATIC


async def test_temporary_content_is_never_eligible_for_automatic_saving(
    database: Database,
) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        review = await CandidateDetector(session, settings(auto=True)).review(
            "Remember to buy milk for tonight."
        )

        assert review is not None
        assert review.candidate.is_temporary is True
        assert review.outcome is not CandidateOutcome.ELIGIBLE_AUTOMATIC


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------
async def test_a_near_identical_memory_is_reported_as_a_duplicate(
    database: Database,
) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        existing = await CandidateDetector(session, settings()).accept(EXPLICIT)

        review = await CandidateDetector(session, settings()).review(EXPLICIT)

        assert review is not None
        assert review.outcome is CandidateOutcome.BLOCKED_DUPLICATE
        assert review.duplicate_of == existing.id


async def test_a_different_memory_is_not_a_duplicate(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        await CandidateDetector(session, settings()).accept(EXPLICIT)

        review = await CandidateDetector(session, settings()).review(
            "Remember that I prefer aisle seats on flights."
        )

        assert review is not None
        assert review.outcome is not CandidateOutcome.BLOCKED_DUPLICATE


async def test_duplicate_detection_does_not_see_other_users(
    database: Database,
) -> None:
    owner = await _user(database)
    other = await _user(database)

    async with database.authenticated_session(owner) as session:
        await CandidateDetector(session, settings()).accept(EXPLICIT)

    async with database.authenticated_session(other) as session:
        review = await CandidateDetector(session, settings()).review(EXPLICIT)

        assert review is not None
        assert review.outcome is not CandidateOutcome.BLOCKED_DUPLICATE


# ---------------------------------------------------------------------------
# Acceptance
# ---------------------------------------------------------------------------
async def test_accepting_stores_a_memory_attributed_to_automatic(
    database: Database,
) -> None:
    """The user confirmed it, but Pulse proposed it -- and explain must say so."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        memory = await CandidateDetector(session, settings()).accept(EXPLICIT)

    assert memory.source_type is MemorySource.AUTOMATIC
    assert memory.confirmation_state is ConfirmationState.CONFIRMED


async def test_acceptance_re_derives_rather_than_trusting_the_client(
    database: Database,
) -> None:
    """Text producing no candidate cannot be stored as something Pulse noticed."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(ValueError):
            await CandidateDetector(session, settings()).accept("the weather is nice")


async def test_a_user_may_edit_before_accepting(database: Database) -> None:
    """v0.7 §37: approve, edit or reject."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        memory = await CandidateDetector(session, settings()).accept(
            EXPLICIT,
            title="Favourite restaurant: Kéhli",
            category=MemoryCategory.PREFERENCE,
            importance=90,
        )

    assert memory.title == "Favourite restaurant: Kéhli"
    assert memory.category is MemoryCategory.PREFERENCE
    assert memory.importance == 90


async def test_an_accepted_memory_is_inspectable_and_explainable(
    database: Database,
) -> None:
    from app.memory.service import MemoryService

    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        memory = await CandidateDetector(session, settings()).accept(EXPLICIT)

        explanation = await MemoryService(session).explain(memory.id)

    assert explanation.source_type is MemorySource.AUTOMATIC
    assert "noticed" in explanation.reason.lower()


async def test_an_accepted_memory_records_a_revision(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        memory = await CandidateDetector(session, settings()).accept(COMMITMENT)

        revisions = await MemoryRepository(session).list_revisions(memory.id)

    assert len(revisions) == 1


async def test_accepting_twice_creates_two_memories(database: Database) -> None:
    """Acceptance is an explicit user action; the duplicate gate is on review."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        detector = CandidateDetector(session, settings())
        first = await detector.accept(EXPLICIT)
        second = await detector.accept(EXPLICIT)

    assert first.id != second.id


# ---------------------------------------------------------------------------
# Cross-user isolation
# ---------------------------------------------------------------------------
async def test_an_accepted_memory_is_owned_by_the_accepting_user(
    database: Database,
) -> None:
    from app.memory.service import MemoryService

    owner = await _user(database)
    other = await _user(database)

    async with database.authenticated_session(owner) as session:
        memory = await CandidateDetector(session, settings()).accept(EXPLICIT)

    async with database.authenticated_session(other) as session:
        from app.memory.errors import MemoryNotFoundError

        with pytest.raises(MemoryNotFoundError):
            await MemoryService(session).get(memory.id)


async def test_nothing_is_detected_from_ordinary_conversation(
    database: Database,
) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        assert await CandidateDetector(session, settings()).review("ok thanks") is None
