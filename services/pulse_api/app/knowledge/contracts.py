"""Knowledge contracts.

Blueprint §16.1-16.2. Provider-neutral, following the same discipline as the
Model, Voice and Embedding gateways: nothing above the adapter boundary names a
provider.

**Freshness is the point of this module.** Master §13: for time-sensitive
information the model's static knowledge is not sufficient by itself. So a
result carries ``retrieved_at`` and its source, and a failure to retrieve is an
explicit failure rather than a silent fall back to whatever the model happens
to believe. Answering a "what is the score right now" question from training
data is worse than saying nothing -- it is confidently stale.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

#: Retrieval never runs unbounded; a search that hangs blocks a turn.
DEFAULT_TIMEOUT_SECONDS: Final = 10.0
DEFAULT_MAX_RESULTS: Final = 5
MAX_RESULTS_CEILING: Final = 10


class KnowledgeDomain(StrEnum):
    """Blueprint §16 examples, plus the general fallback.

    Only ``GENERAL_WEB`` has a source in the MVP. The others exist so a request
    routes somewhere explicit and is *refused* explicitly rather than silently
    served by a general web search pretending to be a sports feed.
    """

    GENERAL_WEB = "GENERAL_WEB"
    SPORTS = "SPORTS"
    WEATHER = "WEATHER"
    SCHEDULES = "SCHEDULES"
    PRICES = "PRICES"


class FreshnessWindow(StrEnum):
    """How recent a result must be to be usable."""

    LIVE = "LIVE"
    """Minutes. Scores, prices, weather now."""

    RECENT = "RECENT"
    """Days to weeks."""

    ANY = "ANY"


class KnowledgeUnavailableReason(StrEnum):
    """Why nothing was retrieved.

    Distinct from "nothing was found". A search that returns no results is an
    answer; a search that could not run is not, and conflating them lets Pulse
    report "I found nothing" when it never looked.
    """

    NOT_CONFIGURED = "NOT_CONFIGURED"
    NO_SOURCE_FOR_DOMAIN = "NO_SOURCE_FOR_DOMAIN"
    """No adapter serves this domain. Refused, not approximated."""

    PROVIDER_ERROR = "PROVIDER_ERROR"
    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    STALE_RESULT = "STALE_RESULT"
    """Retrieved, but older than the request's freshness window."""


@dataclass(frozen=True, slots=True)
class KnowledgeUnavailability:
    """Structured explanation. ``user_message`` is always safe to show."""

    reason: KnowledgeUnavailableReason
    detail: str
    retryable: bool
    user_message: str = "I couldn't look that up just now."

    def __repr__(self) -> str:
        return (
            f"KnowledgeUnavailability(reason={self.reason.value}, "
            f"retryable={self.retryable})"
        )


@dataclass(frozen=True, slots=True)
class SourceMetadata:
    """Blueprint §16.2. Attached to every result, never optional.

    Without ``retrieved_at`` a caller cannot tell a result from thirty seconds
    ago from one served out of a cache an hour later, which is precisely the
    distinction a freshness-sensitive request turns on.
    """

    source_id: str
    retrieved_at: datetime
    publisher: str | None = None
    freshness: FreshnessWindow = FreshnessWindow.ANY
    confidence: float = 0.5
    canonical_url: str | None = None


@dataclass(frozen=True, slots=True)
class KnowledgeResult:
    """One retrieved item.

    Holding one means retrieval succeeded. There is no failed variant -- a
    failure raises, so an outage cannot be read as "no results".
    """

    title: str
    snippet: str
    metadata: SourceMetadata

    @property
    def attribution(self) -> str:
        """What the user is shown when the source matters."""
        publisher = self.metadata.publisher or self.metadata.source_id
        stamp = self.metadata.retrieved_at.strftime("%Y-%m-%d %H:%M UTC")
        return f"{publisher}, retrieved {stamp}"


@dataclass(frozen=True, slots=True)
class KnowledgeQuery:
    """A live-information request."""

    text: str
    domain: KnowledgeDomain = KnowledgeDomain.GENERAL_WEB
    freshness: FreshnessWindow = FreshnessWindow.ANY
    locale: str | None = None
    max_results: int = DEFAULT_MAX_RESULTS

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("A knowledge query needs text.")


@dataclass(frozen=True, slots=True)
class KnowledgeResponse:
    """Everything a retrieval produced, with provenance intact."""

    results: tuple[KnowledgeResult, ...]
    query: str
    domain: KnowledgeDomain
    retrieved_at: datetime

    def __len__(self) -> int:
        return len(self.results)

    @property
    def is_empty(self) -> bool:
        """A genuine "nothing found". Not the same as unavailable."""
        return not self.results

    def sources(self) -> tuple[str, ...]:
        return tuple(result.attribution for result in self.results)


@dataclass(frozen=True, slots=True)
class SourceCapabilities:
    """What an adapter serves."""

    source_id: str
    domains: frozenset[KnowledgeDomain]
    supports_freshness: frozenset[FreshnessWindow]
    max_results: int = MAX_RESULTS_CEILING


__all__ = [
    "DEFAULT_MAX_RESULTS",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_RESULTS_CEILING",
    "FreshnessWindow",
    "KnowledgeDomain",
    "KnowledgeQuery",
    "KnowledgeResponse",
    "KnowledgeResult",
    "KnowledgeUnavailability",
    "KnowledgeUnavailableReason",
    "SourceCapabilities",
    "SourceMetadata",
]
