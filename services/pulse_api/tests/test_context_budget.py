"""Context budgeting tests (TASK 15).

Pure: no database, no embeddings, no event loop. The allocation policy *is* the
truncation behaviour, so it is measured directly.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from app.context.budget import (
    CHARS_PER_TOKEN,
    LAYER_SHARE,
    allocate,
    estimate_tokens,
    layer_budget,
)
from app.context.contracts import (
    ContextAuthority,
    ContextItem,
    ContextLayer,
    layer_priority,
)


def item(layer: ContextLayer, text: str, n: int = 0) -> ContextItem:
    return ContextItem(layer=layer, text=text, source_id=UUID(int=n))


# ---------------------------------------------------------------------------
# Layer ordering and authority
# ---------------------------------------------------------------------------
def test_priority_follows_the_specified_order() -> None:
    """Context v0.2 §7."""
    order = [
        ContextLayer.ACTIVE_CONVERSATION,
        ContextLayer.RECENT_HISTORY,
        ContextLayer.LONG_TERM_MEMORY,
        ContextLayer.EXTERNAL,
    ]

    assert [layer_priority(layer) for layer in order] == [0, 1, 2, 3]


@pytest.mark.parametrize(
    ("layer", "expected"),
    [
        (ContextLayer.ACTIVE_CONVERSATION, ContextAuthority.AUTHORITATIVE),
        (ContextLayer.RECENT_HISTORY, ContextAuthority.AUTHORITATIVE),
        (ContextLayer.LONG_TERM_MEMORY, ContextAuthority.RECALLED),
        (ContextLayer.EXTERNAL, ContextAuthority.RECALLED),
    ],
)
def test_authority_is_derived_from_the_layer(
    layer: ContextLayer, expected: ContextAuthority
) -> None:
    """Never assigned. Otherwise a retrieval eventually gets presented as fact."""
    assert item(layer, "x").authority is expected


def test_authority_cannot_be_set_by_a_caller() -> None:
    assert "authority" not in ContextItem.__dataclass_fields__


def test_retrieved_memory_is_never_authoritative() -> None:
    """However high it ranked. A confident retrieval is still a retrieval."""
    strong = ContextItem(
        layer=ContextLayer.LONG_TERM_MEMORY, text="x", relevance=0.99
    )

    assert strong.authority is ContextAuthority.RECALLED


# ---------------------------------------------------------------------------
# Token estimation
# ---------------------------------------------------------------------------
def test_empty_text_costs_nothing() -> None:
    assert estimate_tokens("") == 0


def test_any_real_text_costs_at_least_one_token() -> None:
    assert estimate_tokens("a") >= 1


def test_the_estimate_errs_high() -> None:
    """Under-counting overflows the window; over-counting wastes a little of it."""
    text = "a" * 400
    naive_english = len(text) / 4

    assert estimate_tokens(text) > naive_english
    assert CHARS_PER_TOKEN < 4.0


def test_shares_leave_slack() -> None:
    """The estimate is approximate, so the budget is not fully committed."""
    assert sum(LAYER_SHARE.values()) < 1.0


def test_each_layer_gets_a_share() -> None:
    for layer in ContextLayer:
        assert layer_budget(layer, 1000) > 0


# ---------------------------------------------------------------------------
# Truncation order
# ---------------------------------------------------------------------------
def test_memory_is_dropped_before_history() -> None:
    items = (
        [item(ContextLayer.RECENT_HISTORY, "H" * 200, i) for i in range(5)]
        + [item(ContextLayer.LONG_TERM_MEMORY, "M" * 200, 20 + i) for i in range(5)]
    )

    allocation = allocate(items, budget_tokens=600)

    assert allocation.dropped_in(ContextLayer.LONG_TERM_MEMORY) > 0
    assert allocation.dropped_in(ContextLayer.RECENT_HISTORY) == 0


def test_the_active_conversation_is_never_truncated() -> None:
    """Dropping what the user just said to fit a six-week-old memory is backwards."""
    items = [
        item(ContextLayer.ACTIVE_CONVERSATION, "A" * 5000, 1),
        item(ContextLayer.LONG_TERM_MEMORY, "M" * 5000, 2),
    ]

    allocation = allocate(items, budget_tokens=100)

    kept_layers = {kept.layer for kept in allocation.kept}
    assert ContextLayer.ACTIVE_CONVERSATION in kept_layers
    assert ContextLayer.LONG_TERM_MEMORY not in kept_layers


def test_everything_fits_when_the_budget_is_ample() -> None:
    items = [item(ContextLayer.RECENT_HISTORY, "short", i) for i in range(5)]

    allocation = allocate(items, budget_tokens=10_000)

    assert allocation.truncated is False
    assert len(allocation.kept) == 5


def test_a_zero_budget_keeps_nothing() -> None:
    items = [item(ContextLayer.RECENT_HISTORY, "x", 1)]

    allocation = allocate(items, budget_tokens=0)

    assert allocation.kept == ()
    assert len(allocation.dropped) == 1


def test_the_total_never_exceeds_the_budget() -> None:
    """Except for the protected active conversation, which is deliberate."""
    items = [item(ContextLayer.RECENT_HISTORY, "H" * 300, i) for i in range(20)]

    allocation = allocate(items, budget_tokens=500)

    assert allocation.total_tokens <= 500


def test_dropped_items_are_counted_not_discarded_silently() -> None:
    items = [item(ContextLayer.LONG_TERM_MEMORY, "M" * 400, i) for i in range(10)]

    allocation = allocate(items, budget_tokens=200)

    assert allocation.truncated is True
    assert len(allocation.kept) + len(allocation.dropped) == 10


# ---------------------------------------------------------------------------
# Ranking is not overridden
# ---------------------------------------------------------------------------
def test_order_within_a_layer_is_preserved() -> None:
    """Re-sorting here would silently override TASK 13's relevance ranking."""
    ranked = [item(ContextLayer.LONG_TERM_MEMORY, f"memory {i}", i) for i in range(5)]

    allocation = allocate(list(ranked), budget_tokens=10_000)

    assert [kept.text for kept in allocation.kept] == [r.text for r in ranked]


