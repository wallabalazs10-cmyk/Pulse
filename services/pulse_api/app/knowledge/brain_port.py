"""Brain adapter.

Implements the TASK 06 ``KnowledgePort`` unchanged, so the Brain keeps
depending on a narrow interface and learns nothing about search providers.

**Failure is surfaced, not swallowed.** The port returns a tuple of strings, so
an outage could easily be flattened into an empty tuple -- which the Brain would
read as "nothing relevant found" and answer from model knowledge. Instead the
adapter records the failure and returns an explicit note, so the gathered
information says a lookup was attempted and failed.
"""

from __future__ import annotations

import logging

from app.brain.intent import ExecutionContext, FreshnessRequirement, Intent
from app.knowledge.contracts import (
    FreshnessWindow,
    KnowledgeDomain,
    KnowledgeQuery,
)
from app.knowledge.errors import KnowledgeUnavailableError
from app.knowledge.gateway import KnowledgeGateway
from app.security.injection import UntrustedSource, wrap

logger = logging.getLogger("pulse-api")

#: Said when a lookup failed for a reason the gateway did not classify. It
#: names no provider and carries no detail: the user learns that the lookup did
#: not happen, and the diagnosis stays in the log where it belongs.
UNAVAILABLE_NOTE: str = "[live lookup unavailable just now]"

_FRESHNESS: dict[FreshnessRequirement, FreshnessWindow] = {
    FreshnessRequirement.LIVE: FreshnessWindow.LIVE,
    FreshnessRequirement.RECENT: FreshnessWindow.RECENT,
    FreshnessRequirement.NONE: FreshnessWindow.ANY,
}


class BrainKnowledgePort:
    """Implements the Brain's ``KnowledgePort``."""

    __slots__ = ("_gateway", "_last_error", "_max_results")

    def __init__(self, gateway: KnowledgeGateway, *, max_results: int = 5) -> None:
        self._gateway = gateway
        self._max_results = max_results
        self._last_error: KnowledgeUnavailableError | None = None

    @property
    def last_error(self) -> KnowledgeUnavailableError | None:
        """The most recent failure, for the trace."""
        return self._last_error

    async def query(
        self, intent: Intent, context: ExecutionContext
    ) -> tuple[str, ...]:
        """Retrieve live information for an intent."""
        self._last_error = None

        goal = intent.goal.strip()
        if not goal:
            return ()

        try:
            response = await self._gateway.search(
                KnowledgeQuery(
                    text=goal,
                    domain=KnowledgeDomain.GENERAL_WEB,
                    freshness=_FRESHNESS.get(
                        intent.freshness_requirement, FreshnessWindow.ANY
                    ),
                    locale=intent.language,
                    max_results=self._max_results,
                )
            )
        except KnowledgeUnavailableError as error:
            self._last_error = error
            # An explicit note, not an empty tuple. Silence here would be read
            # as "nothing relevant exists" and answered from static knowledge.
            return (f"[live lookup unavailable: {error.user_message}]",)
        except Exception:
            # The gateway converts a source's own exceptions, so reaching here
            # means a fault it did not anticipate. On the live turn path this
            # port must not be the thing that ends a conversation, so an
            # unclassified fault degrades exactly like a known outage -- and
            # the detail goes to the log, never to the user.
            logger.exception("Knowledge lookup failed; degrading to a note.")
            return (UNAVAILABLE_NOTE,)

        # A search result is the least trustworthy input Pulse handles: it is
        # arbitrary text from the open web, and fencing it is the difference
        # between quoting a page and obeying it.
        return tuple(
            wrap(
                f"{result.snippet} ({result.attribution})",
                UntrustedSource.KNOWLEDGE,
            )
            for result in response.results
        )


__all__ = ["UNAVAILABLE_NOTE", "BrainKnowledgePort"]
