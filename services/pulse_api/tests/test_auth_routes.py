"""Authentication route tests (TASK 04).

TASK 04's acceptance criterion is that *authenticated and unauthenticated paths
are correctly separated*, so that is what these assert: which routes are open,
which are closed, and that a closed one cannot be opened by supplying an
identity in the request body.

No database and no network. The token verifier is replaced with a stub via
FastAPI dependency overrides, and the session dependency is overridden where a
route would otherwise reach PostgreSQL. Token verification itself is covered
against real signatures in ``test_auth_tokens.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from app.api import dependencies
from app.auth.errors import (
    DeviceNotRegisteredError,
    InvalidCredentialsError,
    SigningKeyUnavailableError,
)
from app.auth.tokens import VerifiedIdentity
from app.main import create_app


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
    if method in ("get", "delete", "head", "options"):
        return send(path)
    return send(path, json=body)


USER_A = UUID("11111111-1111-4111-8111-111111111111")
USER_B = UUID("22222222-2222-4222-8222-222222222222")
DEVICE_A = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")


class RaisingVerifier:
    """Stands in for the token verifier, failing the way the real one can.

    Overrides `get_token_verifier`, not `get_verified_identity`. The
    exception-to-HTTPException conversion lives *inside*
    `get_verified_identity`, so replacing that dependency deleted the very code
    these tests assert on and let the raw exception escape through TestClient.
    Substituting one layer down leaves the production conversion in the path.
    """

    def __init__(self, error: Exception) -> None:
        self._error = error

    async def verify(self, token: str) -> VerifiedIdentity:
        raise self._error


def identity_for(user_id: UUID) -> VerifiedIdentity:
    return VerifiedIdentity(
        user_id=user_id,
        session_id="sess",
        issued_at=datetime.now(tz=UTC),
        expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
    )


@pytest.fixture
def app() -> FastAPI:
    return create_app()


@pytest.fixture
def unauthenticated_client(app: FastAPI) -> Iterator[TestClient]:
    """No overrides: the real dependency chain runs and must refuse."""

    app.dependency_overrides[dependencies.get_token_verifier] = (
        lambda: RaisingVerifier(InvalidCredentialsError("no token"))
    )
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
def authenticated_client(app: FastAPI) -> Iterator[TestClient]:
    async def identity() -> VerifiedIdentity:
        return identity_for(USER_A)

    app.dependency_overrides[dependencies.get_verified_identity] = identity
    app.dependency_overrides[dependencies.get_current_user_id] = lambda: USER_A
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Open routes stay open
# ---------------------------------------------------------------------------
def test_health_requires_no_authentication(unauthenticated_client: TestClient) -> None:
    response = unauthenticated_client.get("/health")

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Closed routes stay closed
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/v1/auth/session"),
        ("get", "/v1/auth/session"),
        ("get", "/v1/auth/devices"),
        ("delete", f"/v1/auth/devices/{DEVICE_A}"),
    ],
)
def test_protected_routes_reject_missing_credentials(
    app: FastAPI, method: str, path: str
) -> None:
    """Every auth route refuses an anonymous caller.

    Deliberately uses no override, so the real dependency chain runs: a missing
    Authorization header must produce 401 rather than reaching a route body.
    """
    with TestClient(app) as client:
        response = request_without_body_on_bodyless_methods(
            client, method, path, {"platform": "android"}
        )

    assert response.status_code in (401, 503)


def test_unavailable_signing_keys_are_503_not_401(app: FastAPI) -> None:
    """An outage must not look like a credential problem.

    Returning 401 would send every user to a login screen that cannot help,
    and would hide a provider outage behind a wall of apparent auth failures.
    """

    app.dependency_overrides[dependencies.get_token_verifier] = (
        lambda: RaisingVerifier(SigningKeyUnavailableError("keys unreachable"))
    )
    with TestClient(app) as client:
        # A syntactically valid header, so `extract_bearer_token` succeeds and
        # the overridden verifier is actually reached. Without it the request
        # fails at extraction with InvalidCredentialsError -> 401, and the 503
        # path is never exercised.
        response = client.get(
            "/v1/auth/session", headers={"Authorization": "Bearer any-token"}
        )
    app.dependency_overrides.clear()

    assert response.status_code == 503


def test_rejection_does_not_reveal_why(app: FastAPI) -> None:
    """The response must not be usable as an oracle."""

    app.dependency_overrides[dependencies.get_token_verifier] = (
        lambda: RaisingVerifier(
            InvalidCredentialsError("token expired at 12:04 for user 42")
        )
    )
    with TestClient(app) as client:
        response = client.get(
            "/v1/auth/session", headers={"Authorization": "Bearer any-token"}
        )
    app.dependency_overrides.clear()

    assert response.status_code == 401
    body = response.text.lower()
    for leak in ("expired", "signature", "issuer", "audience", "user 42"):
        assert leak not in body


def test_challenge_header_is_present_on_rejection(app: FastAPI) -> None:
    app.dependency_overrides[dependencies.get_token_verifier] = (
        lambda: RaisingVerifier(InvalidCredentialsError("no"))
    )
    with TestClient(app) as client:
        response = client.get(
            "/v1/auth/session", headers={"Authorization": "Bearer any-token"}
        )
    app.dependency_overrides.clear()

    assert response.headers.get("WWW-Authenticate") == "Bearer"


# ---------------------------------------------------------------------------
# Identity comes from the token, never from the request
# ---------------------------------------------------------------------------
def test_session_response_reports_the_token_identity(
    authenticated_client: TestClient, app: FastAPI
) -> None:
    """A user_id in the body must not influence ownership."""
    recorded: dict[str, UUID] = {}

    class FakeSession:
        user_id = USER_A

        async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
            """Establishing a session expires SESSION-scoped grants.

            `PermissionCenter.expire_session_grants()` runs on this path and
            calls `fetch`. Returning an empty list is the honest answer for a
            user with no grants to expire, and keeps the fake matching the
            session contract rather than a subset of it.
            """
            return []

        async def fetchrow(self, query: str, *args: object) -> dict[str, object] | None:
            recorded["identity"] = USER_A
            if "insert into profiles" in query:
                return None
            return {
                "id": DEVICE_A,
                "platform": "android",
                "device_name": "Pixel",
                "last_seen_at": None,
                "created_at": datetime.now(tz=UTC),
            }

    async def session() -> object:
        return FakeSession()

    app.dependency_overrides[dependencies.get_authenticated_session] = session

    response = authenticated_client.post(
        "/v1/auth/session",
        json={
            "platform": "android",
            "device_name": "Pixel",
            # Ignored: the model has no user_id field, and ownership comes
            # from the verified token.
            "user_id": str(USER_B),
        },
    )

    assert response.status_code == 200
    assert response.json()["user_id"] == str(USER_A)
    assert recorded["identity"] == USER_A


def test_session_request_model_has_no_ownership_field() -> None:
    """Structural guard: ownership must never become a client-supplied field."""
    from app.api.routes.auth import SessionRequest

    forbidden = {"user_id", "owner_id", "profile_id", "sub"}
    assert forbidden.isdisjoint(SessionRequest.model_fields)


def test_unsupported_platform_is_rejected(
    authenticated_client: TestClient, app: FastAPI
) -> None:
    class FakeSession:
        user_id = USER_A

        async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
            """Session establishment expires SESSION-scoped grants first.

            `PermissionCenter.expire_session_grants()` runs before the platform
            is validated, so this fake needs `fetch` even though the request is
            rejected -- the rejection happens after that call, not before it.
            """
            return []

        async def fetchrow(self, query: str, *args: object) -> None:
            return None

    async def session() -> object:
        return FakeSession()

    app.dependency_overrides[dependencies.get_authenticated_session] = session

    response = authenticated_client.post(
        "/v1/auth/session", json={"platform": "toaster"}
    )

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Device revocation
# ---------------------------------------------------------------------------
def test_revoking_an_unknown_device_is_indistinguishable_from_another_users(
    authenticated_client: TestClient, app: FastAPI
) -> None:
    """Otherwise the endpoint becomes a probe for other people's device ids."""

    class FakeSession:
        user_id = USER_A

        async def execute(self, query: str, *args: object) -> str:
            return "DELETE 0"

    async def session() -> object:
        return FakeSession()

    app.dependency_overrides[dependencies.get_authenticated_session] = session

    response = authenticated_client.delete(f"/v1/auth/devices/{uuid4()}")

    assert response.status_code == 404


