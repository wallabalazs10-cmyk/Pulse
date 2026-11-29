"""Exporting and deleting a person's own data.

The service is tested against a recording fake of the authenticated session, so
what is asserted is what it asks the database and what it does with the answer.
Ownership itself is the database's row level security, covered by the RLS
matrix; here the point is that the service never goes around it.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.api import dependencies
from app.main import create_app
from app.privacy import service as privacy
from app.privacy.service import PrivacyService
from fastapi import FastAPI
from fastapi.testclient import TestClient

USER = UUID("11111111-1111-4111-8111-111111111111")
CONVERSATION = UUID("22222222-2222-4222-8222-222222222222")
EMPTY_CONVERSATION = UUID("33333333-3333-4333-8333-333333333333")
NOW = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


class FakeSession:
    """Answers each query by what it selects from, and records everything."""

    def __init__(self, *, turn_rows: int = 2, deleted: int = 3) -> None:
        self.user_id = USER
        self.queries: list[str] = []
        self.arguments: list[tuple[Any, ...]] = []
        self._turn_rows = turn_rows
        self._deleted = deleted

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        self.queries.append(query)
        self.arguments.append(args)
        if "from conversation_turns" in query:
            limit = args[0]
            count = min(self._turn_rows, limit)
            return [
                {
                    "id": uuid4(),
                    "conversation_id": CONVERSATION,
                    "role": "user" if n % 2 == 0 else "assistant",
                    "content": f"turn {n}",
                    "language": "hu",
                    "created_at": NOW,
                }
                for n in range(count)
            ]
        if "from conversations" in query:
            return [
                {"id": CONVERSATION, "title": "Első", "started_at": NOW, "last_activity_at": NOW},
                {
                    "id": EMPTY_CONVERSATION,
                    "title": None,
                    "started_at": NOW,
                    "last_activity_at": NOW,
                },
            ]
        if "from memories" in query:
            return [{"id": uuid4(), "category": "PREFERENCE", "title": "Szereti a teát"}]
        if "from permissions" in query:
            return [{"capability": "LONG_TERM_MEMORY", "scope": "GLOBAL", "state": "ALWAYS"}]
        raise AssertionError(f"unexpected query: {query}")

    async def execute(self, query: str, *args: Any) -> str:
        self.queries.append(query)
        self.arguments.append(args)
        return f"DELETE {self._deleted}"


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
async def test_the_export_nests_turns_under_their_conversation() -> None:
    data = await PrivacyService(FakeSession()).export()  # type: ignore[arg-type]

    first, empty = data["conversations"]
    assert [t["content"] for t in first["turns"]] == ["turn 0", "turn 1"]
    assert "conversation_id" not in first["turns"][0]
    assert empty["turns"] == []
    assert data["export_version"] == privacy.EXPORT_VERSION
    assert data["turns_truncated"] is False


async def test_the_export_carries_memories_and_permissions() -> None:
    data = await PrivacyService(FakeSession()).export()  # type: ignore[arg-type]

    assert data["memories"][0]["title"] == "Szereti a teát"
    assert data["permissions"][0]["capability"] == "LONG_TERM_MEMORY"


async def test_the_export_leaves_out_deleted_memories_and_vectors() -> None:
    session = FakeSession()

    await PrivacyService(session).export()  # type: ignore[arg-type]

    memory_query = next(q for q in session.queries if "from memories" in q)
    assert "deleted_at is null" in memory_query
    assert "embedding" not in memory_query


async def test_the_export_reads_only_through_the_callers_session() -> None:
    """No query names a user: the session's row level security is the filter."""
    session = FakeSession()

    await PrivacyService(session).export()  # type: ignore[arg-type]

    assert all("user_id" not in q for q in session.queries)
    assert all(q.lstrip().lower().startswith("select") for q in session.queries)


async def test_an_export_that_hits_the_bound_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(privacy, "MAX_EXPORT_TURNS", 3)
    session = FakeSession(turn_rows=10)

    data = await PrivacyService(session).export()  # type: ignore[arg-type]

    assert data["turns_truncated"] is True
    assert len(data["conversations"][0]["turns"]) == 3


async def test_exactly_the_bound_is_not_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(privacy, "MAX_EXPORT_TURNS", 3)
    session = FakeSession(turn_rows=3)

    data = await PrivacyService(session).export()  # type: ignore[arg-type]

    assert data["turns_truncated"] is False
    assert len(data["conversations"][0]["turns"]) == 3


# ---------------------------------------------------------------------------
# Deletion
# ---------------------------------------------------------------------------
async def test_deleting_conversations_reports_how_many() -> None:
    session = FakeSession(deleted=7)

    assert await PrivacyService(session).delete_conversations() == 7  # type: ignore[arg-type]
    assert session.queries == ["delete from conversations"]


def test_an_unreadable_command_tag_counts_as_zero() -> None:
    assert privacy._affected("DELETE 12") == 12
    assert privacy._affected("DELETE 0") == 0
    assert privacy._affected("") == 0
    assert privacy._affected("garbage") == 0


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@pytest.fixture
def client() -> Iterator[TestClient]:
    app: FastAPI = create_app()
    app.dependency_overrides[dependencies.get_authenticated_session] = lambda: FakeSession()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_the_export_route_returns_a_downloadable_file(client: TestClient) -> None:
    response = client.get("/v1/privacy/export")

    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["conversations"][0]["title"] == "Első"


def test_the_delete_route_reports_the_count(client: TestClient) -> None:
    response = client.delete("/v1/privacy/conversations")

    assert response.status_code == 200
    assert response.json() == {"deleted": 3}


def test_the_privacy_routes_refuse_a_caller_with_no_token() -> None:
    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/v1/privacy/export").status_code in (401, 403)
        assert anonymous.delete("/v1/privacy/conversations").status_code in (401, 403)
        assert anonymous.delete("/v1/privacy/account").status_code in (401, 403)


# ---------------------------------------------------------------------------
# Account deletion
# ---------------------------------------------------------------------------
async def test_deleting_the_account_calls_only_the_own_account_function() -> None:
    session = FakeSession()

    await PrivacyService(session).delete_account()  # type: ignore[arg-type]

    # One statement, no id: the database deletes whoever the session is.
    assert session.queries == ["select pulse_auth.delete_own_account()"]
    assert session.arguments == [()]


def test_the_account_route_answers_with_no_content(client: TestClient) -> None:
    response = client.delete("/v1/privacy/account")

    assert response.status_code == 204
    assert response.content == b""
