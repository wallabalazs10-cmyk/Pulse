"""Context budgeting.

A model has a finite context window, and context competes with the reply for
it. This module decides what fits and what is dropped.

**Truncation order is the whole design.** When the budget runs out, the layer
that gets cut is the least important one -- long-term memory before recent
history, recent history before the active conversation. The current exchange is
never truncated: dropping what the user just said to make room for something
Pulse recalled from six weeks ago would be exactly backwards.

Token counting is a **character heuristic**, not a tokenizer. Pulse would
otherwise need a provider-specific tokenizer in a provider-agnostic layer,
which is the coupling the Model Gateway exists to prevent. The heuristic is
deliberately pessimistic: over-estimating wastes a little window, while
under-estimating overflows it and the provider rejects the request.

Pure and synchronous, so the allocation policy can be measured directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from app.context.contracts import ContextItem, ContextLayer, layer_priority

#: Characters per token. English averages nearer 4; 3.2 is deliberately low so
#: the estimate errs high. Hungarian, Czech and Turkish tokenize worse than
#: English, and Pulse ships all three -- an estimate tuned to English would
#: under-count exactly the languages most at risk of overflow.
CHARS_PER_TOKEN: Final = 3.2

#: Default share of the model window given to context.
DEFAULT_BUDGET_TOKENS: Final = 2_000

#: Share of the budget each layer may claim. They sum to less than 1: the
#: remainder is slack, because the estimate is approximate and the cost of
#: being wrong is a rejected request.
LAYER_SHARE: Final[dict[ContextLayer, float]] = {
    ContextLayer.ACTIVE_CONVERSATION: 0.35,
    ContextLayer.RECENT_HISTORY: 0.30,
    ContextLayer.LONG_TERM_MEMORY: 0.25,
    ContextLayer.EXTERNAL: 0.05,
}


def estimate_tokens(text: str) -> int:
    """Approximate token count. Rounds up, never returns zero for real text."""
    if not text:
        return 0
    return max(1, int(len(text) / CHARS_PER_TOKEN) + 1)


def with_estimates(items: list[ContextItem]) -> list[ContextItem]:
    """Attach token estimates."""
    from dataclasses import replace

    return [
        replace(item, estimated_tokens=estimate_tokens(item.text)) for item in items
    ]


@dataclass(frozen=True, slots=True)
class Allocation:
    """The result of fitting items into a budget."""

    kept: tuple[ContextItem, ...]
    dropped: tuple[ContextItem, ...]
    total_tokens: int
    budget_tokens: int

    @property
    def truncated(self) -> bool:
        return bool(self.dropped)

    def dropped_in(self, layer: ContextLayer) -> int:
        return sum(1 for item in self.dropped if item.layer is layer)


def layer_budget(layer: ContextLayer, budget_tokens: int) -> int:
    """How many tokens a layer may claim before borrowing."""
    return int(budget_tokens * LAYER_SHARE.get(layer, 0.0))


def allocate(
    items: list[ContextItem],
    *,
    budget_tokens: int = DEFAULT_BUDGET_TOKENS,
    protect_active: bool = True,
) -> Allocation:
    """Fit items into ``budget_tokens``.

    Two passes, and the order matters:

    1. **Per-layer shares.** Each layer fills its own allowance, so a long
       conversation cannot starve memory and a flood of memories cannot starve
       the conversation.
    2. **Leftover redistribution.** Unclaimed budget is offered to the
       remaining items in priority order, so a short conversation lets memory
       use the slack rather than wasting it.

    Within a layer, items are taken in the order given -- callers pass them
    already ranked, and re-sorting here would silently override TASK 13's
    ranking with a rule that knows nothing about relevance.

    ``protect_active`` keeps the active conversation whole even if it exceeds
    its share. A request that cannot fit the current message is not a request
    worth trimming; it is one that should fail loudly upstream.
    """
    if budget_tokens <= 0:
        return Allocation(kept=(), dropped=tuple(items), total_tokens=0, budget_tokens=0)

    prepared = with_estimates(items)
    ordered = sorted(
        prepared,
        key=lambda item: (layer_priority(item.layer), prepared.index(item)),
    )

    kept: list[ContextItem] = []
    dropped: list[ContextItem] = []
    spent_per_layer: dict[ContextLayer, int] = {}
    total = 0

    # Pass 1: per-layer shares.
    deferred: list[ContextItem] = []
    for item in ordered:
        share = layer_budget(item.layer, budget_tokens)
        spent = spent_per_layer.get(item.layer, 0)
        protected = protect_active and item.layer is ContextLayer.ACTIVE_CONVERSATION

        if protected or (
            spent + item.estimated_tokens <= share
            and total + item.estimated_tokens <= budget_tokens
        ):
            kept.append(item)
            spent_per_layer[item.layer] = spent + item.estimated_tokens
            total += item.estimated_tokens
        else:
            deferred.append(item)

    # Pass 2: offer the slack, still in priority order.
    for item in deferred:
        if total + item.estimated_tokens <= budget_tokens:
            kept.append(item)
            total += item.estimated_tokens
        else:
            dropped.append(item)

    # Restore priority order for the caller.
    kept.sort(key=lambda item: (layer_priority(item.layer), ordered.index(item)))

    return Allocation(
        kept=tuple(kept),
        dropped=tuple(dropped),
        total_tokens=total,
        budget_tokens=budget_tokens,
    )


__all__ = [
    "CHARS_PER_TOKEN",
    "DEFAULT_BUDGET_TOKENS",
    "LAYER_SHARE",
    "Allocation",
    "allocate",
    "estimate_tokens",
    "layer_budget",
    "with_estimates",
]
