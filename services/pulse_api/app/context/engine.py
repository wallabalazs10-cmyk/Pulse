"""The Context Engine.

Context v0.1 §3 defines the resolution strategy: search the active conversation
first, then short-term context, then long-term memory, then approved external
sources — and **if no reliable context exists, ask for clarification instead of
guessing**.

v0.2 §10 adds the constraint that shapes the cost profile: query long-term
memory **only when long-term information is required**, and avoid retrieving
unrelated memories. Retrieval costs an embedding call and a vector scan on the
conversational latency path, so "just fetch some memories in case" is not a
neutral default.

Three properties this module is responsible for:

**Layers stay separated.** Each contributes its own :class:`LayerResult` with
its own provenance, and they are merged only at the end, by the budgeter. A
retrieved memory never becomes indistinguishable from something the user said.

**Degradation is visible.** When memory cannot be reached — permission denied,
provider down, database unavailable — the bundle says so. It does not quietly
return conversation-only context that looks complete, because "you have no
memories about that" and "memory was unreachable" produce the same empty list
and lead to very different answers.

**Nothing is promoted.** Reading context never writes a memory. Master §12:
temporary context must not silently become long-term knowledge.
"""

from __future__ import annotations

import logging
from uuid import UUID

from app.common.database import AuthenticatedSession
from app.context.budget import DEFAULT_BUDGET_TOKENS, allocate
from app.context.contracts import (
    ContextBundle,
    ContextItem,
    ContextLayer,
    ContextRequest,
    ContextUnavailableReason,
    LayerResult,
)
from app.conversation.repository import ConversationRepository
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryPermissionError
from app.memory.retrieval import MemoryFilters, MemoryRetrieval
from app.permissions.capabilities import Capability
from app.permissions.service import PermissionCenter
from app.telemetry.validation import record_memory_recalled

logger = logging.getLogger("pulse-api")

#: Turns of the current conversation treated as recent history. Bounded so a
#: long conversation cannot crowd out memory entirely.
DEFAULT_HISTORY_TURNS = 12

#: Memories retrieved when long-term context is required. Small on purpose --
#: v0.2 §12 asks for fewer unnecessary lookups, and a wide net mostly adds
#: plausible-but-unrelated material for the model to be misled by.
DEFAULT_MEMORY_LIMIT = 5


