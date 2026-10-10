"""Retrieval filters (M14.1a): imported memories are opt-in.

The SQL itself is exercised against a real database elsewhere; this pins the
decision, which needs no database: what the default filter says, and when it
steps aside.
"""

from __future__ import annotations

from typing import Any, cast

from app.memory.repository import MemoryCategory, MemorySource
from app.memory.retrieval import MemoryFilters, MemoryRetrieval


def build(filters: MemoryFilters) -> tuple[str, list[Any]]:
    # `_build_filters` reads nothing from the instance, so no session is needed.
    return MemoryRetrieval._build_filters(cast(Any, None), filters)


def test_imported_memories_are_left_out_by_default() -> None:
    where, params = build(MemoryFilters())

    assert "source_type <>" in where
    assert params == [MemorySource.IMPORTED.value]


def test_asking_for_imported_includes_them() -> None:
    where, params = build(MemoryFilters(include_imported=True))

    assert where == ""
    assert params == []


def test_naming_a_source_is_a_deliberate_choice_and_wins() -> None:
    where, params = build(MemoryFilters(source_type=MemorySource.IMPORTED))

    assert "source_type =" in where
    assert "source_type <>" not in where
    assert params == [MemorySource.IMPORTED.value]


def test_naming_another_source_does_not_also_exclude() -> None:
    where, params = build(MemoryFilters(source_type=MemorySource.EXPLICIT))

    assert where.count("source_type") == 1
    assert params == [MemorySource.EXPLICIT.value]


def test_other_filters_still_apply_alongside() -> None:
    where, params = build(MemoryFilters(category=MemoryCategory.WORK, tags=("doc:abc",)))

    assert "category =" in where
    assert "tags &&" in where
    assert "source_type <>" in where
    assert MemoryCategory.WORK.value in params
    assert ["doc:abc"] in params
