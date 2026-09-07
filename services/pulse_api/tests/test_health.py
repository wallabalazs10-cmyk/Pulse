"""Health endpoint tests (TASK 01 acceptance)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.common.config import SERVICE_NAME, SERVICE_VERSION, get_settings
from app.common.env_registry import required_names
from app.main import create_app


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == SERVICE_NAME
    assert body["version"] == SERVICE_VERSION
    assert body["environment"] == "development"


def _satisfy_required(monkeypatch: pytest.MonkeyPatch, environment: str) -> None:
    """Set every variable ``environment`` requires before building the app.

    `create_app()` validates configuration at startup, so a test that only sets
    `APP_ENV` now fails on missing provider credentials before reaching its own
    assertion. Derived from the registry rather than a fixed list, so tightening
    the contract again cannot silently invalidate these tests.
    """
    defaults = {
        "APP_ENV": environment,
        "SUPABASE_URL": "https://prod-ref.supabase.co",
        "SUPABASE_ANON_KEY": "anon",
        "SUPABASE_SERVICE_ROLE_KEY": "service-role",
        "SUPABASE_JWT_JWKS_URL": "https://prod-ref.supabase.co/auth/v1/jwks.json",
        "SUPABASE_JWT_ISSUER": "https://prod-ref.supabase.co/auth/v1",
        "DATABASE_URL": "postgresql://u:p@h:5432/db",
        "ANTHROPIC_MODEL": "claude-test-model",
    }
    for name in required_names(environment):
        monkeypatch.setenv(name, defaults.get(name, f"test-{name.lower()}"))


def test_health_reports_configured_environment(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _satisfy_required(monkeypatch, "staging")
    get_settings.cache_clear()

    response = TestClient(create_app()).get("/health")

    assert response.status_code == 200
    assert response.json()["environment"] == "staging"


def test_health_does_not_leak_configuration(client: TestClient) -> None:
    """The health payload must expose service identity only.

    Guards against a future change casually adding a database URL, provider key
    or other configuration value to this unauthenticated endpoint.
    """
    body = client.get("/health").json()

    assert set(body) == {"status", "service", "version", "environment"}


def test_docs_disabled_outside_development(monkeypatch: pytest.MonkeyPatch) -> None:
    _satisfy_required(monkeypatch, "production")
    get_settings.cache_clear()

    client = TestClient(create_app())

    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_unknown_route_returns_404(client: TestClient) -> None:
    """A path that matches no route is a 404, not an auth challenge.

    Originally asserted this of `/v1/conversations`, when Task 01 shipped only
    `/health`. TASK 08 created that route, so it now exists and is protected:
    401 became the correct answer and the test was asserting an expired fact.
    The intent -- an unrouted path is a 404 -- is unchanged, so it is asserted
    against a path that genuinely matches nothing.
    """
    assert client.get("/v1/no-such-endpoint").status_code == 404
