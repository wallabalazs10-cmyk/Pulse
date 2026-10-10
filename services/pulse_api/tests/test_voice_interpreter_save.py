"""Saving an interpreted conversation on request (M13.2).

Interpreting keeps the words in memory only. These tests pin the other half of
that promise: nothing reaches the database until the person asks, a save writes
one conversation of paired turns, a failed save loses nothing, and asking again
adds to the same conversation rather than starting another.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from app.api.routes import voice as voice_route
from app.common.database import Database
from app.conversation.errors import ConversationNotFoundError
from app.conversation.repository import ASSISTANT_ROLE, USER_ROLE
from app.voice.contracts import VoiceEventType
from app.voice.interpreter import (
    MAX_KEPT_EXCHANGES,
    Exchange,
    ExchangeBatch,
    ExchangeLog,
    InterpreterSettings,
    InterpreterTurn,
)
from app.voice.interpreter_save import DatabaseTranscriptSaver, conversation_title
from fastapi.testclient import TestClient

from tests.test_voice_interpreter import (
    SESSION,
    USER,
    FakeGateway,
    FakeTTS,
    _until,
    interpreter,
    interpreter_client,
    translate,
)


def exchange(n: int = 1, *, source: str | None = "hu", target: str = "de") -> Exchange:
    return Exchange(f"original {n}", f"translation {n}", source, target)


# ---------------------------------------------------------------------------
# The log
# ---------------------------------------------------------------------------
def test_the_log_hands_out_what_it_holds_oldest_first() -> None:
    log = ExchangeLog()
    log.add(exchange(1))
    log.add(exchange(2))

    batch = log.batch()

    assert [e.original for e in batch.exchanges] == ["original 1", "original 2"]
    assert batch.conversation_id is None
    assert batch.omitted == 0


def test_committing_forgets_what_was_written_and_remembers_where() -> None:
    log = ExchangeLog()
    log.add(exchange(1))
    batch = log.batch()
    conversation = uuid4()

    log.commit(batch, conversation)

    after = log.batch()
    assert after.exchanges == ()
    assert after.conversation_id == conversation


def test_a_batch_that_was_never_committed_leaves_the_log_whole() -> None:
    log = ExchangeLog()
    log.add(exchange(1))
    log.batch()  # the write failed; nothing was committed

    assert len(log.batch().exchanges) == 1


def test_exchanges_that_arrive_during_a_write_wait_for_the_next_save() -> None:
    log = ExchangeLog()
    log.add(exchange(1))
    batch = log.batch()
    log.add(exchange(2))  # said while the write was in flight

    log.commit(batch, uuid4())

    assert [e.original for e in log.batch().exchanges] == ["original 2"]


def test_a_log_past_its_bound_drops_the_oldest_and_says_so() -> None:
    log = ExchangeLog()
    for n in range(MAX_KEPT_EXCHANGES + 3):
        log.add(exchange(n))

    batch = log.batch()

    assert len(batch.exchanges) == MAX_KEPT_EXCHANGES
    assert batch.exchanges[0].original == "original 3"
    assert batch.omitted == 3

    log.commit(batch, uuid4())
    assert log.batch().omitted == 0


# ---------------------------------------------------------------------------
# What the interpreter remembers
# ---------------------------------------------------------------------------
async def test_a_finished_translation_is_remembered_for_a_later_save() -> None:
    log = ExchangeLog()
    turn = InterpreterTurn(
        FakeGateway("Wo ist der Bahnhof?"),
        FakeTTS(),
        InterpreterSettings(self_language="hu", partner_language="de", speak=False),
        session_id=SESSION,
        log=log,
    )

    await translate(turn, "Hol van az állomás?", "hu")

    (kept,) = log.batch().exchanges
    assert kept == Exchange("Hol van az állomás?", "Wo ist der Bahnhof?", "hu", "de")


async def test_a_translation_that_did_not_finish_is_not_remembered() -> None:
    turn = interpreter(FakeGateway("Wo ist", complete=False))

    await translate(turn, "Hol van az állomás?", "hu")

    assert turn.log.batch().exchanges == ()


async def test_a_refused_utterance_is_not_remembered() -> None:
    turn = interpreter(FakeGateway(), partner=None)

    await translate(turn, "Szia", "hu")  # owner speaks first, no partner yet

    assert turn.log.batch().exchanges == ()


# ---------------------------------------------------------------------------
# The title
# ---------------------------------------------------------------------------
def test_the_title_names_the_languages_in_the_owners_own() -> None:
    hungarian = InterpreterSettings(self_language="hu", partner_language="de")
    english = InterpreterSettings(self_language="en", partner_language="hu")

    assert conversation_title(hungarian) == "Tolmácsolás · hu↔de"
    assert conversation_title(english) == "Interpreting · en↔hu"


def test_the_title_without_a_partner_is_just_the_label() -> None:
    assert conversation_title(InterpreterSettings(self_language="hu")) == "Tolmácsolás"


# ---------------------------------------------------------------------------
# The database saver, against a recording session
# ---------------------------------------------------------------------------
class RecordingSession:
    """Answers the repository's statements and records what it was asked."""

    user_id = USER

    def __init__(self, store: RecordingStore) -> None:
        self.store = store

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        store = self.store
        now = datetime.now(UTC)
        if query.startswith("insert into conversations"):
            conversation = uuid4()
            store.conversations[conversation] = args[1]
            return {
                "id": conversation,
                "title": args[1],
                "started_at": now,
                "last_activity_at": now,
            }
        if query.startswith("select id, title, started_at"):
            conversation_id = args[0]
            if conversation_id not in store.conversations:
                return None
            return {
                "id": conversation_id,
                "title": store.conversations[conversation_id],
                "started_at": now,
                "last_activity_at": now,
            }
        if query.startswith("insert into conversation_contents"):
            store.contents.append((args[1], args[2]))
            return {"id": len(store.contents)}
        if query.startswith("insert into conversation_turns"):
            store.roles.append(str(args[2]))
            return {
                "id": uuid4(),
                "conversation_id": args[1],
                "role": args[2],
                "language": args[4],
                "created_at": now,
            }
        raise AssertionError(f"Unexpected query: {query}")

    async def execute(self, query: str, *args: Any) -> None:
        self.store.touched += 1