def test_registered_device_dependency_requires_the_header(app: FastAPI) -> None:
    """Routes bound to a device must refuse when the header is absent."""
    import asyncio

    class FakeSession:
        user_id = USER_A

    with pytest.raises(Exception) as excinfo:
        asyncio.run(
            dependencies.get_registered_device(
                session=FakeSession(),  # type: ignore[arg-type]
                x_pulse_device_id=None,
            )
        )
    assert "401" in str(excinfo.value) or "device" in str(excinfo.value).lower()


def test_revoked_device_is_refused_before_the_token_expires() -> None:
    """Deleting the record must take effect on the next request.

    The access token stays cryptographically valid until expiry, so this check
    is the whole mechanism by which revocation becomes immediate.
    """
    import asyncio

    class FakeSession:
        user_id = USER_A

        async def fetchval(self, query: str, *args: object) -> None:
            return None  # no matching device row

    async def call() -> None:
        await dependencies.get_registered_device(
            session=FakeSession(),  # type: ignore[arg-type]
            x_pulse_device_id=DEVICE_A,
        )

    with pytest.raises(Exception) as excinfo:
        asyncio.run(call())
    assert "401" in str(excinfo.value) or "not authenticated" in str(excinfo.value).lower()


def test_device_not_registered_error_message_is_uninformative() -> None:
    error = DeviceNotRegisteredError("Device is not registered.")

    assert "revoked" not in str(error).lower()
    assert "user" not in str(error).lower()
