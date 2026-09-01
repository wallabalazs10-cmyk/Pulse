"""Shared test fixtures.

Task 01 needs only an app + client fixture. Later tasks add fixtures for
authenticated identities, database sessions and mocked provider adapters
(Repository Blueprint §21: use mock model/voice/knowledge adapters in tests).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common.config import Settings, get_settings
from app.common.env_registry import REGISTRY
from app.main import create_app


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give every test a clean, explicit development configuration.

    Without this, ``create_app()`` reads the developer's local ``.env`` and any
    exported shell variables, so a machine configured for staging would fail
    tests that assert development behaviour -- and the failure would look like a
    bug in the endpoint rather than test contamination.

    Three things are isolated:

    * the dotenv file is disabled for the duration of the test;
    * every registered variable is removed from the process environment;
    * ``APP_ENV`` is pinned to ``development``.

    All three are undone by ``monkeypatch`` at teardown, so application
    behaviour outside the test suite is unchanged. Individual tests may still
    override any of it with their own ``monkeypatch.setenv``.
    """
    monkeypatch.setitem(cast(dict[str, Any], Settings.model_config), "env_file", None)

    for variable in REGISTRY:
        monkeypatch.delenv(variable.name, raising=False)

    monkeypatch.setenv("APP_ENV", "development")

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def app() -> FastAPI:
    return create_app()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