class RecordingStore:
    def __init__(self) -> None:
        self.conversations: dict[UUID, Any] = {}
        self.contents: list[tuple[str, str | None]] = []
        self.roles: list[str] = []
        self.touched = 0
        self.rolled_back = 0

    def authenticated_session(self, user_id: UUID) -> Any:
        store = self

        class Ctx:
            async def __aenter__(self) -> RecordingSession:
                return RecordingSession(store)

            async def __aexit__(self, exc_type: object, *rest: object) -> None:
                if exc_type is not None:
                    store.rolled_back += 1

        return Ctx()


def saver_for(store: RecordingStore) -> DatabaseTranscriptSaver:
    return DatabaseTranscriptSaver(cast(Database, store))


def batch_of(*exchanges: Exchange, conversation_id: UUID | None = None) -> ExchangeBatch:
    return ExchangeBatch(
        exchanges=exchanges, upto=len(exchanges), omitted=0, conversation_id=conversation_id
    )


async def test_a_save_writes_one_conversation_of_paired_turns() -> None:
    store = RecordingStore()
    batch = batch_of(exchange(1), exchange(2, source="de", target="hu"))

    conversation_id = await saver_for(store).save(USER, "Tolmácsolás · hu↔de", batch)

    assert list(store.conversations) == [conversation_id]
    assert store.conversations[conversation_id] == "Tolmácsolás · hu↔de"
    assert store.contents == [
        ("original 1", "hu"),
        ("translation 1", "de"),
        ("original 2", "de"),
        ("translation 2", "hu"),
    ]


async def test_what_was_said_is_the_user_and_the_translation_the_assistant() -> None:
    store = RecordingStore()

    await saver_for(store).save(USER, "t", batch_of(exchange(1)))

    assert store.roles == [USER_ROLE, ASSISTANT_ROLE]


async def test_a_second_save_adds_to_the_same_conversation() -> None:
    store = RecordingStore()
    saver = saver_for(store)
    first = await saver.save(USER, "t", batch_of(exchange(1)))

    second = await saver.save(USER, "t", batch_of(exchange(2), conversation_id=first))

    assert second == first
    assert len(store.conversations) == 1
    assert len(store.contents) == 4


async def test_a_conversation_that_is_no_longer_there_is_not_written_into() -> None:
    store = RecordingStore()

    with pytest.raises(ConversationNotFoundError):
        await saver_for(store).save(USER, "t", batch_of(exchange(1), conversation_id=uuid4()))

    assert store.contents == []


async def test_blank_halves_are_skipped_rather_than_failing_the_save() -> None:
    store = RecordingStore()
    blank = Exchange("   ", "translation", "hu", "de")

    await saver_for(store).save(USER, "t", batch_of(blank, exchange(2)))

    assert [text for text, _ in store.contents] == ["original 2", "translation 2"]


# ---------------------------------------------------------------------------
# The route's save, called directly
# ---------------------------------------------------------------------------
class FakeSaver:
    def __init__(self, *, fail_first: bool = False) -> None:
        self.calls: list[tuple[UUID, str, ExchangeBatch]] = []
        self.fail_first = fail_first
        self.conversation = uuid4()

    async def save(self, user_id: UUID, title: str, batch: ExchangeBatch) -> UUID:
        self.calls.append((user_id, title, batch))
        if self.fail_first and len(self.calls) == 1:
            raise RuntimeError("DETAIL-THAT-MUST-NOT-LEAK")
        return self.conversation


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


def modes_with(saver: FakeSaver, *, interpreting: bool = True) -> Any:
    modes = voice_route._Modes(
        assistant=cast(Any, SimpleNamespace()),
        tts=FakeTTS(),
        gateway=FakeGateway(),
        user_id=USER,
        saver=saver,
    )
    if interpreting:
        modes.interpreter = InterpreterTurn(
            FakeGateway(),
            FakeTTS(),
            InterpreterSettings(self_language="hu", partner_language="de"),
            session_id=SESSION,
            log=modes.log,
        )
    return modes


