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

import logging
from typing import Final
from uuid import UUID

from app.brain.intent import ExecutionContext
from app.common.database import AuthenticatedSession, Database
from app.context.contracts import (
    ALL_LAYERS,
    ContextBundle,
    ContextLayer,
    ContextRequest,
)
from app.context.engine import ContextEngine
from app.embedding_gateway.gateway import EmbeddingGateway
from app.security.injection import UntrustedSource, wrap_all

logger = logging.getLogger("pulse-api")

#: The layers the live conversation path asks for.
#:
#: Everything else in this set is already supplied by something that is the
#: authority for it, and resolving it here would produce a second copy:
#:
#: * ``ACTIVE_CONVERSATION`` -- the user's message is already the last entry of
#:   the structured message list the response generator sends.
#: * ``RECENT_HISTORY`` -- the conversation pipeline reads the transcript and
#:   passes it as messages. That transcript is canonical; a prose rendering of
#:   the same turns in the system prompt would be the same conversation twice,
#:   in two formats, able to disagree once either side is truncated.
#: * ``LONG_TERM_MEMORY`` -- the Brain's memory port performs recall, after the
#:   permission gate and only for an intent that routes to ``MEMORY_READ``.
#:   One authoritative retrieval path, not two.
#:
#: What remains is context the conversation path does *not* already have. In
#: this build that is ``EXTERNAL`` alone, which has no source yet, so a live
#: turn resolves to nothing and the request the model receives is unchanged.
#: The selection is the mechanism; the material arrives when a source does.
CONVERSATION_CONTEXT_LAYERS: Final[frozenset[ContextLayer]] = frozenset(
    {ContextLayer.EXTERNAL}
)


class BrainContextResolver:
    """Implements the Brain's ``ContextResolver`` port."""

    __slots__ = (
        "_current_message",
        "_engine",
        "_last_bundle",
        "_layers",
        "_needs_memory",
        "_query",
    )

    def __init__(
        self,
        session: AuthenticatedSession,
        embeddings: EmbeddingGateway,
        *,
        query: str | None = None,
        current_message: str | None = None,
        needs_long_term_memory: bool = False,
        layers: frozenset[ContextLayer] = ALL_LAYERS,
    ) -> None:
        self._engine = ContextEngine(session, embeddings)
        self._query = query
        self._current_message = current_message
        self._needs_memory = needs_long_term_memory
        self._layers = layers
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
                layers=self._layers,
            )
        )
        self._last_bundle = bundle
        return render(bundle)


class SessionScopedContextResolver:
    """The production ``ContextResolver``: one short-lived session per call.

    :class:`BrainContextResolver` takes a session, which is right for a caller
    that already has one. The Brain does not: it resolves context in the middle
    of a turn that may stream for tens of seconds, and a session held for that
    long is a pooled connection held for that long. So the session is opened
    here, used, and returned before this method does -- the same reasoning as
    ``_SessionScopedPermissions`` and the memory port.

    Never raises. The context resolver runs before the permission gate on every
    turn, so an exception here would turn a background lookup into a failed
    conversation. A resolver that cannot reach its sources returns ``None``,
    which is what the Brain already handles as "no context".

    Returning ``None`` rather than a note is deliberate, and differs from the
    memory port on purpose: recall is something the user asked for and its
    absence is worth saying out loud, while context is background material they
    never requested. Announcing that unnamed background material is missing
    would tell the model to hedge without telling it about what.
    """

    __slots__ = ("_database", "_embeddings", "_layers", "_user_id")

    def __init__(
        self,
        database: Database,
        user_id: UUID,
        embeddings: EmbeddingGateway,
        *,
        layers: frozenset[ContextLayer] = CONVERSATION_CONTEXT_LAYERS,
    ) -> None:
        self._database = database
        self._user_id = user_id
        self._embeddings = embeddings
        self._layers = layers

    async def resolve(self, context: ExecutionContext) -> str | None:
        try:
            async with self._database.authenticated_session(self._user_id) as session:
                return await BrainContextResolver(
                    session, self._embeddings, layers=self._layers
                ).resolve(context)
        except Exception:
            logger.exception("Context resolution failed; continuing without context.")
            return None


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

    external = bundle.by_layer(ContextLayer.EXTERNAL)
    if external:
        # Fenced like memory, and for a stronger reason: this came from a
        # third-party service. Rendered under ``KNOWLEDGE`` because that is the
        # existing source for "arrived from outside Pulse"; adding an enum
        # member to the injection module is a change for whichever task lands a
        # real external source, not for this one.
        #
        # Without this section a resolved external item would be dropped
        # silently -- the bundle would hold it, ``render`` would return
        # ``None``, and the layer would look empty rather than unrendered.
        sections.append(
            "From connected services:\n"
            + wrap_all([item.text for item in external], UntrustedSource.KNOWLEDGE)
        )

    if bundle.degraded:
        # Stated in the prompt, not just in telemetry: a model that knows part
        # of the context is missing can hedge instead of asserting.
        sections.append(
            "Note: some context could not be retrieved for this request."
        )

    return "\n\n".join(sections) if sections else None


__all__ = [
    "CONVERSATION_CONTEXT_LAYERS",
    "BrainContextResolver",
    "SessionScopedContextResolver",
    "render",
]
