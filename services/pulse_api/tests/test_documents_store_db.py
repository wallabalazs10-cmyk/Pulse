"""Remembering documents against a real database (M14.1b).

Proves what only a database can: the pieces really are ordinary memories under
the person's own row level security, a remembered document stays out of ordinary
recall and the memory list, forgetting it destroys the content, and switching
long-term memory off closes it all.

Requires ``TEST_DATABASE_URL``; skips entirely without it.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from app.auth.devices import ProfileRegistry
from app.common.config import Settings
from app.common.database import Database
from app.documents.answer import EXCERPT_LIMIT
from app.documents.store import WHOLE_DOCUMENT_PIECES, DocumentService, document_tag
from app.memory.errors import MemoryNotFoundError, MemoryPermissionError
from app.memory.repository import MemoryCategory, MemorySource
from app.memory.retrieval import MemoryFilters, MemoryRetrieval
from app.memory.service import MemoryService
from app.permissions.capabilities import Capability, PermissionState
from app.permissions.service import PermissionCenter
from pydantic import SecretStr

from tests.test_memory_retrieval_db import _seed, gateway, unit_vector
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed document tests skipped",
)

TEXT = "\n\n".join(f"Paragraph {n}. " + "lorem ipsum dolor " * 60 for n in range(12))


@pytest.fixture(scope="module", autouse=True)
def migrated_schema() -> Iterator[None]:
    asyncio.run(_apply_migrations())
    yield


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    db = Database(Settings(_env_file=None, database_url=SecretStr(TEST_DSN)))
    await db.connect(min_size=1, max_size=5)
    try:
        yield db
    finally:
        await db.disconnect()


async def _user(database: Database, *, memory: bool = True) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
        if memory:
            await PermissionCenter(session).set_state(
                Capability.LONG_TERM_MEMORY, PermissionState.ALWAYS
            )
    return user_id


async def test_a_remembered_document_is_stored_as_imported_pieces(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        remembered = await DocumentService(session).remember(title="C:\\x\\Contract.pdf", text=TEXT)
        rows = await session.fetch(
            "select source_type, tags, importance, category, embedding is not null as indexed "
            "from memories where deleted_at is null"
        )

    assert remembered.title == "Contract.pdf"
    assert remembered.chunks == len(rows) > 1
    for row in rows:
        values = dict(row)
        assert values["source_type"] == MemorySource.IMPORTED.value
        assert values["tags"] == [document_tag(remembered.document_id)]
        assert values["indexed"] is False
        assert values["category"] == MemoryCategory.OTHER.value


async def test_listing_shows_one_entry_per_document(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = DocumentService(session)
        first = await service.remember(title="First.pdf", text=TEXT)
        second = await service.remember(title="Second.docx", text="Short text.")
        listed = await service.list_documents()

    by_id = {entry.document_id: entry for entry in listed}
    assert set(by_id) == {first.document_id, second.document_id}
    assert by_id[first.document_id].title == "First.pdf"
    assert by_id[first.document_id].chunks == first.chunks
    assert by_id[second.document_id].chunks == 1
    assert by_id[first.document_id].searchable is False


async def test_a_document_stays_out_of_the_memory_list(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        await DocumentService(session).remember(title="Doc.pdf", text=TEXT)
        await MemoryService(session).save(category=MemoryCategory.OTHER, title="Mine")

        titles = [memory.title for memory in await MemoryService(session).list_memories()]

    assert titles == ["Mine"]


async def test_a_document_is_found_by_its_own_tag_and_nothing_else(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = DocumentService(session)
        mine = await service.remember(title="Mine.pdf", text="alpha " * 50)
        other = await service.remember(title="Other.pdf", text="beta " * 50)
        # Give every piece a vector so semantic search can see it.
        for row in await session.fetch("select id, summary from memories"):
            values = dict(row)
            literal = (
                "[" + ",".join(f"{v:.7g}" for v in unit_vector(_seed(values["summary"]))) + "]"
            )
            await session.execute(
                "update memories set embedding = $1::vector where id = $2", literal, values["id"]
            )

        result = await MemoryRetrieval(session, gateway()).search(
            "alpha",
            filters=MemoryFilters(
                source_type=MemorySource.IMPORTED, tags=(document_tag(mine.document_id),)
            ),
        )
        ordinary = await MemoryRetrieval(session, gateway()).search("alpha")

    assert len(result) == mine.chunks
    assert all(document_tag(mine.document_id) in memory.tags for memory in result.memories)
    assert all(document_tag(other.document_id) not in memory.tags for memory in result.memories)
    assert len(ordinary) == 0


async def test_forgetting_a_document_destroys_its_content(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = DocumentService(session)
        keep = await service.remember(title="Keep.pdf", text="keep " * 50)
        gone = await service.remember(title="Gone.pdf", text=TEXT)

        removed = await service.delete_document(gone.document_id)
        listed = await service.list_documents()
        left = await session.fetch(
            "select title, summary, tags from memories where deleted_at is not null"
        )

    assert removed == gone.chunks
    assert [entry.document_id for entry in listed] == [keep.document_id]
    assert len(left) == gone.chunks
    assert all(dict(row)["title"] is None and dict(row)["summary"] is None for row in left)


async def test_forgetting_an_unknown_document_is_not_found(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(MemoryNotFoundError):
            await DocumentService(session).delete_document(uuid4())


async def test_nobody_can_see_or_forget_another_persons_document(database: Database) -> None:
    owner = await _user(database)
    other = await _user(database)
    async with database.authenticated_session(owner) as session:
        remembered = await DocumentService(session).remember(title="Private.pdf", text=TEXT)

    async with database.authenticated_session(other) as session:
        service = DocumentService(session)
        assert await service.list_documents() == []
        with pytest.raises(MemoryNotFoundError):
            await service.delete_document(remembered.document_id)

    async with database.authenticated_session(owner) as session:
        assert len(await DocumentService(session).list_documents()) == 1


async def test_everything_needs_long_term_memory_to_be_on(database: Database) -> None:
    user_id = await _user(database, memory=False)
    async with database.authenticated_session(user_id) as session:
        service = DocumentService(session)
        with pytest.raises(MemoryPermissionError):
            await service.remember(title="x.pdf", text=TEXT)
        with pytest.raises(MemoryPermissionError):
            await service.list_documents()
        with pytest.raises(MemoryPermissionError):
            await service.delete_document(uuid4())


async def test_delete_all_memories_takes_documents_too(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        remembered = await DocumentService(session).remember(title="Doc.pdf", text=TEXT)

        summary = await MemoryService(session).delete_all()
        listed = await DocumentService(session).list_documents()

    assert summary.deleted == remembered.chunks
    assert listed == []


async def test_a_short_document_is_read_whole_and_in_order(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = DocumentService(session)
        remembered = await service.remember(title="Short.pdf", text=TEXT)
        await service.remember(title="Other.pdf", text="unrelated " * 40)

        excerpts = await service.excerpts_for(remembered.document_id, "anything", gateway())

    assert remembered.chunks <= WHOLE_DOCUMENT_PIECES
    assert " ".join(excerpts).split() == TEXT.split()


async def test_a_long_document_is_searched_within_itself_only(database: Database) -> None:
    long_text = "\n\n".join(f"Section {n}. " + "lorem ipsum dolor " * 60 for n in range(80))
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = DocumentService(session)
        mine = await service.remember(title="Long.pdf", text=long_text)
        await service.remember(title="Other.pdf", text="unrelated " * 400)
        for row in await session.fetch("select id, summary from memories"):
            values = dict(row)
            literal = (
                "[" + ",".join(f"{v:.7g}" for v in unit_vector(_seed(values["summary"]))) + "]"
            )
            await session.execute(
                "update memories set embedding = $1::vector where id = $2", literal, values["id"]
            )

        excerpts = await service.excerpts_for(mine.document_id, "Section 7", gateway())

    assert mine.chunks > WHOLE_DOCUMENT_PIECES
    assert 0 < len(excerpts) <= EXCERPT_LIMIT
    assert all("lorem ipsum" in piece for piece in excerpts)
    assert all("unrelated" not in piece for piece in excerpts)


async def test_a_long_document_with_no_vectors_yet_returns_nothing_not_everything(
    database: Database,
) -> None:
    long_text = "\n\n".join(f"Section {n}. " + "lorem ipsum dolor " * 60 for n in range(80))
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        service = DocumentService(session)
        mine = await service.remember(title="Long.pdf", text=long_text)

        assert await service.excerpts_for(mine.document_id, "Section 7", gateway()) == []


async def test_asking_about_an_unknown_document_is_not_found(database: Database) -> None:
    user_id = await _user(database)
    async with database.authenticated_session(user_id) as session:
        with pytest.raises(MemoryNotFoundError):
            await DocumentService(session).excerpts_for(uuid4(), "q", gateway())
