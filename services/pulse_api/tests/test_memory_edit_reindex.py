"""CML.1 -- the edit route clears a stale vector and re-indexes after the response.

Route-level, no database. What is proven here:

* a title or summary change makes the ``PATCH`` response report
  ``is_indexed: false`` and schedules exactly one re-indexing task, which runs
  after the response under the caller's own session and stores a new vector;
* edits to category, tags, importance or expiry schedule nothing;
* an identical title on an indexed memory schedules nothing; the same PATCH on
  a still-pending memory gets a catch-up attempt (the approved "G" condition);
* a refusal schedules nothing; an unusable gateway schedules but writes nothing.

The statement itself is verified against PostgreSQL in
``test_memory_edit_reindex_db.py``; the stand-in below only mirrors the one
fact the route reads back: whether the ``UPDATE`` cleared the embedding.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import httpx
import pytest
from app.api import dependencies
from app.embedding_gateway.gateway import EmbeddingGateway
from app.main import create_app
from fastapi.testclient import TestClient

from tests.test_memory_indexing import DIMS, FakeDatabase, gateway, stored_vector, unusable_gateway
from tests.test_memory_routes import MEMORY, USER, FakeSession, _row

#: Position of the ``text_changed`` flag among the UPDATE's positional
#: arguments (``$11`` -> index 10). The stand-in reads it to answer the way the
#: real ``returning (embedding is not null) as is_indexed`` would.
_TEXT_CHANGED_ARG = 10


class EditingSession(FakeSession):
    """A memory that may or may not have a vector before the edit."""

    def __init__(self, *, indexed: bool, permitted: bool = True) -> None:
        super().__init__(permitted=permitted)
        self.indexed = indexed
        self.update_args: list[tuple[Any, ...]] = []

    async def fetchrow(self, query: str, *args: Any) -> Any:
        if "update memories" in query:
            self.writes.append(query)
            self.update_args.append(args)
            cleared = bool(args[_TEXT_CHANGED_ARG])
            return {**_row(), "is_indexed": self.indexed and not cleared, "revision": 2}
        if "from memories" in query:
            return {**_row(), "is_indexed": self.indexed}
        return None


def patch(
    session: EditingSession,
    body: dict[str, Any],
    *,
    embeddings: EmbeddingGateway | None = None,
) -> tuple[httpx.Response, FakeDatabase]:
    app = create_app()
    database = FakeDatabase(row={"id": MEMORY, "title": "Prefers coffee", "summary": None})
    embeddings = embeddings or gateway()

    async def identity() -> UUID:
        return USER

    app.dependency_overrides[dependencies.get_current_user_id] = identity
    app.dependency_overrides[dependencies.get_authenticated_session] = lambda: session
    app.dependency_overrides[dependencies.get_database] = lambda: database
    app.dependency_overrides[dependencies.get_embedding_gateway] = lambda: embeddings
    try:
        with TestClient(app) as client:
            response = client.patch(f"/v1/memories/{MEMORY}", json=body)
    finally:
        app.dependency_overrides.clear()
    return response, database


@pytest.fixture
def indexed() -> Iterator[EditingSession]:
    yield EditingSession(indexed=True)


def test_a_title_change_clears_the_vector_and_reindexes_after_the_response(
    indexed: EditingSession,
) -> None:
    response, database = patch(indexed, {"title": "Prefers coffee"})

    assert response.status_code == 200
    assert response.json()["is_indexed"] is False  # cleared in the edit's own statement
    [args] = indexed.update_args
    assert args[_TEXT_CHANGED_ARG] is True
    index_session, catch_up = database.sessions  # the re-index, then the D6 catch-up (CML.2)
    assert index_session.user_id == USER  # ... opened as the caller, not a service role
    assert catch_up.user_id == USER and catch_up.writes == []  # nothing else was pending
    vector = stored_vector(index_session)
    assert vector is not None and len(vector) == DIMS
    assert database.open == 0


def test_a_summary_change_is_treated_the_same_way(indexed: EditingSession) -> None:
    response, database = patch(indexed, {"summary": "Black, no sugar."})

    assert response.status_code == 200
    assert response.json()["is_indexed"] is False
    assert len(database.sessions) == 2  # re-index + D6 catch-up


def test_an_importance_only_edit_keeps_the_vector_and_schedules_nothing(
    indexed: EditingSession,
) -> None:
    response, database = patch(indexed, {"importance": 90})

    assert response.status_code == 200
    assert response.json()["is_indexed"] is True
    [args] = indexed.update_args
    assert args[_TEXT_CHANGED_ARG] is False
    assert database.sessions == []


@pytest.mark.parametrize(
    "body",
    [{"category": "PERSONAL"}, {"tags": ["coffee"]}, {"expires_at": "2030-01-01T00:00:00Z"}],
)
def test_other_non_text_edits_schedule_nothing(
    indexed: EditingSession, body: dict[str, Any]
) -> None:
    response, database = patch(indexed, body)

    assert response.status_code == 200
    assert response.json()["is_indexed"] is True
    assert database.sessions == []


def test_an_identical_title_on_an_indexed_memory_schedules_nothing(
    indexed: EditingSession,
) -> None:
    response, database = patch(indexed, {"title": "Prefers tea"})  # what _row() already holds

    assert response.status_code == 200
    assert response.json()["is_indexed"] is True
    [args] = indexed.update_args
    assert args[_TEXT_CHANGED_ARG] is False
    assert database.sessions == []


def test_an_identical_title_on_a_pending_memory_gets_a_catch_up_attempt() -> None:
    pending = EditingSession(indexed=False)

    response, database = patch(pending, {"title": "Prefers tea"})

    assert response.status_code == 200
    assert response.json()["is_indexed"] is False
    assert len(database.sessions) == 2  # G: text supplied, no vector -> re-index + catch-up


def test_a_non_text_edit_on_a_pending_memory_schedules_nothing() -> None:
    pending = EditingSession(indexed=False)

    response, database = patch(pending, {"importance": 10})

    assert response.status_code == 200
    assert response.json()["is_indexed"] is False  # still pending, truthfully
    assert database.sessions == []


def test_a_refused_edit_schedules_nothing() -> None:
    refused = EditingSession(indexed=True, permitted=False)

    response, database = patch(refused, {"title": "Prefers coffee"})

    assert response.status_code == 403
    assert refused.update_args == []
    assert database.sessions == []


def test_an_unusable_gateway_leaves_the_memory_pending_without_opening_a_session(
    indexed: EditingSession,
) -> None:
    response, database = patch(indexed, {"title": "Prefers coffee"}, embeddings=unusable_gateway())

    assert response.status_code == 200
    assert response.json()["is_indexed"] is False
    assert database.sessions == []  # SKIPPED before any session: the drain owns it now