class ContextEngine:
    """Resolves what the Brain should know before answering."""

    __slots__ = ("_embeddings", "_permissions", "_session")

    def __init__(
        self, session: AuthenticatedSession, embeddings: EmbeddingGateway
    ) -> None:
        self._session = session
        self._embeddings = embeddings
        self._permissions = PermissionCenter(session)

    async def resolve(self, request: ContextRequest) -> ContextBundle:
        """Walk the layers outward and assemble a budgeted bundle.

        Never raises for an unavailable layer. A missing layer is recorded and
        the rest of the context is still returned — an answer built on the
        conversation alone is usually better than no answer, provided the
        caller can tell that is what happened.

        Only the layers named by ``request.layers`` are resolved. The check
        happens before each layer does any work, so an unselected layer costs
        no query, no embedding call and no permission check — the point of
        selection is to *not* do the work, not to discard its result
        afterwards.
        """
        budget = request.budget_tokens or DEFAULT_BUDGET_TOKENS
        results: list[LayerResult] = []

        results.append(self._active_conversation(request))
        results.append(await self._recent_history(request))
        results.append(await self._long_term_memory(request))
        results.append(self._external(request))

        collected = [item for result in results for item in result.items]
        allocation = allocate(collected, budget_tokens=budget)

        kept_ids = {id(item) for item in allocation.kept}
        adjusted: list[LayerResult] = []
        for result in results:
            kept = tuple(item for item in result.items if id(item) in kept_ids)
            adjusted.append(
                LayerResult(
                    layer=result.layer,
                    items=kept,
                    unavailable=(
                        result.unavailable
                        if result.unavailable is not None
                        else (
                            ContextUnavailableReason.BUDGET_EXHAUSTED
                            if result.items and not kept
                            else None
                        )
                    ),
                    truncated=len(result.items) - len(kept),
                )
            )

        degraded = any(
            result.unavailable
            in (
                ContextUnavailableReason.PERMISSION_DENIED,
                ContextUnavailableReason.RETRIEVAL_UNAVAILABLE,
            )
            for result in adjusted
        )

        return ContextBundle(
            items=allocation.kept,
            layers=tuple(adjusted),
            total_tokens=allocation.total_tokens,
            budget_tokens=budget,
            degraded=degraded,
        )

    # ------------------------------------------------------------------
    def _active_conversation(self, request: ContextRequest) -> LayerResult:
        """What the user just said. The highest-priority layer.

        Comes from the request rather than the database: the current turn may
        not be persisted yet, and a caller resolving context for an unsaved
        draft has nothing to read. It also makes the budgeter's protection
        real -- an item that does not exist cannot be protected from
        truncation.
        """
        if not request.includes(ContextLayer.ACTIVE_CONVERSATION):
            return _not_requested(ContextLayer.ACTIVE_CONVERSATION)

        if not request.current_message or not request.current_message.strip():
            return _not_requested(ContextLayer.ACTIVE_CONVERSATION)

        return LayerResult(
            layer=ContextLayer.ACTIVE_CONVERSATION,
            items=(
                ContextItem(
                    layer=ContextLayer.ACTIVE_CONVERSATION,
                    text=request.current_message.strip(),
                ),
            ),
        )

    async def _recent_history(self, request: ContextRequest) -> LayerResult:
        """Turns from the current conversation. Authoritative.

        The most recent turns, oldest first once selected: a model reads a
        conversation forwards, and handing it the last twelve turns in reverse
        would be a subtle and hard-to-spot corruption of meaning.

        Checked against the selection before the query runs: a caller that
        already holds the transcript must not pay for it a second time.
        """
        if not request.includes(ContextLayer.RECENT_HISTORY):
            return _not_requested(ContextLayer.RECENT_HISTORY)

        if request.conversation_id is None:
            return _not_requested(ContextLayer.RECENT_HISTORY)

        limit = request.history_turns or DEFAULT_HISTORY_TURNS
        try:
            # The most recent turns, fetched as such. Loading 200 ascending and
            # slicing the tail both over-fetched by ~16x and, past 200 turns,
            # returned rows 189-200 forever instead of the latest ones.
            turns = await ConversationRepository(self._session).list_recent_turns(
                request.conversation_id, limit=limit
            )
        except Exception:
            # A conversation the caller does not own, or a database problem.
            # Either way the layer is unavailable, not empty.
            logger.warning("Recent history unavailable", exc_info=True)
            return LayerResult(
                layer=ContextLayer.RECENT_HISTORY,
                unavailable=ContextUnavailableReason.RETRIEVAL_UNAVAILABLE,
            )

        return LayerResult(
            layer=ContextLayer.RECENT_HISTORY,
            items=tuple(
                ContextItem(
                    layer=ContextLayer.RECENT_HISTORY,
                    text=f"{turn.role}: {turn.content}",
                    source_id=turn.id,
                    occurred_at=turn.created_at,
                )
                for turn in turns
            ),
        )

    async def _long_term_memory(self, request: ContextRequest) -> LayerResult:
        """Retrieved memories. Recalled, never authoritative.

        Skipped entirely unless the caller says long-term information is
        required (v0.2 §10). That decision belongs to the Brain, which knows
        the request type; guessing here would put an embedding call on every
        turn including "hello".

        Two independent switches must both be on: the layer has to be selected
        *and* the caller has to say long-term information is required. A caller
        whose recall is performed elsewhere turns the layer off and cannot
        re-enable it by accident through the intent flag.
        """
        if not request.includes(ContextLayer.LONG_TERM_MEMORY):
            return _not_requested(ContextLayer.LONG_TERM_MEMORY)

        if not request.needs_long_term_memory or not request.query:
            return _not_requested(ContextLayer.LONG_TERM_MEMORY)

        if not (await self._permissions.check(Capability.LONG_TERM_MEMORY)).allowed:
            return LayerResult(
                layer=ContextLayer.LONG_TERM_MEMORY,
                unavailable=ContextUnavailableReason.PERMISSION_DENIED,
            )

        try:
            result = await MemoryRetrieval(self._session, self._embeddings).search(
                request.query,
                filters=MemoryFilters(tags=request.tags),
                limit=request.memory_limit or DEFAULT_MEMORY_LIMIT,
            )
        except MemoryPermissionError:
            return LayerResult(
                layer=ContextLayer.LONG_TERM_MEMORY,
                unavailable=ContextUnavailableReason.PERMISSION_DENIED,
            )
        except EmbeddingUnavailableError:
            # The provider is down. Say so rather than returning nothing and
            # letting the Brain conclude the user has no relevant memories.
            logger.warning("Memory retrieval unavailable: embeddings")
            return LayerResult(
                layer=ContextLayer.LONG_TERM_MEMORY,
                unavailable=ContextUnavailableReason.RETRIEVAL_UNAVAILABLE,
            )
        except Exception:
            logger.warning("Memory retrieval failed", exc_info=True)
            return LayerResult(
                layer=ContextLayer.LONG_TERM_MEMORY,
                unavailable=ContextUnavailableReason.RETRIEVAL_UNAVAILABLE,
            )

        scores = {scored.memory_id: scored.score for scored in result.scores}
        items = tuple(
            ContextItem(
                layer=ContextLayer.LONG_TERM_MEMORY,
                text=_memory_text(memory.title, memory.summary),
                source_id=memory.id,
                occurred_at=memory.updated_at,
                relevance=scores.get(memory.id),
            )
            for memory in result.memories
            if memory.title
        )
        # Against memories stored, this is the ratio that decides whether
        # memory earns its place: stored-and-never-recalled is cost without
        # value.
        record_memory_recalled(len(items))
        return LayerResult(layer=ContextLayer.LONG_TERM_MEMORY, items=items)

    def _external(self, request: ContextRequest) -> LayerResult:
        """Approved external services.

        No source exists in the MVP. Reported as not implemented rather than
        omitted, so the absence is legible instead of looking like a user with
        nothing connected.

        ``NOT_IMPLEMENTED`` and ``NOT_REQUESTED`` stay distinct here: one says
        Pulse cannot do this yet, the other says this caller did not ask.
        """
        if not request.includes(ContextLayer.EXTERNAL):
            return _not_requested(ContextLayer.EXTERNAL)

        return LayerResult(
            layer=ContextLayer.EXTERNAL,
            unavailable=ContextUnavailableReason.NOT_IMPLEMENTED,
        )


def _not_requested(layer: ContextLayer) -> LayerResult:
    """A layer that was asked for nothing.

    Either it was left out of the selection, or the request carried no
    arguments it could use. Both are "nobody asked", which is why they share a
    reason: neither is a failure, and the bundle still names the layer so the
    absence can be read back.
    """
    return LayerResult(
        layer=layer, unavailable=ContextUnavailableReason.NOT_REQUESTED
    )


def _memory_text(title: str | None, summary: str | None) -> str:
    if title and summary:
        return f"{title} — {summary}"
    return title or summary or ""


__all__ = ["DEFAULT_HISTORY_TURNS", "DEFAULT_MEMORY_LIMIT", "ContextEngine"]
