"""The Knowledge Gateway.

Routes a query to a source that actually serves its domain, validates results
against the requested freshness, and reports failure explicitly.

Master §13's flow is: intent → freshness requirement → source selection →
retrieval → validation → synthesis. This owns selection, retrieval and
validation; the Brain owns the rest.

**Domain routing refuses rather than approximates.** Only ``GENERAL_WEB`` has a
source in the MVP. A sports or weather request is refused with
``NO_SOURCE_FOR_DOMAIN`` rather than being handed to a general web search
labelled as a live sports feed -- a plausible-looking wrong answer is worse
than an honest refusal.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from app.common.config import Settings
from app.common.reliability import CircuitBreaker, RetryPolicy, retry
from app.knowledge.adapter import KnowledgeSource, NullKnowledgeSource
from app.knowledge.contracts import (
    FreshnessWindow,
    KnowledgeDomain,
    KnowledgeQuery,
    KnowledgeResponse,
    KnowledgeUnavailableReason,
)
from app.knowledge.errors import KnowledgeUnavailableError

logger = logging.getLogger("pulse-api")


class KnowledgeGateway:
    """Provider-agnostic entry point for live information."""

    __slots__ = ("_breaker", "_policy", "_sources")

    def __init__(
        self,
        sources: tuple[KnowledgeSource, ...],
        *,
        breaker: CircuitBreaker | None = None,
        policy: RetryPolicy | None = None,
    ) -> None:
        self._sources = sources
        # A search is a read, so retrying is free of side effects. Until now
        # the retryable flag on every failure was classified and then ignored.
        self._breaker = breaker or CircuitBreaker()
        self._policy = policy or RetryPolicy()

    # ------------------------------------------------------------------
    def source_for(self, domain: KnowledgeDomain) -> KnowledgeSource | None:
        """The first source serving ``domain``, or ``None``."""
        for source in self._sources:
            if domain in source.metadata().domains:
                return source
        return None

    def domains(self) -> frozenset[KnowledgeDomain]:
        covered: set[KnowledgeDomain] = set()
        for source in self._sources:
            covered |= source.metadata().domains
        return frozenset(covered)

    async def search(self, query: KnowledgeQuery) -> KnowledgeResponse:
        """Retrieve live information.

        Raises :class:`KnowledgeUnavailableError` on any failure. It never
        returns an empty response to signal one: an empty response means the
        search ran and found nothing, and letting an outage look like that
        would let the Brain answer from static model knowledge instead.
        """
        source = self.source_for(query.domain)
        if source is None:
            # A deployment whose sources serve *nothing* is misconfigured, not
            # one that merely lacks this domain. Reporting both as
            # NO_SOURCE_FOR_DOMAIN would hide a missing credential behind "we
            # don't support that yet" -- an operator would never investigate,
            # because nothing looks broken.
            if self._sources and all(
                not candidate.metadata().domains for candidate in self._sources
            ):
                raise KnowledgeUnavailableError.of(
                    KnowledgeUnavailableReason.NOT_CONFIGURED,
                    "No knowledge source is configured.",
                    retryable=False,
                    user_message="Live search isn't set up yet.",
                )

            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.NO_SOURCE_FOR_DOMAIN,
                f"No source serves {query.domain.value}.",
                retryable=False,
                user_message="I don't have a live source for that yet.",
            )

        if not self._breaker.allows_request():
            # Refused fast. A user told immediately is better served than one
            # who waits out a timeout to learn the same thing.
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.PROVIDER_ERROR,
                "Search is unavailable after repeated failures.",
                retryable=True,
                user_message="I can't look things up right now.",
            )

        async def attempt() -> KnowledgeResponse:
            try:
                return await source.search(query)
            except KnowledgeUnavailableError:
                raise
            except Exception as exc:
                logger.warning("Knowledge source failed", exc_info=True)
                raise KnowledgeUnavailableError.of(
                    KnowledgeUnavailableReason.PROVIDER_ERROR,
                    f"Source raised {type(exc).__name__}.",
                    retryable=True,
                ) from exc

        try:
            response = await retry(
                attempt,
                is_retryable=_is_retryable,
                policy=self._policy,
                idempotent=True,
            )
        except KnowledgeUnavailableError:
            self._breaker.record_failure()
            raise

        self._breaker.record_success()
        return self._validate(response, query, source)

    def _validate(
        self,
        response: KnowledgeResponse,
        query: KnowledgeQuery,
        source: KnowledgeSource,
    ) -> KnowledgeResponse:
        """Drop results that fail the freshness requirement.

        If a LIVE request retrieves only stale material, that is reported as
        ``STALE_RESULT`` rather than returned as a thin answer. "Here is
        something from last week" in response to "what is the score now" is a
        wrong answer delivered confidently.
        """
        if not response.results:
            return response

        fresh = tuple(
            result for result in response.results if source.validate(result, query)
        )

        if not fresh and query.freshness is not FreshnessWindow.ANY:
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.STALE_RESULT,
                f"No result met the {query.freshness.value} freshness window.",
                retryable=True,
                user_message="I could only find outdated information on that.",
            )

        return KnowledgeResponse(
            results=fresh,
            query=response.query,
            domain=response.domain,
            retrieved_at=response.retrieved_at,
        )

    def status(self) -> dict[str, object]:
        """Non-sensitive readiness for startup logging and telemetry."""
        return {
            "sources": [source.source_id for source in self._sources],
            "domains": sorted(domain.value for domain in self.domains()),
            "configured": any(
                getattr(source, "is_configured", False) for source in self._sources
            ),
            "retrieved_at": datetime.now(tz=UTC).isoformat(),
        }


def _is_retryable(error: BaseException) -> bool:
    """Only retry what the source classified as transient.

    Retrying a missing credential or an unsupported domain wastes the user's
    time to reach the same answer, and delays the error that would let someone
    fix it.
    """
    return isinstance(error, KnowledgeUnavailableError) and error.retryable


def build_knowledge_gateway(settings: Settings) -> KnowledgeGateway:
    """Construct the gateway. The only place a provider is chosen by name."""
    provider = settings.knowledge_provider.strip().lower()

    if provider == "tavily":
        from app.knowledge.sources.tavily import TavilySource

        source = TavilySource(settings)
        if source.is_configured:
            return KnowledgeGateway((source,))
        return KnowledgeGateway((NullKnowledgeSource(),))

    return KnowledgeGateway(
        (
            NullKnowledgeSource(
                KnowledgeUnavailableReason.NOT_CONFIGURED,
                f"Unknown knowledge provider: {provider or '(unset)'}",
            ),
        )
    )


__all__ = ["KnowledgeGateway", "build_knowledge_gateway"]
