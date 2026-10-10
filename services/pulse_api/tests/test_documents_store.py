"""Remembering a document as pieces (M14.1b): the parts that need no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from app.documents.errors import DocumentError, DocumentErrorReason
from app.documents.store import (
    MAX_CHUNKS,
    chunk_title,
    clean_title,
    document_id_from_tags,
    document_tag,
    plan_chunks,
    summarise,
)
from app.memory.repository import MAX_SUMMARY_LENGTH, MAX_TAGS, MAX_TITLE_LENGTH

NOW = datetime(2026, 10, 10, tzinfo=UTC)


def long_text(paragraphs: int = 40) -> str:
    return "\n\n".join(f"Paragraph {n}. " + "lorem ipsum dolor " * 60 for n in range(paragraphs))


def refused(reason: DocumentErrorReason, call: Any) -> None:
    try:
        call()
    except DocumentError as error:
        assert error.reason is reason, f"expected {reason}, got {error.reason}"
        return
    raise AssertionError(f"expected {reason}, but nothing was refused")


# ---------------------------------------------------------------------------
# Titles and tags
# ---------------------------------------------------------------------------
def test_a_file_name_becomes_a_one_line_title_without_its_path() -> None:
    assert clean_title("C:\\Users\\me\\Desktop\\Contract.pdf") == "Contract.pdf"
    assert clean_title("/home/me/notes.docx") == "notes.docx"
    assert clean_title("a\n\tb\x00c") == "a b c"


def test_an_empty_or_missing_name_gets_a_default() -> None:
    assert clean_title(None) == "Document"
    assert clean_title("   ") == "Document"
    assert clean_title("/") == "Document"


def test_a_long_name_is_cut() -> None:
    assert len(clean_title("x" * 500)) == 120


def test_a_piece_title_never_exceeds_the_memory_title_limit() -> None:
    assert len(chunk_title("x" * 500, 12, 340)) <= MAX_TITLE_LENGTH
    assert chunk_title("Contract", 3, 12) == "Contract (3/12)"


def test_the_document_tag_round_trips() -> None:
    document_id = uuid4()

    assert document_id_from_tags((document_tag(document_id),)) == document_id
    assert document_id_from_tags(("work", document_tag(document_id))) == document_id
    assert document_id_from_tags(("work",)) is None
    assert document_id_from_tags(("doc:not-a-uuid",)) is None


def test_the_document_tag_fits_the_tag_limits() -> None:
    assert len(document_tag(uuid4())) <= 64
    assert MAX_TAGS >= 1


# ---------------------------------------------------------------------------
# Cutting a document into records
# ---------------------------------------------------------------------------
def test_every_piece_is_a_valid_memory_record() -> None:
    document_id = uuid4()

    records = plan_chunks(document_id, "Contract.pdf", long_text())

    assert len(records) > 1
    for record in records:
        assert 0 < len(record.summary) <= MAX_SUMMARY_LENGTH
        assert 0 < len(record.title) <= MAX_TITLE_LENGTH
        assert record.tags == (document_tag(document_id),)


def test_pieces_are_numbered_in_order() -> None:
    records = plan_chunks(uuid4(), "Contract.pdf", long_text())

    total = len(records)
    assert [r.title for r in records] == [
        f"Contract.pdf ({n}/{total})" for n in range(1, total + 1)
    ]


def test_no_text_is_lost_in_the_pieces() -> None:
    text = long_text()

    records = plan_chunks(uuid4(), "x", text)

    assert " ".join(r.summary for r in records).split() == text.split()


def test_a_document_with_no_text_is_refused() -> None:
    refused(DocumentErrorReason.EMPTY, lambda: plan_chunks(uuid4(), "x", "  \n\n "))


def test_a_document_that_would_be_too_many_pieces_is_refused_not_cut() -> None:
    refused(
        DocumentErrorReason.TEXT_TOO_LONG,
        lambda: plan_chunks(uuid4(), "x", long_text(), max_chunks=3),
    )
    assert MAX_CHUNKS >= 100


# ---------------------------------------------------------------------------
# Grouping stored pieces into documents
# ---------------------------------------------------------------------------
def piece(
    document_id: UUID, name: str, part: int, total: int, *, indexed: bool, age_days: int = 0
) -> dict[str, Any]:
    return {
        "title": f"{name} ({part}/{total})",
        "tags": [document_tag(document_id)],
        "created_at": NOW - timedelta(days=age_days),
        "indexed": indexed,
    }


def test_pieces_are_grouped_into_documents_newest_first() -> None:
    old, new = uuid4(), uuid4()
    rows = [
        piece(old, "Old.pdf", 2, 2, indexed=True, age_days=5),
        piece(new, "New.docx", 1, 1, indexed=True, age_days=1),
        piece(old, "Old.pdf", 1, 2, indexed=True, age_days=5),
    ]

    summaries = summarise(rows)

    assert [s.document_id for s in summaries] == [new, old]
    assert [(s.title, s.chunks) for s in summaries] == [("New.docx", 1), ("Old.pdf", 2)]


def test_the_name_comes_from_the_first_piece_even_if_it_is_listed_last() -> None:
    document_id = uuid4()
    rows = [piece(document_id, "Real name", 2, 2, indexed=True)]
    rows.append({**piece(document_id, "Real name", 1, 2, indexed=True)})

    assert summarise(rows)[0].title == "Real name"


def test_a_document_is_searchable_only_when_every_piece_has_a_vector() -> None:
    document_id = uuid4()
    rows = [
        piece(document_id, "A", 1, 2, indexed=True),
        piece(document_id, "A", 2, 2, indexed=False),
    ]

    summary = summarise(rows)[0]

    assert (summary.chunks, summary.indexed_chunks) == (2, 1)
    assert summary.searchable is False
    rows[1]["indexed"] = True
    assert summarise(rows)[0].searchable is True


def test_pieces_without_a_document_tag_are_not_documents() -> None:
    rows = [{"title": "Loose", "tags": ["work"], "created_at": NOW, "indexed": True}]

    assert summarise(rows) == []
