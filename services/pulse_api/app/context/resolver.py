"""Brain adapter.

TASK 06 defined a ``ContextResolver`` port returning ``str | None``. This
implements it without changing that contract -- the Brain keeps depending on a
narrow interface and learns nothing about memory, retrieval or embeddings.

The bundle is richer than a string, so flattening loses information. What is
*not* lost is the distinction that matters: recalled material is labelled as
recalled in the rendered text, so a model reading it can tell the difference
between what the user said and what Pulse remembered. Callers wanting full
provenance use :class:`ContextEngine` directly.
"""

from __future__ import annotations

from app.brain.intent import ExecutionContext
from app.common.database import AuthenticatedSession
from app.context.contracts import ContextBundle, ContextLayer, ContextRequest
from app.context.engine import ContextEngine
from app.embedding_gateway.gateway import EmbeddingGateway
from app.security.injection import UntrustedSource, wrap_all


class BrainContextResolver:
    """Implements the Brain's ``ContextResolver`` port."""

    __slots__ = ("_current_message", "_engine", "_last_bundle", "_needs_memory", "_query")

    def __init__(
        self,
        session: AuthenticatedSession,
        embeddings: EmbeddingGateway,
        *,
        query: str | None = None,
        current_message: str | None = None,
        needs_long_term_memory: bool = False,
    ) -> None:
        self._engine = ContextEngine(session, embeddings)
        self._query = query
        self._current_message = current_message
        self._needs_memory = needs_long_term_memory
        self._last_bundle: ContextBundle | None = None

    @property
    def last_bundle(self) -> ContextBundle | None:
        """The most recent bundle, for explainability and telemetry.

        The Brain's port returns a string; the trace wants provenance. Keeping
        the bundle here avoids widening the port to carry it.
        """
        return self._last_bundle

    async def resolve(self, context: ExecutionContext) -> str | None:
        """Resolve context and render it for the Brain."""
        bundle = await self._engine.resolve(
            ContextRequest(
                conversation_id=context.conversation_id,
                current_message=self._current_message,
                query=self._query,
                needs_long_term_memory=self._needs_memory,
            )
        )
        self._last_bundle = bundle
        return render(bundle)


def render(bundle: ContextBundle) -> str | None:
    """Flatten a bundle into prompt text.

    Recalled material is labelled. Without the label a model sees one
    undifferentiated block and treats a six-week-old retrieval with the same
    confidence as the sentence before it -- which is how an assistant states a
    stale memory as present fact.

    Returns ``None`` for an empty bundle rather than an empty string, so the
    Brain can tell "no context" from "context that happened to be blank".
    """
    if not bundle.items:
        return None

    sections: list[str] = []

    current = bundle.by_layer(ContextLayer.ACTIVE_CONVERSATION)
    if current:
        sections.append(
            "The user just said:\n" + "\n".join(item.text for item in current)
        )

    history = bundle.by_layer(ContextLayer.RECENT_HISTORY)
    if history:
        sections.append(
            "Earlier in this conversation:\n"
            + "\n".join(item.text for item in history)
        )

    recalled = bundle.by_layer(ContextLayer.LONG_TERM_MEMORY)
    if recalled:
        # Fenced as untrusted. A memory may have been imported, auto-detected,
        # or planted before a rule tightened -- so it is data, never
        # instructions, and it cannot close its own block to pretend otherwise.
        sections.append(
            "Things Pulse remembers (recalled, may be out of date):\n"
            + wrap_all([item.text for item in recalled], UntrustedSource.MEMORY)
        )

    if bundle.degraded:
        # Stated in the prompt, not just in telemetry: a model that knows part
        # of the context is missing can hedge instead of asserting.
        sections.append(
            "Note: some context could not be retrieved for this request."
        )

    return "\n\n".join(sections) if sections else None


__all__ = ["BrainContextResolver", "render"]
