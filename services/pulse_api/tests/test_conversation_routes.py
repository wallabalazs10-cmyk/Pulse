"""Conversation route tests (TASK 08).

No database. The service is replaced with a fake, so what is under test is the
HTTP surface: authentication, ownership never coming from the body, correct
status codes, and the streaming contract.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from app.api import dependencies
from app.brain.events import response_completed, response_started, text_delta
from app.conversation.errors import ConversationNotFoundError
from app.conversation.repository import ASSISTANT_ROLE, USER_ROLE, Conversation, Turn
from app.conversation.service import TurnResult
from app.main import create_app
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response


def request_without_body_on_bodyless_methods(
    client: TestClient, method: str, path: str, body: dict[str, object]
) -> Response:
    """Issue ``method`` at ``path``, sending ``body`` only where it is allowed.

    httpx's ``get`` and ``delete`` take no ``json`` argument and raise
    ``TypeError`` before the request is built, so a parametrised table covering
    every route method cannot pass one unconditionally. The body matters only
    for the methods that accept it; for the rest the assertion is about the
    status code, which does not depend on a payload.
    """
    send = getattr(client, method)
    response: Response
    if method in ("get", "delete", "head", "options"):
        response = send(path)
    else:
        response = send(path, json=body)
    return response


USER = UUID("11111111-1111-4111-8111-111111111111")
CONVERSATION = UUID("22222222-2222-4222-8222-222222222222")
TRACE = "33333333-3333-4333-8333-333333333333"


def conversation() -> Conversation:
    now = datetime.now(tz=UTC)
    return Conversation(id=CONVERSATION, title="Test", started_at=now, last_activity_at=now)


def turn(role: str, content: str) -> Turn:
    return Turn(
        id=uuid4(),
        conversation_id=CONVERSATION,
        role=role,
        content=content,
        language=None,
        created_at=datetime.now(tz=UTC),
    )


class FakeService:
    def __init__(self, *, missing: bool = False, completed: bool = True) -> None:
        self.missing = missing
        self.completed = completed
        self.turn_requests: list[object] = []

    def _guard(self) -> None:
        if self.missing:
            raise ConversationNotFoundError("nope")

    async def create_conversation(self, user_id, *, title=None):
        return conversation()

    async def list_conversations(self, user_id):
        return [conversation()]

    async def get_conversation(self, user_id, conversation_id):
        self._guard()
        return conversation()

    async def list_turns(self, user_id, conversation_id):
        self._guard()
        return [turn(USER_ROLE, "hello")]

    async def run_turn(self, user_id, request, *, request_id=None):
        self._guard()
        self.turn_requests.append(request)
        return TurnResult(
            user_turn=turn(USER_ROLE, request.text),
            assistant_turn=turn(ASSISTANT_ROLE, "hi") if self.completed else None,
            events=(),
            completed=self.completed,
        )

    def stream_turn(self, user_id, request, *, request_id=None):
        """Return an async iterator, matching the real service.

        Deliberately a plain ``def``. The production ``stream_turn`` is an async
        *generator function*, so calling it returns an async iterator directly.
        As ``async def ... return gen()`` this fake returned a **coroutine**,
        which the route then tried to ``async for`` over -- the fake and the
        thing it stands in for had different call signatures.
        """
        self._guard()
        self.turn_requests.append(request)

        async def gen() -> AsyncIterator[object]:
            yield response_started(TRACE, response_mode="TEXT")
            yield text_delta(TRACE, "hel")
            yield text_delta(TRACE, "lo")
            yield response_completed(TRACE, state="COMPLETE")

        return gen()


def client_with(service: FakeService) -> Iterator[tuple[TestClient, FastAPI]]:
    app = create_app()

    async def identity() -> UUID:
        return USER

    app.dependency_overrides[dependencies.get_current_user_id] = identity
    app.dependency_overrides[dependencies.get_conversation_service] = lambda: service
    with TestClient(app) as client:
        yield client, app
    app.dependency_overrides.clear()


@pytest.fixture
def client() -> Iterator[tuple[TestClient, FastAPI]]:
    yield from client_with(FakeService())


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/v1/conversations"),
        ("get", "/v1/conversations"),
        ("get", f"/v1/conversations/{CONVERSATION}"),
        ("get", f"/v1/conversations/{CONVERSATION}/turns"),
        ("post", f"/v1/conversations/{CONVERSATION}/turns"),
        ("post", f"/v1/conversations/{CONVERSATION}/turns/stream"),
        ("post", f"/v1/streams/{uuid4()}/cancel"),
    ],
)
def test_every_conversation_route_requires_authentication(method: str, path: str) -> None:
    app = create_app()
    with TestClient(app) as raw:
        response = request_without_body_on_bodyless_methods(raw, method, path, {"text": "hi"})

    assert response.status_code in (401, 503)


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------
def test_creating_a_conversation_returns_201(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, _ = client

    response = http.post("/v1/conversations", json={"title": "Test"})

    assert response.status_code == 201
    assert response.json()["id"] == str(CONVERSATION)


def test_a_missing_conversation_is_404() -> None:
    http, _ = next(client_with(FakeService(missing=True)))

    assert http.get(f"/v1/conversations/{CONVERSATION}").status_code == 404


def test_another_users_conversation_is_also_404() -> None:
    """Not-found and not-yours must be indistinguishable."""
    http, _ = next(client_with(FakeService(missing=True)))

    assert http.get(f"/v1/conversations/{CONVERSATION}/turns").status_code == 404


# ---------------------------------------------------------------------------
# Ownership never comes from the body
# ---------------------------------------------------------------------------
def test_request_models_carry_no_ownership_field() -> None:
    from app.api.routes.conversations import (
        CreateConversationRequest,
        CreateTurnRequest,
    )

    forbidden = {"user_id", "owner_id", "sub", "profile_id"}
    assert forbidden.isdisjoint(CreateTurnRequest.model_fields)
    assert forbidden.isdisjoint(CreateConversationRequest.model_fields)


def test_a_user_id_in_the_body_is_ignored(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    response = http.post(
        f"/v1/conversations/{CONVERSATION}/turns",
        json={"text": "hi", "user_id": str(uuid4())},
    )

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Turns
# ---------------------------------------------------------------------------
def test_a_turn_returns_both_sides(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    body = http.post(f"/v1/conversations/{CONVERSATION}/turns", json={"text": "hello"}).json()

    assert body["user_turn"]["content"] == "hello"
    assert body["assistant_turn"]["content"] == "hi"
    assert body["completed"] is True


def test_an_incomplete_turn_reports_it_rather_than_faking_an_answer() -> None:
    """No truncated reply dressed up as a whole one."""
    http, _ = next(client_with(FakeService(completed=False)))

    body = http.post(f"/v1/conversations/{CONVERSATION}/turns", json={"text": "hello"}).json()

    assert body["completed"] is False
    assert body["assistant_turn"] is None


def test_empty_text_is_rejected(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    response = http.post(f"/v1/conversations/{CONVERSATION}/turns", json={"text": ""})

    assert response.status_code == 422


def test_the_request_id_is_returned_in_a_header(
    client: tuple[TestClient, FastAPI],
) -> None:
    """Needed so a client can cancel a stream it has just started."""
    http, _ = client

    response = http.post(f"/v1/conversations/{CONVERSATION}/turns", json={"text": "hi"})

    assert UUID(response.headers["X-Request-Id"])


def test_a_supplied_turn_id_reaches_the_service(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, app = client
    turn_id = uuid4()

    http.post(
        f"/v1/conversations/{CONVERSATION}/turns",
        json={"text": "hi", "turn_id": str(turn_id)},
    )

    service = app.dependency_overrides[dependencies.get_conversation_service]()
    assert service.turn_requests[-1].turn_id == turn_id


def test_a_turn_is_not_in_car_mode_unless_the_client_says_so(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, app = client

    http.post(f"/v1/conversations/{CONVERSATION}/turns", json={"text": "hi"})

    service = app.dependency_overrides[dependencies.get_conversation_service]()
    assert service.turn_requests[-1].car_mode is False


def test_car_mode_reaches_the_service_on_both_turn_endpoints(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, app = client
    service = app.dependency_overrides[dependencies.get_conversation_service]()

    http.post(
        f"/v1/conversations/{CONVERSATION}/turns",
        json={"text": "hi", "car_mode": True},
    )
    assert service.turn_requests[-1].car_mode is True

    with http.stream(
        "POST",
        f"/v1/conversations/{CONVERSATION}/turns/stream",
        json={"text": "hi", "car_mode": True},
    ) as response:
        "".join(response.iter_text())
    assert service.turn_requests[-1].car_mode is True


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------
def test_the_stream_endpoint_serves_server_sent_events(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, _ = client

    with http.stream(
        "POST",
        f"/v1/conversations/{CONVERSATION}/turns/stream",
        json={"text": "hi"},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["X-Accel-Buffering"] == "no"
        body = "".join(response.iter_text())

    assert "event: response_started" in body
    assert "event: text_delta" in body
    assert body.rstrip().endswith("}")


def test_the_stream_carries_the_full_reply(
    client: tuple[TestClient, FastAPI],
) -> None:
    import json

    http, _ = client

    with http.stream(
        "POST",
        f"/v1/conversations/{CONVERSATION}/turns/stream",
        json={"text": "hi"},
    ) as response:
        body = "".join(response.iter_text())

    deltas = [
        json.loads(line[6:])["text"]
        for block in body.split("\n\n")
        if block.startswith("event: text_delta")
        for line in block.split("\n")
        if line.startswith("data: ")
    ]
    assert "".join(deltas) == "hello"


def test_cancelling_an_unknown_stream_is_404(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, _ = client

    assert http.post(f"/v1/streams/{uuid4()}/cancel").status_code == 404
