"""M9.2: the Brain's deterministic replies follow the user's language.

Covers ``app.language.messages`` on its own, the two callers that build the
``Saved:`` reply (orchestrator and conversation service -- they must stay
word-for-word identical per language), and the language resolution order in
the conversation service: request tag first, then the profile, then English.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import uuid4

import pytest

from app.brain.orchestrator import (
    CONFIRMATION_MESSAGE,
    UNVERIFIED_MESSAGE,
    _saved_message,
)
from app.common.database import AuthenticatedSession
from app.conversation.service import (
    SAVED_PREFIX,
    TurnRequest,
    _user_language,
    saved_reply,
)
from app.language.messages import FALLBACK_LANGUAGE, MESSAGES, message

# ----------------------------------------------------------------------
# The catalog
# ----------------------------------------------------------------------


def test_every_key_has_english_and_hungarian() -> None:
    for key, texts in MESSAGES.items():
        assert FALLBACK_LANGUAGE in texts, key
        assert "hu" in texts, key
        assert texts["en"] != texts["hu"], key


def test_english_is_the_default_and_the_fallback() -> None:
    assert message("saved", None) == "Saved."
    assert message("saved", "en") == "Saved."
    assert message("saved", "xx") == "Saved."
    assert message("saved", "") == "Saved."


def test_hungarian_and_bcp47_normalisation() -> None:
    assert message("saved", "hu") == "Elmentve."
    assert message("saved", "hu-HU") == "Elmentve."
    assert message("saved", "HU") == "Elmentve."
    assert message("saved_title", "hu", title="tea") == "Elmentve: tea"


def test_an_unknown_key_is_a_programming_error() -> None:
    with pytest.raises(KeyError):
        message("no_such_key", "en")


# ----------------------------------------------------------------------
# The two Saved: builders agree, in every language
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        (None, "Saved: szeretem a teát"),
        ("en", "Saved: szeretem a teát"),
        ("hu", "Elmentve: szeretem a teát"),
    ],
)
def test_saved_reply_matches_the_orchestrator_per_language(
    language: str | None, expected: str
) -> None:
    title = "szeretem a teát"
    reconstructed = saved_reply(title, language)
    assert reconstructed == _saved_message({"title": title}, {}, language) == expected


def test_a_titleless_save_is_localised_too() -> None:
    assert saved_reply("  ", "hu") == _saved_message({}, {}, "hu") == "Elmentve."
    assert saved_reply(None, "hu") == "Elmentve."


def test_english_constants_are_unchanged() -> None:
    assert SAVED_PREFIX == "Saved: "
    assert UNVERIFIED_MESSAGE == "The action ran but I couldn't confirm it worked."
    assert CONFIRMATION_MESSAGE == "This would change something, so I need you to confirm it first."


# ----------------------------------------------------------------------
# Language resolution in the conversation service
# ----------------------------------------------------------------------


class _Session:
    """Stands in for ``AuthenticatedSession``: only ``fetchval`` is used."""

    def as_session(self) -> AuthenticatedSession:
        return cast(AuthenticatedSession, self)

    def __init__(self, locale: str | None = None, *, fail: bool = False) -> None:
        self.user_id = uuid4()
        self._locale = locale
        self._fail = fail
        self.queries: list[str] = []

    async def fetchval(self, query: str, *args: Any) -> str | None:
        self.queries.append(query)
        if self._fail:
            raise RuntimeError("profile lookup failed")
        return self._locale


def _request(language: str | None = None) -> TurnRequest:
    return TurnRequest(conversation_id=uuid4(), text="hi", language=language)


async def test_the_request_language_wins_over_the_profile() -> None:
    session = _Session(locale="hu")
    assert await _user_language(session.as_session(), _request("en")) == "en"
    assert session.queries == []


async def test_the_profile_locale_is_used_when_the_request_has_none() -> None:
    session = _Session(locale="hu-HU")
    assert await _user_language(session.as_session(), _request()) == "hu"
    assert len(session.queries) == 1


async def test_no_profile_locale_means_english() -> None:
    assert await _user_language(_Session().as_session(), _request()) is None


async def test_a_failed_profile_lookup_never_breaks_the_turn() -> None:
    assert await _user_language(_Session(fail=True).as_session(), _request()) is None
