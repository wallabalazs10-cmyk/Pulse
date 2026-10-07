"""G3 -- real Supabase sign-in, real token, real Pulse API. Opt-in only.

The one test that proves the identity chain in ``docs/authentication.md`` with
nothing faked: Supabase access token -> ``get_verified_identity`` (JWKS fetched
from the real project) -> ``get_current_user_id`` -> ``get_authenticated_session``
-> row level security -- through the two session routes the Flutter client
uses, against a Pulse API that is actually running.

Never part of a normal run. It is skipped unless **all** of these are set:

* ``SUPABASE_E2E_TEST=1`` -- the explicit opt-in; never set in CI;
* ``SUPABASE_E2E_TEST_EMAIL`` / ``SUPABASE_E2E_TEST_PASSWORD`` -- a throwaway
  user that exists in the configured (non-production) project. Environment
  only: no file, no fixture, no default, never printed.

Optional: ``PULSE_E2E_API_BASE_URL`` (default ``http://127.0.0.1:8000``, where
``scripts\\run_api.cmd`` serves). The API must be running with the same
``.env``; this test does not start one.

Safety comes from the repository's existing guard, not a second one:
``Settings`` refuses to load when ``SUPABASE_URL`` names a project listed in
``PRODUCTION_PROJECT_REFS`` (``_reject_production_target``). This test also
requires that guard to be *active* -- ``PRODUCTION_PROJECT_REFS`` non-empty --
and skips before any request when it is not, because "not proven production"
is not the same as "proven not production".

No secret reaches the output: assertion messages carry status codes and the
server's ``detail`` only; the password, the anon key and the access token are
never interpolated anywhere.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from app.common.config import Settings

SERVICE_ROOT = Path(__file__).resolve().parents[1]

OPTED_IN = os.environ.get("SUPABASE_E2E_TEST", "").strip() == "1"
EMAIL = os.environ.get("SUPABASE_E2E_TEST_EMAIL", "").strip()
PASSWORD = os.environ.get("SUPABASE_E2E_TEST_PASSWORD", "")
API_BASE_URL = os.environ.get("PULSE_E2E_API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

TIMEOUT = httpx.Timeout(20.0)
DEVICE_NAME = "pulse-e2e-auth-test"

pytestmark = pytest.mark.skipif(
    not (OPTED_IN and EMAIL and PASSWORD),
    reason=(
        "real Supabase auth E2E needs SUPABASE_E2E_TEST=1, "
        "SUPABASE_E2E_TEST_EMAIL and SUPABASE_E2E_TEST_PASSWORD"
    ),
)


def _safe(response: httpx.Response) -> str:
    """Status plus the server's own error fields -- never the raw body.

    The Pulse API answers with ``detail``; Supabase GoTrue with ``error_code``
    and ``msg`` (for example ``invalid_credentials``). None of these carries a
    credential, and nothing else from the body is echoed.
    """
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    parts = [f"HTTP {response.status_code}"]
    for key in ("detail", "error_code", "msg"):
        value = body.get(key)
        if value:
            parts.append(f"{key}={str(value)[:200]}")
    return " ".join(parts)


@pytest.fixture(scope="module")
def settings() -> Settings:
    """The app's own configuration from ``.env``, with its own production guard.

    Loading it runs ``_reject_production_target``; this fixture only adds the
    requirement that the guard was able to run at all.
    """
    loaded = Settings(_env_file=str(SERVICE_ROOT / ".env"))
    if loaded.is_production:
        pytest.skip("APP_ENV=production: this test never runs against production")
    if not loaded.production_refs:
        pytest.skip(
            "PRODUCTION_PROJECT_REFS is empty, so the project cannot be proven "
            "non-production; refusing to sign in"
        )
    if not loaded.supabase_url or loaded.supabase_anon_key is None:
        pytest.skip("SUPABASE_URL / SUPABASE_ANON_KEY are not configured in .env")
    ref = loaded.supabase_project_ref
    assert ref is not None and ref not in loaded.production_refs  # the guard, restated
    return loaded


@pytest.fixture(scope="module")
def api() -> Iterator[httpx.Client]:
    """A client for the running Pulse API. Opted in but not running -> a failure, not a skip."""
    with httpx.Client(base_url=API_BASE_URL, timeout=TIMEOUT) as client:
        try:
            health = client.get("/health")
        except httpx.HTTPError as error:
            pytest.fail(
                f"Pulse API is not reachable at {API_BASE_URL} ({type(error).__name__}); "
                "start it with scripts\\run_api.cmd"
            )
        assert health.status_code == 200, f"/health answered {_safe(health)}"
        yield client


@pytest.fixture(scope="module")
def signed_in(settings: Settings) -> tuple[str, UUID]:
    """A real access token and the user id Supabase Auth issued it for.

    The Supabase Auth REST endpoint the Flutter SDK's ``signInWithPassword``
    calls, used directly so no client SDK is added to the backend.
    """
    assert settings.supabase_anon_key is not None
    with httpx.Client(base_url=settings.supabase_url.rstrip("/"), timeout=TIMEOUT) as auth:
        response = auth.post(
            "/auth/v1/token",
            params={"grant_type": "password"},
            headers={"apikey": settings.supabase_anon_key.get_secret_value()},
            json={"email": EMAIL, "password": PASSWORD},
        )
    assert response.status_code == 200, f"Supabase sign-in failed: {_safe(response)}"
    payload = response.json()
    token = payload.get("access_token")
    user = payload.get("user") or {}
    assert isinstance(token, str) and token, "sign-in returned no access token"
    assert isinstance(user.get("id"), str), "sign-in returned no user id"
    return token, UUID(user["id"])


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# The chain
# ---------------------------------------------------------------------------
def test_sign_in_yields_a_real_token_for_a_real_user(signed_in: tuple[str, UUID]) -> None:
    token, user_id = signed_in
    assert token.count(".") == 2  # a JWT, three segments; its content stays out of the output
    assert isinstance(user_id, UUID)


def test_post_session_establishes_the_session_for_the_signed_in_user(
    api: httpx.Client, signed_in: tuple[str, UUID]
) -> None:
    """The client's first call after sign-in: the same payload shape it sends."""
    token, user_id = signed_in

    response = api.post(
        "/v1/auth/session",
        headers=_bearer(token),
        json={"platform": "linux", "device_name": DEVICE_NAME},
    )

    assert response.status_code == 200, f"POST /v1/auth/session: {_safe(response)}"
    body = response.json()
    assert UUID(body["user_id"]) == user_id  # the verified token, not a client claim
    assert body["device"]["device_name"] == DEVICE_NAME
    assert body["expires_at"] is not None


