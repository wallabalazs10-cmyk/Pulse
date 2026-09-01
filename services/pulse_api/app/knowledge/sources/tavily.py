"""Tavily search adapter.

The only module in Pulse that knows this provider exists. Implemented directly
on the HTTP API with ``httpx`` -- as with the Claude and OpenAI adapters, no
vendor type exists in the process at all.

Endpoint: ``POST https://api.tavily.com/search`` with ``{"api_key", "query",
"max_results", "search_depth", "topic", "days"}``, returning
``{"results": [{"title", "url", "content", "score", "published_date"}]}``.

Serves ``GENERAL_WEB`` only. Sports, weather, schedules and prices route
elsewhere and are refused, rather than being answered by a general web search
wearing a sports-feed label.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import urlparse

import httpx

from app.common.config import Settings
from app.knowledge.contracts import (
    MAX_RESULTS_CEILING,
    FreshnessWindow,
    KnowledgeDomain,
    KnowledgeQuery,
    KnowledgeResponse,
    KnowledgeResult,
    KnowledgeUnavailableReason,
    SourceCapabilities,
    SourceMetadata,
)
from app.knowledge.errors import KnowledgeUnavailableError

API_BASE: Final = "https://api.tavily.com"
SEARCH_PATH: Final = "/search"

#: Freshness maps to the provider's day window. LIVE asks for one day rather
#: than zero: "today" is the narrowest window the API expresses, and asking for
#: nothing would return nothing.
_FRESHNESS_DAYS: Final[dict[FreshnessWindow, int | None]] = {
    FreshnessWindow.LIVE: 1,
    FreshnessWindow.RECENT: 14,
    FreshnessWindow.ANY: None,
}

_STATUS_REASONS: Final[dict[int, tuple[KnowledgeUnavailableReason, bool]]] = {
    400: (KnowledgeUnavailableReason.PROVIDER_ERROR, False),
    401: (KnowledgeUnavailableReason.NOT_CONFIGURED, False),
    403: (KnowledgeUnavailableReason.NOT_CONFIGURED, False),
    429: (KnowledgeUnavailableReason.RATE_LIMITED, True),
    500: (KnowledgeUnavailableReason.PROVIDER_ERROR, True),
    502: (KnowledgeUnavailableReason.PROVIDER_ERROR, True),
    503: (KnowledgeUnavailableReason.PROVIDER_ERROR, True),
}


class TavilySource:
    """Tavily behind the Pulse ``KnowledgeSource`` interface."""

    source_id = "tavily"

    __slots__ = ("_api_key", "_client", "_timeout")

    def __init__(
        self, settings: Settings, *, client: httpx.AsyncClient | None = None
    ) -> None:
        key = settings.knowledge_api_key
        self._api_key = key.get_secret_value() if key is not None else ""
        self._timeout = float(settings.knowledge_timeout_seconds)
        self._client = client

    # ------------------------------------------------------------------
    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    def metadata(self) -> SourceCapabilities:
        return SourceCapabilities(
            source_id=self.source_id,
            domains=frozenset({KnowledgeDomain.GENERAL_WEB}),
            supports_freshness=frozenset(FreshnessWindow),
            max_results=MAX_RESULTS_CEILING,
        )

    async def health(self) -> bool:
        if not self.is_configured:
            return False
        try:
            await self.search(KnowledgeQuery(text="ping", max_results=1))
        except KnowledgeUnavailableError:
            return False
        return True

    # ------------------------------------------------------------------
    async def search(self, query: KnowledgeQuery) -> KnowledgeResponse:
        """Run a live search.

        Raises rather than returning nothing on failure. An empty
        ``KnowledgeResponse`` means the search ran and found nothing, which is a
        different fact the caller may legitimately report to the user.
        """
        self._require_configuration()

        if KnowledgeDomain.GENERAL_WEB not in self.metadata().domains or (
            query.domain is not KnowledgeDomain.GENERAL_WEB
        ):
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.NO_SOURCE_FOR_DOMAIN,
                f"{self.source_id} does not serve {query.domain.value}.",
                retryable=False,
            )

        payload: dict[str, Any] = {
            "api_key": self._api_key,
            "query": query.text,
            "max_results": min(query.max_results, MAX_RESULTS_CEILING),
            "search_depth": "basic",
        }
        days = _FRESHNESS_DAYS[query.freshness]
        if days is not None:
            payload["days"] = days
            # The provider only honours a day window on news-style searches.
            payload["topic"] = "news"

        document = await self._post(payload)
        return self._to_response(document, query)

    async def fetch(self, resource: str) -> KnowledgeResult:
        """Retrieve one specific resource.

        Not supported by this provider's search API. Reported explicitly rather
        than emulated with a search for the URL, which would return something
        plausible that is not the requested document.
        """
        raise KnowledgeUnavailableError.of(
            KnowledgeUnavailableReason.NO_SOURCE_FOR_DOMAIN,
            f"{self.source_id} does not support direct resource fetch.",
            retryable=False,
        )

    def validate(self, result: KnowledgeResult, query: KnowledgeQuery) -> bool:
        """Whether a result satisfies the query's freshness requirement.

        A result older than the window is rejected here rather than passed on
        with a caveat. For a LIVE request, a week-old page is not a weaker
        answer -- it is the wrong answer.
        """
        if query.freshness is FreshnessWindow.ANY:
            return bool(result.snippet.strip())
        if not result.snippet.strip():
            return False

        age_days = (datetime.now(tz=UTC) - result.metadata.retrieved_at).days
        limit = _FRESHNESS_DAYS[query.freshness]
        return limit is None or age_days <= limit

    # ------------------------------------------------------------------
    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        owns = self._client is None
        try:
            response = await client.post(
                f"{API_BASE}{SEARCH_PATH}",
                json=payload,
                headers={"content-type": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.TIMEOUT, "Search timed out.", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.PROVIDER_ERROR,
                f"Transport failure: {type(exc).__name__}",
                retryable=True,
            ) from exc
        finally:
            if owns:
                await client.aclose()

        if response.status_code >= 400:
            raise self._status_error(response.status_code)

        try:
            document = response.json()
        except ValueError as exc:
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.INVALID_RESPONSE,
                "Response body was not JSON.",
                retryable=True,
            ) from exc

        if not isinstance(document, dict):
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.INVALID_RESPONSE,
                "Response body was not an object.",
                retryable=True,
            )
        return document

    def _to_response(
        self, document: dict[str, Any], query: KnowledgeQuery
    ) -> KnowledgeResponse:
        retrieved_at = datetime.now(tz=UTC)
        raw_results = document.get("results")
        if not isinstance(raw_results, list):
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.INVALID_RESPONSE,
                "Response carried no results array.",
                retryable=True,
            )

        results: list[KnowledgeResult] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue
            snippet = entry.get("content")
            title = entry.get("title")
            if not isinstance(snippet, str) or not snippet.strip():
                continue

            url = entry.get("url") if isinstance(entry.get("url"), str) else None
            results.append(
                KnowledgeResult(
                    title=str(title or "").strip() or (url or "Untitled"),
                    snippet=snippet.strip(),
                    metadata=SourceMetadata(
                        source_id=self.source_id,
                        retrieved_at=_published_at(entry) or retrieved_at,
                        publisher=_publisher(url),
                        freshness=query.freshness,
                        confidence=_confidence(entry),
                        canonical_url=url,
                    ),
                )
            )

        return KnowledgeResponse(
            results=tuple(results),
            query=query.text,
            domain=query.domain,
            retrieved_at=retrieved_at,
        )

    def _status_error(self, status_code: int) -> KnowledgeUnavailableError:
        """Map a status without echoing the provider's body.

        The body can contain the query and the credential; neither belongs in
        an exception message.
        """
        reason, retryable = _STATUS_REASONS.get(
            status_code, (KnowledgeUnavailableReason.PROVIDER_ERROR, status_code >= 500)
        )
        return KnowledgeUnavailableError.of(
            reason, f"Search provider returned HTTP {status_code}.", retryable=retryable
        )

    def _require_configuration(self) -> None:
        if not self._api_key:
            raise KnowledgeUnavailableError.of(
                KnowledgeUnavailableReason.NOT_CONFIGURED,
                "KNOWLEDGE_API_KEY is not set.",
                retryable=False,
            )


def _publisher(url: str | None) -> str | None:
    """The host, as a human-readable publisher."""
    if not url:
        return None
    host = urlparse(url).netloc
    return host.removeprefix("www.") or None


def _published_at(entry: dict[str, Any]) -> datetime | None:
    """Parse the provider's publication date when present.

    Used as ``retrieved_at`` for the item so freshness reflects *when the
    information dates from*, not when Pulse happened to ask. A page published
    last year does not become current because it was fetched a second ago.
    """
    raw = entry.get("published_date")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _confidence(entry: dict[str, Any]) -> float:
    score = entry.get("score")
    if isinstance(score, int | float):
        return max(0.0, min(1.0, float(score)))
    return 0.5


__all__ = ["API_BASE", "TavilySource"]