async def ask_to_save(modes: Any) -> dict[str, Any]:
    socket = FakeSocket()
    voice = SimpleNamespace(session_id=SESSION)
    await voice_route._save(cast(Any, socket), cast(Any, voice), modes)
    (frame,) = socket.sent
    return frame


async def test_a_save_is_acknowledged_with_where_it_went() -> None:
    saver = FakeSaver()
    modes = modes_with(saver)
    modes.log.add(exchange(1))
    modes.log.add(exchange(2))

    frame = await ask_to_save(modes)

    assert frame["type"] == VoiceEventType.INTERPRETATION_SAVED.value
    assert frame["conversation_id"] == str(saver.conversation)
    assert frame["saved"] == 2
    assert frame["omitted"] == 0
    (call,) = saver.calls
    assert call[0] == USER
    assert call[1] == "Tolmácsolás · hu↔de"


async def test_saving_again_adds_only_what_was_said_since() -> None:
    saver = FakeSaver()
    modes = modes_with(saver)
    modes.log.add(exchange(1))
    await ask_to_save(modes)
    modes.log.add(exchange(2))

    frame = await ask_to_save(modes)

    assert frame["saved"] == 1
    first, second = saver.calls
    assert first[2].conversation_id is None
    assert second[2].conversation_id == saver.conversation
    assert [e.original for e in second[2].exchanges] == ["original 2"]


async def test_saving_with_nothing_new_says_so_and_writes_nothing() -> None:
    saver = FakeSaver()
    modes = modes_with(saver)

    frame = await ask_to_save(modes)

    assert frame["type"] == VoiceEventType.VOICE_ERROR.value
    assert frame["reason"] == "NOTHING_TO_SAVE"
    assert saver.calls == []


async def test_saving_outside_interpreter_mode_is_refused() -> None:
    saver = FakeSaver()
    modes = modes_with(saver, interpreting=False)
    modes.log.add(exchange(1))

    frame = await ask_to_save(modes)

    assert frame["reason"] == "NOT_INTERPRETING"
    assert saver.calls == []


async def test_a_failed_save_keeps_everything_and_can_be_asked_again() -> None:
    saver = FakeSaver(fail_first=True)
    modes = modes_with(saver)
    modes.log.add(exchange(1))

    failed = await ask_to_save(modes)
    retried = await ask_to_save(modes)

    assert failed["reason"] == "SAVE_FAILED"
    assert "DETAIL-THAT-MUST-NOT-LEAK" not in json.dumps(failed)
    assert retried["type"] == VoiceEventType.INTERPRETATION_SAVED.value
    assert retried["saved"] == 1
    assert saver.calls[1][2].conversation_id is None  # nothing had been written


# ---------------------------------------------------------------------------
# The socket
# ---------------------------------------------------------------------------
@contextmanager
def saving_client(saver: FakeSaver, gateway: FakeGateway) -> Iterator[TestClient]:
    with interpreter_client(gateway) as client:
        cast(Any, client.app).state.transcript_saver = saver
        yield client


def start_interpreting(socket: Any) -> None:
    socket.send_text(
        json.dumps({"type": "config", "mode": "interpreter", "self_language": "en", "speak": False})
    )
    _until(socket, "mode_changed")


def test_nothing_is_written_until_the_person_asks() -> None:
    saver = FakeSaver()
    with saving_client(saver, FakeGateway("What was I going to buy?")) as client:
        with client.websocket_connect("/v1/voice/session?access_token=good") as socket:
            start_interpreting(socket)
            socket.send_bytes(b"\x00\x01" * 160)
            _until(socket, "interpretation")

    assert saver.calls == []


def test_the_socket_saves_the_conversation_on_request() -> None:
    saver = FakeSaver()
    with saving_client(saver, FakeGateway("What was I going to buy?")) as client:
        with client.websocket_connect("/v1/voice/session?access_token=good") as socket:
            start_interpreting(socket)
            socket.send_bytes(b"\x00\x01" * 160)
            _until(socket, "interpretation")
            socket.send_text(json.dumps({"type": "save"}))
            saved = _until(socket, "interpretation_saved")[-1]

    assert saved["conversation_id"] == str(saver.conversation)
    assert saved["saved"] == 1
    (call,) = saver.calls
    assert call[1] == "Interpreting · en↔hu"
    (kept,) = call[2].exchanges
    assert kept.translation == "What was I going to buy?"
    assert kept.source_language == "hu"
    assert kept.target_language == "en"


def test_the_socket_refuses_to_save_before_interpreting() -> None:
    saver = FakeSaver()
    with saving_client(saver, FakeGateway()) as client:
        with client.websocket_connect("/v1/voice/session?access_token=good") as socket:
            socket.send_text(json.dumps({"type": "save"}))
            refused = _until(socket, "voice_error")[-1]

    assert refused["reason"] == "NOT_INTERPRETING"
    assert saver.calls == []
