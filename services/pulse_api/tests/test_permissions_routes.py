"""Permission Center route and guard tests (TASK 05).

No database. The session dependency is replaced with a fake so the routes and
the guard can be exercised without PostgreSQL; persistence and row level
security are covered in ``test_permissions_db.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from app.api import dependencies
from app.main import create_app
from app.permissions.capabilities import (
    Capability,
    PermissionDecision,
    PermissionState,
)
from app.permissions.guard import requires
from fastapi import Depends, FastAPI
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


USER_A = UUID("11111111-1111-4111-8111-111111111111")


class FakeSession:
    """Minimal stand-in for AuthenticatedSession backed by a dict."""

    def __init__(self, states: dict[str, str] | None = None) -> None:
        self.user_id = USER_A
        self.states = states or {}

    async def fetchval(self, query: str, *args: Any) -> Any:
        return self.states.get(str(args[1])) if "select state" in query else None

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        if "select capability" in query:
            return [
                {
                    "capability": cap,
                    "scope": "GLOBAL",
                    "state": state,
                    "granted_at": datetime.now(tz=UTC),
                    "updated_at": datetime.now(tz=UTC),
                }
                for cap, state in self.states.items()
            ]
        # bulk update ... returning capability
        return [{"capability": cap} for cap in self.states]

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        return {
            "capability": str(args[1]),
            "scope": str(args[2]),
            "state": str(args[3]),
            "granted_at": datetime.now(tz=UTC),
            "updated_at": datetime.now(tz=UTC),
        }


def client_with(session: FakeSession) -> Iterator[tuple[TestClient, FastAPI]]:
    app = create_app()

    async def identity() -> UUID:
        return USER_A

    app.dependency_overrides[dependencies.get_current_user_id] = identity
    app.dependency_overrides[dependencies.get_authenticated_session] = lambda: session
    with TestClient(app) as client:
        yield client, app
    app.dependency_overrides.clear()


@pytest.fixture
def granted_client() -> Iterator[tuple[TestClient, FastAPI]]:
    yield from client_with(FakeSession({Capability.MICROPHONE.value: "ALWAYS"}))


@pytest.fixture
def empty_client() -> Iterator[tuple[TestClient, FastAPI]]:
    yield from client_with(FakeSession())


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------
def test_list_reports_every_capability(empty_client: tuple[TestClient, FastAPI]) -> None:
    client, _ = empty_client

    response = client.get("/v1/permissions")

    assert response.status_code == 200
    body = response.json()
    assert {entry["capability"] for entry in body} == {c.value for c in Capability}


def test_untouched_capabilities_report_denied(
    empty_client: tuple[TestClient, FastAPI],
) -> None:
    """Never granted must read as DENIED, not as missing."""
    client, _ = empty_client

    body = client.get("/v1/permissions").json()

    assert all(entry["state"] == "DENIED" for entry in body)


def test_every_entry_explains_itself(empty_client: tuple[TestClient, FastAPI]) -> None:
    client, _ = empty_client

    body = client.get("/v1/permissions").json()

    assert all(entry["purpose"].strip() for entry in body)


def test_unavailable_capabilities_are_flagged(
    empty_client: tuple[TestClient, FastAPI],
) -> None:
    client, _ = empty_client

    body = {e["capability"]: e for e in client.get("/v1/permissions").json()}

    assert body["CAMERA"]["available"] is False
    assert body["SCREEN_VISION"]["available"] is False
    assert body["MICROPHONE"]["available"] is True


# ---------------------------------------------------------------------------
# Updating
# ---------------------------------------------------------------------------
def test_granting_an_available_capability_succeeds(
    empty_client: tuple[TestClient, FastAPI],
) -> None:
    client, _ = empty_client

    response = client.patch("/v1/permissions/MICROPHONE", json={"state": "ALWAYS"})

    assert response.status_code == 200
    assert response.json()["state"] == "ALWAYS"


@pytest.mark.parametrize("capability", ["CAMERA", "SCREEN_VISION"])
@pytest.mark.parametrize("state", ["ALWAYS", "SESSION"])
def test_granting_an_unavailable_capability_is_refused(
    empty_client: tuple[TestClient, FastAPI], capability: str, state: str
) -> None:
    """Storing a grant nothing honours would be a comfortable untruth."""
    client, _ = empty_client

    response = client.patch(f"/v1/permissions/{capability}", json={"state": state})

    assert response.status_code == 409


def test_denying_an_unavailable_capability_is_allowed(
    empty_client: tuple[TestClient, FastAPI],
) -> None:
    """Denying something that does not exist is harmless and keeps the UI simple."""
    client, _ = empty_client

    response = client.patch("/v1/permissions/CAMERA", json={"state": "DENIED"})

    assert response.status_code == 200


def test_unknown_capability_is_rejected(
    empty_client: tuple[TestClient, FastAPI],
) -> None:
    client, _ = empty_client

    response = client.patch("/v1/permissions/ROOT_ACCESS", json={"state": "ALWAYS"})

    assert response.status_code == 422


def test_invalid_state_is_rejected(empty_client: tuple[TestClient, FastAPI]) -> None:
    client, _ = empty_client

    response = client.patch("/v1/permissions/MICROPHONE", json={"state": "YES"})

    assert response.status_code == 422


def test_update_request_carries_no_ownership_field() -> None:
    """Structural guard: ownership must never become client-supplied."""
    from app.api.routes.permissions import PermissionUpdateRequest

    forbidden = {"user_id", "owner_id", "capability", "sub"}
    assert forbidden.isdisjoint(PermissionUpdateRequest.model_fields)


# ---------------------------------------------------------------------------
# Emergency controls
# ---------------------------------------------------------------------------
def test_pause_all_is_available(granted_client: tuple[TestClient, FastAPI]) -> None:
    client, _ = granted_client

    response = client.post("/v1/permissions/pause")

    assert response.status_code == 200
    assert response.json()["affected"] >= 0


def test_resume_all_is_available(granted_client: tuple[TestClient, FastAPI]) -> None:
    client, _ = granted_client

    response = client.post("/v1/permissions/resume")

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# The guard later tasks depend on
# ---------------------------------------------------------------------------
def test_guard_allows_a_granted_capability(
    granted_client: tuple[TestClient, FastAPI],
) -> None:
    client, app = granted_client

    @app.get("/test/protected")
    async def protected(
        _: PermissionDecision = Depends(requires(Capability.MICROPHONE)),
    ) -> dict[str, bool]:
        return {"reached": True}

    response = client.get("/test/protected")

    assert response.status_code == 200
    assert response.json() == {"reached": True}


def test_guard_denies_when_permission_is_missing(
    empty_client: tuple[TestClient, FastAPI],
) -> None:
    """The route body must never run. Fail closed."""
    client, app = empty_client
    reached = False

    @app.get("/test/protected")
    async def protected(
        _: PermissionDecision = Depends(requires(Capability.MICROPHONE)),
    ) -> dict[str, bool]:
        nonlocal reached
        reached = True
        return {"reached": True}

    response = client.get("/test/protected")

    assert response.status_code == 403
    assert reached is False
    assert response.json()["detail"]["capability"] == "MICROPHONE"
    assert response.json()["detail"]["reason"] == "NOT_GRANTED"


def test_guard_denies_a_paused_capability() -> None:
    client_iter = client_with(FakeSession({Capability.MICROPHONE.value: "PAUSED"}))
    client, app = next(client_iter)

    @app.get("/test/protected")
    async def protected(
        _: PermissionDecision = Depends(requires(Capability.MICROPHONE)),
    ) -> dict[str, bool]:
        return {"reached": True}

    response = client.get("/test/protected")

    assert response.status_code == 403
    assert response.json()["detail"]["reason"] == "PAUSED"


def test_guard_denies_an_unavailable_capability() -> None:
    """Even a stored ALWAYS on Vision must not open the route."""
    client_iter = client_with(FakeSession({Capability.SCREEN_VISION.value: "ALWAYS"}))
    client, app = next(client_iter)

    @app.get("/test/protected")
    async def protected(
        _: PermissionDecision = Depends(requires(Capability.SCREEN_VISION)),
    ) -> dict[str, bool]:
        return {"reached": True}

    response = client.get("/test/protected")

    assert response.status_code == 403
    assert response.json()["detail"]["reason"] == "NOT_AVAILABLE"


# ---------------------------------------------------------------------------
# Unauthenticated access
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/v1/permissions"),
        ("patch", "/v1/permissions/MICROPHONE"),
        ("post", "/v1/permissions/pause"),
        ("post", "/v1/permissions/resume"),
    ],
)
def test_permission_routes_require_authentication(method: str, path: str) -> None:
    app = create_app()
    with TestClient(app) as client:
        response = request_without_body_on_bodyless_methods(
            client, method, path, {"state": "ALWAYS"}
        )

    assert response.status_code in (401, 503)


def test_permission_state_enum_round_trips() -> None:
    for state in PermissionState:
        assert PermissionState(state.value) is state
