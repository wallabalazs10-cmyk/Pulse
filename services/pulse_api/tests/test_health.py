"""Health endpoint tests (TASK 01 acceptance)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.common.config import SERVICE_NAME, SERVICE_VERSION, get_settings
from app.main import create_app


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == SERVICE_NAME
    assert body["version"] == SERVICE_VERSION
    assert body["environment"] == "development"


def test_health_reports_configured_environment(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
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
    monkeypatch.setenv("APP_ENV", "production")
    get_settings.cache_clear()

    client = TestClient(create_app())

    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_unknown_route_returns_404(client: TestClient) -> None:
    """No product endpoints exist yet; Task 01 ships only /health."""
    assert client.get("/v1/conversations").status_code == 404
