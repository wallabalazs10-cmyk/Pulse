"""Memory route tests (TASK 12).

No database. The session dependency is replaced with a fake, so what is under
test is the HTTP surface: authentication, permission gating, ownership never
coming from the body, and that a vector is never exposed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx import Response

from app.api import dependencies
from app.api.routes import memories
from app.main import create_app
from app.memory.repository import (
    ConfirmationState,
    Memory,
    MemoryCategory,
    MemoryConfidence,
    MemorySource,
)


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
    send: Callable[..., Response] = getattr(client, method)
    if method in ("get", "delete", "head", "options"):
        return send(path)
    return send(path, json=body)


USER = UUID("11111111-1111-4111-8111-111111111111")
MEMORY = UUID("22222222-2222-4222-8222-222222222222")


def memory(**overrides: Any) -> Memory:
    now = datetime.now(tz=UTC)
    defaults: dict[str, Any] = {
        "id": MEMORY,
        "category": MemoryCategory.PREFERENCE,
        "title": "Prefers tea",
        "summary": None,
        "source_type": MemorySource.EXPLICIT,
        "tags": ("tea",),
        "importance": 50,
        "confidence": MemoryConfidence.HIGH,
        "confirmation_state": ConfirmationState.CONFIRMED,
        "device_origin": None,
        "expires_at": None,
        "deleted_at": None,
        "created_at": now,
        "updated_at": now,
        "revision": 1,
        "is_indexed": False,
    }
    return Memory(**{**defaults, **overrides})


class FakeSession:
    """Backs both the PermissionCenter and the MemoryRepository."""

    def __init__(self, *, permitted: bool = True) -> None:
        self.user_id = USER
        self.permitted = permitted
        self.writes: list[str] = []

    async def fetchval(self, query: str, *args: Any) -> Any:
        if "select state from permissions" in query:
            return "ALWAYS" if self.permitted else None
        return 0

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        if "from memories" in query:
            return [_row()]
        if "memory_revisions" in query:
            return [_revision_row()]
        return []

    async def fetchrow(self, query: str, *args: Any) -> Any:
        if "insert into memories" in query or "update memories" in query:
            self.writes.append(query)
            return _row()
        if "from memories" in query:
            return _row()
        return None

    async def execute(self, query: str, *args: Any) -> str:
        self.writes.append(query)
        return "UPDATE 1"


def _row() -> dict[str, Any]:
    now = datetime.now(tz=UTC)
    return {
        "id": MEMORY,
        "category": "PREFERENCE",
        "title": "Prefers tea",
        "summary": None,
        "source_type": "EXPLICIT",
        "tags": ["tea"],
        "importance": 50,
        "confidence": "HIGH",
        "confirmation_state": "CONFIRMED",
        "device_origin": None,
        "expires_at": None,
        "deleted_at": None,
        "created_at": now,
        "updated_at": now,
        "revision": 1,
        "is_indexed": False,
    }


def _revision_row() -> dict[str, Any]:
    return {
        "id": uuid4(),
        "memory_id": MEMORY,
        "revision": 1,
        "payload_json": {"title": "Prefers tea"},
        "changed_at": datetime.now(tz=UTC),
        "changed_by": "USER",
    }


def client_with(session: FakeSession) -> Iterator[tuple[TestClient, FastAPI]]:
    app = create_app()

    async def identity() -> UUID:
        return USER

    app.dependency_overrides[dependencies.get_current_user_id] = identity
    app.dependency_overrides[dependencies.get_authenticated_session] = lambda: session
    with TestClient(app) as client:
        yield client, app
    app.dependency_overrides.clear()


@pytest.fixture
def client() -> Iterator[tuple[TestClient, FastAPI]]:
    yield from client_with(FakeSession())


# ---------------------------------------------------------------------------
# Authentication and permission
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/v1/memories"),
        ("post", "/v1/memories"),
        ("get", f"/v1/memories/{MEMORY}"),
        ("patch", f"/v1/memories/{MEMORY}"),
        ("delete", f"/v1/memories/{MEMORY}"),
        ("delete", "/v1/memories"),
        ("get", f"/v1/memories/{MEMORY}/revisions"),
        ("get", f"/v1/memories/{MEMORY}/explain"),
    ],
)
def test_every_memory_route_requires_authentication(method: str, path: str) -> None:
    app = create_app()
    with TestClient(app) as raw:
        response = request_without_body_on_bodyless_methods(
            raw, method, path, {"title": "x"}
        )

    assert response.status_code in (401, 503)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/v1/memories"),
        ("post", "/v1/memories"),
        ("get", f"/v1/memories/{MEMORY}"),
        ("delete", "/v1/memories"),
        ("get", f"/v1/memories/{MEMORY}/explain"),
    ],
)
def test_every_memory_route_requires_the_capability(method: str, path: str) -> None:
    """Disabling long-term memory must close reads as well as writes."""
    http, _ = next(client_with(FakeSession(permitted=False)))

    response = request_without_body_on_bodyless_methods(
        http, method, path, {"title": "x"}
    )

    assert response.status_code == 403
    assert response.json()["detail"]["capability"] == "LONG_TERM_MEMORY"


def test_nothing_is_written_when_the_capability_is_denied() -> None:
    """Fail closed before the handler runs."""
    session = FakeSession(permitted=False)
    http, _ = next(client_with(session))

    http.post("/v1/memories", json={"title": "Should not persist"})

    assert session.writes == []


# ---------------------------------------------------------------------------
# Ownership never comes from the request
# ---------------------------------------------------------------------------
def test_request_models_carry_no_ownership_or_source_field() -> None:
    """A caller that could label its own writes would make `explain` a lie."""
    from app.api.routes.memories import EditMemoryRequest, SaveMemoryRequest

    forbidden = {"user_id", "owner_id", "sub", "source_type", "confidence"}
    assert forbidden.isdisjoint(SaveMemoryRequest.model_fields)
    assert forbidden.isdisjoint(EditMemoryRequest.model_fields)


def test_a_user_id_in_the_body_is_ignored(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    response = http.post(
        "/v1/memories", json={"title": "Tea", "user_id": str(uuid4())}
    )

    assert response.status_code == 201


# ---------------------------------------------------------------------------
# The vector is never exposed
# ---------------------------------------------------------------------------
def test_the_response_reports_index_state_not_the_vector(
    client: tuple[TestClient, FastAPI],
) -> None:
    """1536 floats per memory would dwarf the content and mean nothing."""
    http, _ = client

    body = http.get(f"/v1/memories/{MEMORY}").json()

    assert body["is_indexed"] is False
    assert "embedding" not in body
    assert "vector" not in body


def test_the_list_response_never_carries_a_vector(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, _ = client

    for entry in http.get("/v1/memories").json():
        assert "embedding" not in entry


def test_the_response_model_has_no_embedding_field() -> None:
    from app.api.routes.memories import MemoryResponse

    assert "embedding" not in MemoryResponse.model_fields
    assert "is_indexed" in MemoryResponse.model_fields


# ---------------------------------------------------------------------------
# CRUD surface
# ---------------------------------------------------------------------------
def test_saving_returns_201(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    response = http.post("/v1/memories", json={"title": "Prefers tea"})

    assert response.status_code == 201
    assert response.json()["title"] == "Prefers tea"


def test_an_empty_title_is_rejected(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    assert http.post("/v1/memories", json={"title": ""}).status_code == 422


def test_an_out_of_range_importance_is_rejected(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, _ = client

    response = http.post("/v1/memories", json={"title": "x", "importance": 900})

    assert response.status_code == 422


def test_an_unknown_category_is_rejected(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    response = http.post("/v1/memories", json={"title": "x", "category": "NONSENSE"})

    assert response.status_code == 422


def test_deleting_returns_204(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    assert http.delete(f"/v1/memories/{MEMORY}").status_code == 204


def test_delete_all_reports_a_count(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    response = http.request("DELETE", "/v1/memories")

    assert response.status_code == 200
    assert "deleted" in response.json()


def test_revisions_are_listed(client: tuple[TestClient, FastAPI]) -> None:
    http, _ = client

    body = http.get(f"/v1/memories/{MEMORY}/revisions").json()

    assert body[0]["revision"] == 1
    assert body[0]["changed_by"] == "USER"


def test_explain_reports_why_the_memory_exists(
    client: tuple[TestClient, FastAPI],
) -> None:
    http, _ = client

    body = http.get(f"/v1/memories/{MEMORY}/explain").json()

    assert body["source_type"] == "EXPLICIT"
    assert body["reason"]
    assert "is_indexed" in body


# ---------------------------------------------------------------------------
# Search is not here
# ---------------------------------------------------------------------------
def test_static_routes_are_declared_before_the_parameterised_one() -> None:
    """Otherwise `/{memory_id}` swallows `/search` and rejects it as a UUID.

    FastAPI matches in declaration order, so this ordering is load-bearing
    rather than stylistic.

    Asserted against ``memories.router`` rather than ``create_app().routes``.
    The router is where declaration order is actually decided, and it is the
    stable public object: FastAPI 0.141.1 stores an included router in
    ``app.routes`` as a private ``_IncludedRouter`` with no ``path`` and no
    ``routes``, so the previous version of this test filtered every real route
    away and compared an empty list. It failed while the ordering it guards was
    perfectly correct — and it would break again on the next internal change.
    """
    routes = memories.router.routes
    paths = [route.path for route in routes if isinstance(route, APIRoute)]
    assert len(paths) == len(routes)  # every route of this router is a real APIRoute
    parameterised = paths.index("/v1/memories/{memory_id}")

    # Each static route individually, so a regression names the one that moved.
    assert paths.index("/v1/memories/search") < parameterised
    assert paths.index("/v1/memories/index") < parameterised

    # Nothing static may be declared after it either, which is the rule the two
    # assertions above are only examples of.
    static_after = [
        path
        for path in paths[parameterised:]
        if path.startswith("/v1/memories/") and "{" not in path
    ]
    assert static_after == [], f"static routes declared too late: {static_after}"
