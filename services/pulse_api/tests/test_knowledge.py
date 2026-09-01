"""Knowledge Adapter tests (TASK 16).

No network. An ``httpx.MockTransport`` replays provider-shaped payloads.

Acceptance criterion: **freshness-sensitive requests use live data and failures
are explicit.** Both halves are tested directly.

Live Tavily compatibility is unverified — the adapter is written against the
documented API and no request has been made.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.brain.intent import ExecutionContext, FreshnessRequirement, Intent
from app.common.config import Settings
from app.knowledge.adapter import NullKnowledgeSource
from app.knowledge.brain_port import BrainKnowledgePort
from app.knowledge.contracts import (
    FreshnessWindow,
    KnowledgeDomain,
    KnowledgeQuery,
    KnowledgeUnavailableReason,
)
from app.knowledge.errors import KnowledgeUnavailableError
from app.knowledge.gateway import KnowledgeGateway, build_knowledge_gateway
from app.knowledge.sources.tavily import TavilySource
from uuid import uuid4

API_KEY = "tvly-test-key-must-never-appear"


def settings_for(*, key: str = API_KEY, provider: str = "tavily") -> Settings:
    return Settings(
        _env_file=None,
        knowledge_provider=provider,
        knowledge_api_key=SecretStr(key) if key else None,
        knowledge_timeout_seconds=1.0,
    )


def source_with(handler: Any, **kwargs: Any) -> tuple[TavilySource, dict]:
    captured: dict[str, Any] = {}

    def wrapped(request: httpx.Request) -> httpx.Response:
        captured["body"] = request.content
        captured["url"] = str(request.url)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
    return TavilySource(settings_for(**kwargs), client=client), captured


def payload(*, published: str | None = None, count: int = 1) -> dict[str, Any]:
    return {
        "results": [
            {
                "title": f"Result {i}",
                "url": f"https://news.example.com/{i}",
                "content": f"Live content {i}",
                "score": 0.9,
                **({"published_date": published} if published else {}),
            }
            for i in range(count)
        ]
    }


def gateway_with(source: object) -> KnowledgeGateway:
    return KnowledgeGateway((source,))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Failures are explicit (acceptance criterion, second half)
# ---------------------------------------------------------------------------
async def test_an_unconfigured_source_raises_rather_than_returning_nothing() -> None:
    """An empty response means "searched, found nothing" -- a different fact."""
    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await gateway_with(NullKnowledgeSource()).search(KnowledgeQuery(text="x"))

    assert (
        excinfo.value.unavailability.reason
        is KnowledgeUnavailableReason.NOT_CONFIGURED
    )


async def test_an_unconfigured_deployment_is_not_reported_as_an_unsupported_domain(
) -> None:
    """A missing credential must not look like "we don't support that yet".

    Both produce "no source serves this domain", but only one needs an operator
    to act. Conflating them means a production deployment with no API key looks
    healthy and nobody investigates.
    """
    unconfigured = gateway_with(NullKnowledgeSource())

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await unconfigured.search(
            KnowledgeQuery(text="x", domain=KnowledgeDomain.GENERAL_WEB)
        )

    assert (
        excinfo.value.unavailability.reason
        is KnowledgeUnavailableReason.NOT_CONFIGURED
    )


async def test_a_configured_source_still_refuses_an_unserved_domain() -> None:
    """The other side of the same distinction."""
    source, _ = source_with(lambda r: httpx.Response(200, json=payload()))

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await gateway_with(source).search(
            KnowledgeQuery(text="x", domain=KnowledgeDomain.SPORTS)
        )

    assert (
        excinfo.value.unavailability.reason
        is KnowledgeUnavailableReason.NO_SOURCE_FOR_DOMAIN
    )


async def test_a_missing_credential_is_reported() -> None:
    source = TavilySource(settings_for(key=""))

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await source.search(KnowledgeQuery(text="weather"))

    assert (
        excinfo.value.unavailability.reason
        is KnowledgeUnavailableReason.NOT_CONFIGURED
    )
    assert excinfo.value.retryable is False


@pytest.mark.parametrize(
    ("status", "reason", "retryable"),
    [
        (401, KnowledgeUnavailableReason.NOT_CONFIGURED, False),
        (429, KnowledgeUnavailableReason.RATE_LIMITED, True),
        (500, KnowledgeUnavailableReason.PROVIDER_ERROR, True),
    ],
)
async def test_status_codes_map_to_explicit_reasons(
    status: int, reason: KnowledgeUnavailableReason, retryable: bool
) -> None:
    source, _ = source_with(lambda r: httpx.Response(status, json={"error": "x"}))

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await source.search(KnowledgeQuery(text="x"))

    assert excinfo.value.unavailability.reason is reason
    assert excinfo.value.retryable is retryable


async def test_a_timeout_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("slow")

    source, _ = source_with(handler)

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await source.search(KnowledgeQuery(text="x"))

    assert excinfo.value.unavailability.reason is KnowledgeUnavailableReason.TIMEOUT
    assert excinfo.value.retryable is True


async def test_a_non_json_body_is_reported_as_invalid() -> None:
    source, _ = source_with(lambda r: httpx.Response(200, content=b"not json"))

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await source.search(KnowledgeQuery(text="x"))

    assert (
        excinfo.value.unavailability.reason
        is KnowledgeUnavailableReason.INVALID_RESPONSE
    )


async def test_an_empty_result_set_is_a_valid_answer_not_a_failure() -> None:
    """"I searched and found nothing" must remain expressible."""
    source, _ = source_with(lambda r: httpx.Response(200, json={"results": []}))

    response = await gateway_with(source).search(KnowledgeQuery(text="x"))

    assert response.is_empty is True
    assert len(response) == 0


# ---------------------------------------------------------------------------
# Freshness (acceptance criterion, first half)
# ---------------------------------------------------------------------------
async def test_a_live_request_asks_the_provider_for_a_recent_window() -> None:
    import json

    source, captured = source_with(lambda r: httpx.Response(200, json=payload()))

    await source.search(
        KnowledgeQuery(text="score", freshness=FreshnessWindow.LIVE)
    )

    body = json.loads(captured["body"])
    assert body["days"] == 1
    assert body["topic"] == "news"


async def test_an_unbounded_request_sends_no_window() -> None:
    import json

    source, captured = source_with(lambda r: httpx.Response(200, json=payload()))

    await source.search(KnowledgeQuery(text="history", freshness=FreshnessWindow.ANY))

    assert "days" not in json.loads(captured["body"])


async def test_a_stale_result_fails_a_live_request() -> None:
    """A week-old page answering "what is the score now" is the wrong answer."""
    old = (datetime.now(tz=UTC) - timedelta(days=30)).isoformat()
    source, _ = source_with(lambda r: httpx.Response(200, json=payload(published=old)))

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await gateway_with(source).search(
            KnowledgeQuery(text="score", freshness=FreshnessWindow.LIVE)
        )

    assert excinfo.value.unavailability.reason is KnowledgeUnavailableReason.STALE_RESULT


async def test_a_fresh_result_satisfies_a_live_request() -> None:
    recent = (datetime.now(tz=UTC) - timedelta(hours=2)).isoformat()
    source, _ = source_with(
        lambda r: httpx.Response(200, json=payload(published=recent))
    )

    response = await gateway_with(source).search(
        KnowledgeQuery(text="score", freshness=FreshnessWindow.LIVE)
    )

    assert len(response) == 1


async def test_a_stale_result_is_acceptable_when_freshness_is_unbounded() -> None:
    old = (datetime.now(tz=UTC) - timedelta(days=400)).isoformat()
    source, _ = source_with(lambda r: httpx.Response(200, json=payload(published=old)))

    response = await gateway_with(source).search(
        KnowledgeQuery(text="history", freshness=FreshnessWindow.ANY)
    )

    assert len(response) == 1


async def test_publication_date_is_used_rather_than_fetch_time() -> None:
    """A page from last year does not become current because it was just fetched."""
    old = (datetime.now(tz=UTC) - timedelta(days=200)).isoformat()
    source, _ = source_with(lambda r: httpx.Response(200, json=payload(published=old)))

    response = await source.search(KnowledgeQuery(text="x"))

    assert (datetime.now(tz=UTC) - response.results[0].metadata.retrieved_at).days > 100


# ---------------------------------------------------------------------------
# Provenance (Blueprint §16.2)
# ---------------------------------------------------------------------------
async def test_every_result_carries_source_metadata() -> None:
    source, _ = source_with(lambda r: httpx.Response(200, json=payload(count=3)))

    response = await source.search(KnowledgeQuery(text="x"))

    for result in response.results:
        assert result.metadata.source_id == "tavily"
        assert result.metadata.retrieved_at is not None
        assert result.metadata.canonical_url
        assert result.metadata.publisher == "news.example.com"


async def test_attribution_names_the_publisher_and_time() -> None:
    source, _ = source_with(lambda r: httpx.Response(200, json=payload()))

    response = await source.search(KnowledgeQuery(text="x"))

    assert "news.example.com" in response.results[0].attribution
    assert "retrieved" in response.results[0].attribution


# ---------------------------------------------------------------------------
# Domain routing refuses rather than approximates
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "domain",
    [
        KnowledgeDomain.SPORTS,
        KnowledgeDomain.WEATHER,
        KnowledgeDomain.SCHEDULES,
        KnowledgeDomain.PRICES,
    ],
)
async def test_an_unserved_domain_is_refused(domain: KnowledgeDomain) -> None:
    """A plausible-looking wrong answer is worse than an honest refusal."""
    source, captured = source_with(lambda r: httpx.Response(200, json=payload()))

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await gateway_with(source).search(KnowledgeQuery(text="x", domain=domain))

    assert (
        excinfo.value.unavailability.reason
        is KnowledgeUnavailableReason.NO_SOURCE_FOR_DOMAIN
    )
    assert "url" not in captured


async def test_the_general_web_domain_is_served() -> None:
    source, _ = source_with(lambda r: httpx.Response(200, json=payload()))

    assert gateway_with(source).source_for(KnowledgeDomain.GENERAL_WEB) is not None
    assert KnowledgeDomain.GENERAL_WEB in gateway_with(source).domains()


async def test_direct_resource_fetch_is_reported_unsupported() -> None:
    """Emulating it with a search would return something that is not the document."""
    source, _ = source_with(lambda r: httpx.Response(200, json=payload()))

    with pytest.raises(KnowledgeUnavailableError):
        await source.fetch("https://example.com/page")


# ---------------------------------------------------------------------------
# Credential handling
# ---------------------------------------------------------------------------
async def test_the_credential_is_not_echoed_in_an_error() -> None:
    body = {"error": f"invalid key {API_KEY}"}
    source, _ = source_with(lambda r: httpx.Response(401, json=body))

    with pytest.raises(KnowledgeUnavailableError) as excinfo:
        await source.search(KnowledgeQuery(text="x"))

    assert API_KEY not in str(excinfo.value)


def test_unavailability_repr_hides_detail() -> None:
    error = KnowledgeUnavailableError.of(
        KnowledgeUnavailableReason.PROVIDER_ERROR, f"key {API_KEY} rejected"
    )

    assert API_KEY not in repr(error.unavailability)


def test_an_unknown_provider_yields_a_null_source() -> None:
    gateway = build_knowledge_gateway(settings_for(provider="nonesuch"))

    assert gateway.domains() == frozenset()


def test_an_unconfigured_provider_yields_a_null_source() -> None:
    gateway = build_knowledge_gateway(settings_for(key=""))

    assert gateway.domains() == frozenset()


# ---------------------------------------------------------------------------
# Brain port
# ---------------------------------------------------------------------------
def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4())


async def test_the_brain_port_returns_attributed_snippets() -> None:
    source, _ = source_with(lambda r: httpx.Response(200, json=payload(count=2)))
    port = BrainKnowledgePort(gateway_with(source))

    results = await port.query(Intent(goal="what happened today"), context())

    assert len(results) == 2
    assert all("news.example.com" in entry for entry in results)


async def test_the_brain_port_surfaces_failure_rather_than_silence() -> None:
    """An empty tuple would be read as "nothing relevant exists"."""
    port = BrainKnowledgePort(gateway_with(NullKnowledgeSource()))

    results = await port.query(Intent(goal="what happened today"), context())

    assert len(results) == 1
    assert "unavailable" in results[0].lower()
    assert port.last_error is not None


async def test_the_brain_port_maps_live_freshness() -> None:
    import json

    source, captured = source_with(lambda r: httpx.Response(200, json=payload()))
    port = BrainKnowledgePort(gateway_with(source))

    await port.query(
        Intent(goal="score now", freshness_requirement=FreshnessRequirement.LIVE),
        context(),
    )

    assert json.loads(captured["body"])["days"] == 1


async def test_an_empty_goal_makes_no_request() -> None:
    source, captured = source_with(lambda r: httpx.Response(200, json=payload()))
    port = BrainKnowledgePort(gateway_with(source))

    results = await port.query(Intent(goal="   "), context())

    assert results == ()
    assert "url" not in captured


def test_a_query_requires_text() -> None:
    with pytest.raises(ValueError):
        KnowledgeQuery(text="   ")