def test_the_kept_set_is_returned_in_priority_order() -> None:
    items = [
        item(ContextLayer.LONG_TERM_MEMORY, "memory", 1),
        item(ContextLayer.ACTIVE_CONVERSATION, "now", 2),
        item(ContextLayer.RECENT_HISTORY, "earlier", 3),
    ]

    allocation = allocate(items, budget_tokens=10_000)

    assert [kept.layer for kept in allocation.kept] == [
        ContextLayer.ACTIVE_CONVERSATION,
        ContextLayer.RECENT_HISTORY,
        ContextLayer.LONG_TERM_MEMORY,
    ]


def test_allocation_is_deterministic() -> None:
    items = (
        [item(ContextLayer.RECENT_HISTORY, "H" * 200, i) for i in range(5)]
        + [item(ContextLayer.LONG_TERM_MEMORY, "M" * 200, 20 + i) for i in range(5)]
    )

    first = allocate(list(items), budget_tokens=400)
    second = allocate(list(items), budget_tokens=400)

    assert [k.source_id for k in first.kept] == [k.source_id for k in second.kept]


def test_the_current_turn_survives_any_budget() -> None:
    """Requirement 10, at the allocator level.

    Down to a one-token budget. A request that cannot fit the current message
    is not one worth trimming -- it should fail loudly upstream rather than
    quietly answer without knowing what was asked.
    """
    items = [
        item(ContextLayer.ACTIVE_CONVERSATION, "What did I want to buy?", 1),
        *[item(ContextLayer.RECENT_HISTORY, "H" * 500, 10 + i) for i in range(10)],
        *[item(ContextLayer.LONG_TERM_MEMORY, "M" * 500, 50 + i) for i in range(10)],
    ]

    for budget in (5000, 500, 100, 10, 1):
        allocation = allocate(list(items), budget_tokens=budget)
        kept_layers = [kept.layer for kept in allocation.kept]

        assert ContextLayer.ACTIVE_CONVERSATION in kept_layers, f"dropped at {budget}"


def test_an_impossible_budget_keeps_only_the_current_turn() -> None:
    items = [
        item(ContextLayer.ACTIVE_CONVERSATION, "now", 1),
        item(ContextLayer.RECENT_HISTORY, "H" * 500, 2),
        item(ContextLayer.LONG_TERM_MEMORY, "M" * 500, 3),
    ]

    allocation = allocate(items, budget_tokens=5)

    assert [kept.layer for kept in allocation.kept] == [
        ContextLayer.ACTIVE_CONVERSATION
    ]
    assert len(allocation.dropped) == 2
