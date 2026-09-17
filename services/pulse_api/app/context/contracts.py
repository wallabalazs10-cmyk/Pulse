"""Context contracts.

Context Specification v0.1 §2 separates context into layers, and says they
**must never be mixed without clear rules**. This module is those rules made
into types.

The distinction that matters most, and the one the type system enforces:

**Conversation history is authoritative. Retrieved memory is not.**

What the user actually said in this conversation is a fact. What Pulse recalled
from six weeks ago is a *retrieval result* — ranked, approximate, and possibly
about something else entirely. Collapsing the two into one undifferentiated
blob of "context" is how an assistant ends up asserting a half-remembered thing
with the same confidence as something said thirty seconds ago.

So every :class:`ContextItem` carries its layer, and :attr:`ContextItem.authority`
derives from it rather than being set by whoever assembled the item.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Final
from uuid import UUID


class ContextLayer(StrEnum):
    """The layers from Context v0.1 §2, in the priority order of v0.2 §7.

    Declaration order *is* the priority order, and :func:`layer_priority` reads
    it. Two lists that must agree is one list too many.
    """

    ACTIVE_CONVERSATION = "ACTIVE_CONVERSATION"
    """The current exchange. Authoritative."""

    RECENT_HISTORY = "RECENT_HISTORY"
    """Earlier turns in the same conversation. Authoritative."""

    LONG_TERM_MEMORY = "LONG_TERM_MEMORY"
    """Retrieved, ranked, and possibly wrong. Requires permission."""

    EXTERNAL = "EXTERNAL"
    """Approved services. No source exists in the MVP."""


_PRIORITY: Final[dict[ContextLayer, int]] = {
    layer: index for index, layer in enumerate(ContextLayer)
}


def layer_priority(layer: ContextLayer) -> int:
    """Lower is more important. Derived from declaration order."""
    return _PRIORITY[layer]


#: Every layer, and the default selection for :class:`ContextRequest`.
#:
#: The default is "all" so that adding selection changed nothing: a caller that
#: does not care which layers run behaves exactly as it did before selection
#: existed. Callers that *do* care -- because another part of the system is
#: already the authority for a layer -- name the subset they want.
ALL_LAYERS: Final[frozenset[ContextLayer]] = frozenset(ContextLayer)


class ContextAuthority(StrEnum):
    """How much weight a piece of context carries."""

    AUTHORITATIVE = "AUTHORITATIVE"
    """Said in this conversation. Not a guess."""

    RECALLED = "RECALLED"
    """Retrieved from memory. Ranked, approximate, may be about something else."""


#: Which layers are authoritative. Memory never is, however high it ranked --
#: a confident retrieval is still a retrieval.
_AUTHORITATIVE_LAYERS: Final[frozenset[ContextLayer]] = frozenset(
    {ContextLayer.ACTIVE_CONVERSATION, ContextLayer.RECENT_HISTORY}
)


class ContextUnavailableReason(StrEnum):
    """Why a layer contributed nothing.

    Reported rather than silently omitted. "You have no memories about that"
    and "memory was switched off" produce the same empty list, and a response
    built on the first when the second is true misleads the user about their
    own data.
    """

    PERMISSION_DENIED = "PERMISSION_DENIED"
    RETRIEVAL_UNAVAILABLE = "RETRIEVAL_UNAVAILABLE"
    """The embedding provider or database could not be reached."""

    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    """No source exists for this layer yet."""

    NOT_REQUESTED = "NOT_REQUESTED"
    """The resolver decided this layer was not needed (v0.2 §10)."""

    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"


@dataclass(frozen=True, slots=True)
class ContextItem:
    """One piece of context, with its provenance attached.

    ``source_id`` is what makes v0.1 §4 and v0.2 §11 answerable: when the user
    asks *"why did you answer that?"*, the answer points at specific rows
    rather than at a layer name.
    """

    layer: ContextLayer
    text: str
    source_id: UUID | None = None
    occurred_at: datetime | None = None
    relevance: float | None = None
    """Only meaningful for retrieved layers. ``None`` for conversation."""

    estimated_tokens: int = 0

    @property
    def authority(self) -> ContextAuthority:
        """Derived from the layer, never assigned.

        If this were a constructor argument, some future caller would set it,
        and a retrieved memory would eventually be presented as fact.
        """
        return (
            ContextAuthority.AUTHORITATIVE
            if self.layer in _AUTHORITATIVE_LAYERS
            else ContextAuthority.RECALLED
        )


@dataclass(frozen=True, slots=True)
class LayerResult:
    """What one layer contributed, and what it could not."""

    layer: ContextLayer
    items: tuple[ContextItem, ...] = ()
    unavailable: ContextUnavailableReason | None = None
    truncated: int = 0
    """Items dropped for budget. Counted, not silently discarded."""

    @property
    def contributed(self) -> bool:
        return bool(self.items)


@dataclass(frozen=True, slots=True)
class ContextBundle:
    """Everything the Brain gets, with provenance intact.

    Deliberately not a flat string. A string cannot say which parts are
    authoritative, which layer each came from, or what was left out -- and all
    three are needed to answer "why did you say that?".
    """

    items: tuple[ContextItem, ...] = ()
    layers: tuple[LayerResult, ...] = ()
    total_tokens: int = 0
    budget_tokens: int = 0
    degraded: bool = False
    """A layer that should have contributed could not."""

    def __len__(self) -> int:
        return len(self.items)

    def by_layer(self, layer: ContextLayer) -> tuple[ContextItem, ...]:
        return tuple(item for item in self.items if item.layer is layer)

    @property
    def authoritative(self) -> tuple[ContextItem, ...]:
        return tuple(
            item
            for item in self.items
            if item.authority is ContextAuthority.AUTHORITATIVE
        )

    @property
    def recalled(self) -> tuple[ContextItem, ...]:
        return tuple(
            item for item in self.items if item.authority is ContextAuthority.RECALLED
        )

    @property
    def has_reliable_context(self) -> bool:
        """Whether anything authoritative was found.

        Context v0.1 §3: with no reliable context, Pulse asks rather than
        guesses. Recalled memory alone does not clear that bar -- answering a
        follow-up purely from a six-week-old memory is exactly the guess the
        specification warns against.
        """
        return bool(self.authoritative)

    def explain(self) -> tuple[str, ...]:
        """Human-readable provenance (v0.1 §4, v0.2 §11)."""
        lines: list[str] = []
        for result in self.layers:
            if result.unavailable is not None:
                lines.append(
                    f"{result.layer.value}: unavailable ({result.unavailable.value})"
                )
            elif result.contributed:
                suffix = f", {result.truncated} omitted" if result.truncated else ""
                lines.append(
                    f"{result.layer.value}: {len(result.items)} item(s){suffix}"
                )
        return tuple(lines)

    def unavailable_layers(self) -> tuple[ContextLayer, ...]:
        return tuple(
            result.layer for result in self.layers if result.unavailable is not None
        )


@dataclass(frozen=True, slots=True)
class ContextRequest:
    """What the resolver was asked for."""

    conversation_id: UUID | None = None

    current_message: str | None = None
    """What the user just said.

    Supplied by the caller rather than read from the database, because the
    current turn may not be persisted yet -- the conversation pipeline writes
    the user turn before generating, but a caller resolving context for an
    unsaved draft has nothing to read. Passing it in also makes the protection
    in the budgeter meaningful: the item exists, so it can be protected.
    """

    query: str | None = None
    """Free text used for semantic retrieval. Omit to skip memory entirely."""

    needs_long_term_memory: bool = False
    """Set by the Brain from the intent. v0.2 §10: query memory *only when*
    long-term information is required."""

    budget_tokens: int = 0
    history_turns: int = 0
    memory_limit: int = 0
    tags: tuple[str, ...] = field(default=())

    layers: frozenset[ContextLayer] = ALL_LAYERS
    """Which layers to resolve.

    Layer selection exists because the Context Engine is not the only component
    that can supply a layer's material. The conversation pipeline already sends
    the canonical transcript to the model as structured messages, and the
    Brain's memory port is the authority for recall. A caller that is already
    supplying a layer excludes it here, rather than resolving it a second time
    and hoping the duplicate is harmless -- duplicated history in the prompt
    costs tokens on every turn and lets two copies of the same conversation
    disagree once either side is truncated.

    An unselected layer is reported as ``NOT_REQUESTED``, exactly like a layer
    the request could not supply arguments for. It is not silently dropped: a
    layer missing from the bundle would be indistinguishable from a layer that
    found nothing.
    """

    def includes(self, layer: ContextLayer) -> bool:
        """Whether ``layer`` was asked for."""
        return layer in self.layers


__all__ = [
    "ALL_LAYERS",
    "ContextAuthority",
    "ContextBundle",
    "ContextItem",
    "ContextLayer",
    "ContextRequest",
    "ContextUnavailableReason",
    "LayerResult",
    "layer_priority",
]
