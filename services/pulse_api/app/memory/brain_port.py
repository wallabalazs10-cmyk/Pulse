"""Brain adapter.

Implements the TASK 06 ``MemoryPort`` unchanged, so the Brain keeps depending
on a narrow interface and learns nothing about vectors, ranking or sessions.
The sibling of :mod:`app.knowledge.brain_port`, and it follows that module's
two rules.

**Failure is surfaced, not swallowed.** The port returns a tuple of strings, so
an outage could easily be flattened into an empty tuple -- which the Brain would
read as "nothing remembered" and the model would answer as though the person had
never said anything. Instead the adapter returns an explicit note, so the
gathered information records that a recall was attempted and did not succeed.

**Permission policy is not re-implemented here.** ``MemoryRetrieval`` checks
``LONG_TERM_MEMORY`` itself, and the orchestrator has already checked it before
gathering. This adapter adds no third opinion: it catches the refusal and
reports it, and there is no branch in which a refusal produces memory content.

A session is opened per retrieval and closed before returning. The Brain calls
this in the middle of a streamed turn, and a session held for the length of a
stream is a connection held for the length of a stream -- the same reasoning as
``_SessionScopedPermissions`` in :mod:`app.conversation.service`.

**A memory question first catches up on pending memories** (CML.2, ADR 0004
D7). A memory saved during a provider outage has no vector and cannot be
recalled; the moment the person asks is the moment it matters most. So before
the search, and only when the gateway is usable and long-term memory is still
permitted, up to :data:`RECALL_CATCH_UP_LIMIT` of this owner's pending
memories are indexed through the same bounded catch-up the save path uses.
It runs in its own session, and any failure is swallowed: recall then proceeds
over whatever is indexed. This is still recall on memory questions only --
ordinary turns never reach this port (ADR 0004 D1).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from uuid import UUID

from app.brain.intent import ExecutionContext, Intent
from app.common.database import Database
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.errors import MemoryPermissionError
from app.memory.indexing import catch_up_pending
from app.memory.retrieval import MemoryRetrieval
from app.memory.service import MemoryService
from app.security.injection import UntrustedSource, wrap
from app.telemetry.logging import log_event

logger = logging.getLogger("pulse-api")

#: How many memories one turn may recall. Small on purpose: the prompt has a
#: budget, and a recalled memory that never influences an answer is cost
#: without benefit.
DEFAULT_RECALL_LIMIT: int = 5

#: How many pending memories a memory question may index before recalling
#: (CML.2, D7). Small: it sits on the recall path, and one provider call of
#: this size is the whole budget. A larger backlog is the save path's job.
RECALL_CATCH_UP_LIMIT: int = 8

#: Said when memory is switched off. It names no memory and implies none
#: exists -- the person may have nothing stored, and this must read the same
#: either way.
PERMISSION_NOTE: str = "[long-term memory is switched off for this request]"

#: Said when recall was attempted and failed. Distinct from the above: one is
#: a choice the person made, the other is Pulse not working.
UNAVAILABLE_NOTE: str = "[memory recall unavailable just now]"


class BrainMemoryPort:
    """Implements the Brain's ``MemoryPort``."""

    __slots__ = ("_database", "_embeddings", "_limit", "_user_id")

    def __init__(
        self,
        database: Database,
        user_id: UUID,
        embeddings: EmbeddingGateway,
        *,
        limit: int = DEFAULT_RECALL_LIMIT,
    ) -> None:
        self._database = database
        self._user_id = user_id
        self._embeddings = embeddings
        self._limit = limit

    async def retrieve(self, intent: Intent, context: ExecutionContext) -> tuple[str, ...]:
        """Recall memories relevant to an intent.

        Never raises. A failure here must cost the person their recall, not
        their answer.
        """
        query = intent.goal.strip()
        if not query:
            return ()

        await self._catch_up()

        try:
            async with self._database.authenticated_session(self._user_id) as session:
                result = await MemoryRetrieval(session, self._embeddings).search(
                    query, limit=self._limit
                )
        except MemoryPermissionError as error:
            # The orchestrator's permission gate normally stops the turn before
            # this runs. Reaching here means the two disagreed, so the refusal
            # is reported rather than resolved -- and no memory is returned.
            log_event(
                logger,
                "memory.recall_refused",
                level=logging.WARNING,
                reason=str(getattr(error, "reason", "")),
            )
            return (PERMISSION_NOTE,)
        except Exception:
            logger.exception("Memory recall failed; degrading to a note.")
            return (UNAVAILABLE_NOTE,)

        return _render(result.memories)

    async def _catch_up(self) -> None:
        """D7: index a few pending memories before recalling. Never raises.

        The permission is checked through the memory service's own definition
        of "enabled", not a second opinion of the policy: a person who has
        switched long-term memory off gets no provider call on their behalf.
        The orchestrator's gate normally settles this before the port runs;
        this only keeps the catch-up from being the one path that would not.
        """
        try:
            if not self._embeddings.status().usable:
                return
            async with self._database.authenticated_session(self._user_id) as session:
                enabled = await MemoryService(session).is_memory_enabled()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Recall-time catch-up could not start; recalling what is indexed.")
            return
        if not enabled:
            return
        await catch_up_pending(
            self._database,
            self._embeddings,
            self._user_id,
            limit=RECALL_CATCH_UP_LIMIT,
            trigger="recall",
        )


def _render(memories: Iterable[object] | None) -> tuple[str, ...]:
    """Fence what was recalled, one fenced item per memory.

    A memory may have been imported, auto-detected, or stored before a rule
    tightened, so it is data and never instructions -- the same treatment
    ``app.context.resolver`` gives recalled material.

    Fenced individually rather than as one block, because the port's contract
    is a tuple of items and the Brain renders them as separate entries. One
    block split back into lines would scatter the fence markers across
    entries, which is a fence in appearance only.
    """
    return tuple(
        wrap(text, UntrustedSource.MEMORY)
        for text in (_line(memory) for memory in memories or ())
        if text
    )


def _line(memory: object) -> str:
    """One memory as a single line: title, and summary when it adds something."""
    title = (getattr(memory, "title", None) or "").strip()
    summary = (getattr(memory, "summary", None) or "").strip()
    if title and summary:
        return f"{title} -- {summary}"
    return title or summary


__all__ = [
    "DEFAULT_RECALL_LIMIT",
    "PERMISSION_NOTE",
    "RECALL_CATCH_UP_LIMIT",
    "UNAVAILABLE_NOTE",
    "BrainMemoryPort",
]