def test_get_session_reports_the_same_verified_identity(
    api: httpx.Client, signed_in: tuple[str, UUID]
) -> None:
    token, user_id = signed_in

    response = api.get("/v1/auth/session", headers=_bearer(token))

    assert response.status_code == 200, f"GET /v1/auth/session: {_safe(response)}"
    body = response.json()
    assert UUID(body["user_id"]) == user_id
    assert body["expires_at"] is not None


def test_a_forged_token_is_refused_by_the_same_verifier(api: httpx.Client) -> None:
    """Control: the verifier is really checking, not merely present."""
    response = api.get("/v1/auth/session", headers=_bearer("not.a.token"))

    assert response.status_code == 401, f"GET /v1/auth/session: {_safe(response)}"


def test_the_test_device_is_revoked_again(api: httpx.Client, signed_in: tuple[str, UUID]) -> None:
    """Leave the project as it was found: the device registered above is removed."""
    token, _ = signed_in

    devices = api.get("/v1/auth/devices", headers=_bearer(token))
    assert devices.status_code == 200, f"GET /v1/auth/devices: {_safe(devices)}"
    mine = [d for d in devices.json() if d.get("device_name") == DEVICE_NAME]
    assert mine, "the device registered by POST /v1/auth/session was not listed"

    for device in mine:
        revoked = api.delete(f"/v1/auth/devices/{device['id']}", headers=_bearer(token))
        assert revoked.status_code == 204, f"DELETE /v1/auth/devices: {_safe(revoked)}"
