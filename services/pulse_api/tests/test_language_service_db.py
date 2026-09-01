"""Language preference and routing against a real database (TASK 17).

Acceptance criterion: **language switching does not reset context.**

Requires ``TEST_DATABASE_URL``; skips entirely without it.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.auth.devices import ProfileRegistry
from app.common.config import Settings
from app.common.database import Database
from app.conversation.repository import ASSISTANT_ROLE, USER_ROLE, ConversationRepository
from app.language.service import LanguageService, UnsupportedLanguageError
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed language tests skipped",
)

HUNGARIAN = "Mit gondolsz, hogy holnap esni fog az eső és hideg lesz"
ENGLISH = "What is the weather like today and is it going to rain"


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


async def _user(database: Database) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
    return user_id


# ---------------------------------------------------------------------------
# Preference
# ---------------------------------------------------------------------------
async def test_a_new_user_has_no_preference(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        assert await LanguageService(session).get_preference() is None


async def test_a_preference_round_trips(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = LanguageService(session)
        assert await service.set_preference("hu") == "hu"
        assert await service.get_preference() == "hu"


async def test_a_region_suffix_is_normalised(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        assert await LanguageService(session).set_preference("hu-HU") == "hu"


async def test_clearing_returns_to_detection(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = LanguageService(session)
        await service.set_preference("hu")

        assert await service.set_preference(None) is None
        assert await service.get_preference() is None


async def test_an_unsupported_language_is_refused(database: Database) -> None:
    """A setting Pulse cannot honour would silently do nothing."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(UnsupportedLanguageError):
            await LanguageService(session).set_preference("ja")


# ---------------------------------------------------------------------------
# Cross-user isolation
# ---------------------------------------------------------------------------
async def test_a_preference_is_not_visible_to_another_user(
    database: Database,
) -> None:
    owner = await _user(database)
    other = await _user(database)

    async with database.authenticated_session(owner) as session:
        await LanguageService(session).set_preference("hu")

    async with database.authenticated_session(other) as session:
        assert await LanguageService(session).get_preference() is None


async def test_setting_a_preference_does_not_affect_another_user(
    database: Database,
) -> None:
    owner = await _user(database)
    other = await _user(database)

    async with database.authenticated_session(owner) as session:
        await LanguageService(session).set_preference("hu")
    async with database.authenticated_session(other) as session:
        await LanguageService(session).set_preference("de")

    async with database.authenticated_session(owner) as session:
        assert await LanguageService(session).get_preference() == "hu"


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------
async def test_detection_decides_when_no_preference_is_set(
    database: Database,
) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        turn = await LanguageService(session).resolve_turn(HUNGARIAN)

    assert turn.input_language == "hu"
    assert turn.output_language == "hu"
    assert turn.substituted is False


async def test_a_locked_preference_overrides_detection(database: Database) -> None:
    """A Hungarian-locked user quoting English is still answered in Hungarian."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = LanguageService(session)
        await service.set_preference("hu")

        turn = await service.resolve_turn(ENGLISH)

    assert turn.input_language == "en"
    assert turn.output_language == "hu"
    assert turn.substituted is True


async def test_substitution_is_disclosed(database: Database) -> None:
    """Answering in another language silently would be a small deception."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = LanguageService(session)
        await service.set_preference("de")

        turn = await service.resolve_turn(HUNGARIAN)

    assert turn.substituted is True
    assert turn.switched is True


async def test_a_transcriber_language_beats_text_detection(
    database: Database,
) -> None:
    """The transcriber heard the audio; a transcript may have lost the evidence."""
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        turn = await LanguageService(session).resolve_turn(
            ENGLISH, transcribed_language="hu"
        )

    assert turn.input_language == "hu"


async def test_undetectable_text_falls_back_to_the_preference(
    database: Database,
) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = LanguageService(session)
        await service.set_preference("hu")

        turn = await service.resolve_turn("ok")

    assert turn.input_language is None
    assert turn.output_language == "hu"


async def test_undetectable_text_with_no_preference_uses_the_fallback(
    database: Database,
) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        turn = await LanguageService(session).resolve_turn("ok")

    assert turn.output_language == "en"
    assert turn.substituted is True


# ---------------------------------------------------------------------------
# THE ACCEPTANCE CRITERION
# ---------------------------------------------------------------------------
async def test_switching_language_does_not_reset_the_conversation(
    database: Database,
) -> None:
    """The acceptance criterion, stated directly.

    Language is recorded per turn. It is not part of conversation identity, so
    switching mid-conversation must leave the conversation and every earlier
    turn exactly where they were.
    """
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        service = LanguageService(session)
        conversation = await repository.create(title="Mixed")

        first = await service.resolve_turn(HUNGARIAN)
        await repository.append_turn(
            conversation_id=conversation.id,
            role=USER_ROLE,
            content=HUNGARIAN,
            language=first.input_language,
        )
        await repository.append_turn(
            conversation_id=conversation.id,
            role=ASSISTANT_ROLE,
            content="Igen, esni fog.",
            language=first.output_language,
        )

        # The user switches language mid-conversation.
        second = await service.resolve_turn(ENGLISH)
        await repository.append_turn(
            conversation_id=conversation.id,
            role=USER_ROLE,
            content=ENGLISH,
            language=second.input_language,
        )

        turns = await repository.list_turns(conversation.id)
        languages = await service.language_history(conversation.id)
        after = await repository.get(conversation.id)

    # Same conversation, nothing lost.
    assert after.id == conversation.id
    assert len(turns) == 3
    assert turns[0].content == HUNGARIAN
    assert turns[1].content == "Igen, esni fog."

    # Both languages recorded, in order, on one conversation.
    assert languages == ("hu", "hu", "en")


async def test_switching_language_preserves_earlier_turn_languages(
    database: Database,
) -> None:
    """A switch must not rewrite what earlier turns were in."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        for text, code in ((HUNGARIAN, "hu"), (ENGLISH, "en"), (HUNGARIAN, "hu")):
            await repository.append_turn(
                conversation_id=conversation.id,
                role=USER_ROLE,
                content=text,
                language=code,
            )

        languages = await LanguageService(session).language_history(conversation.id)

    assert languages == ("hu", "en", "hu")


async def test_language_history_is_scoped_to_the_owner(
    database: Database,
) -> None:
    owner = await _user(database)
    other = await _user(database)

    async with database.authenticated_session(owner) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create()
        await repository.append_turn(
            conversation_id=conversation.id,
            role=USER_ROLE,
            content=HUNGARIAN,
            language="hu",
        )

    async with database.authenticated_session(other) as session:
        assert await LanguageService(session).language_history(conversation.id) == ()


async def test_all_fifteen_languages_are_offered(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        supported = LanguageService(session).supported()

    codes = {language.code for language in supported}
    assert len(codes) == 15
    assert {"hu", "sk", "uk", "cs"} <= codes
