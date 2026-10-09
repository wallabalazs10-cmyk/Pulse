"""Observability tests (TASK 23).

Acceptance: **a request can be traced across the Brain, model and tool layers
without logging secrets.** Both halves are tested — correlation and redaction.

Pure: no database, no provider, no network.
"""

from __future__ import annotations

import json
import logging
from typing import Any, cast

import pytest
from app.telemetry.context import bind, current, current_request_id, release
from app.telemetry.logging import StructuredFormatter, log_event
from app.telemetry.metrics import (
    LATENCY_BUCKETS_MS,
    MetricsRegistry,
)
from app.telemetry.redaction import (
    SAFE_FIELDS,
    dropped_fields,
    safe_fields,
    scrub,
)


def _section(registry: MetricsRegistry, name: str) -> dict[str, Any]:
    """One part of the snapshot, typed for indexing (the snapshot is
    ``dict[str, object]`` because its parts differ in shape)."""
    return cast(dict[str, Any], registry.snapshot()[name])


def render(record: logging.LogRecord) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(StructuredFormatter().format(record)))


def make_record(message: str, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        name="pulse-api",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


# ---------------------------------------------------------------------------
# No secrets in logs
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "secret",
    [
        "sk-ant-api03-abcdefghijklmnopqrstuvwxyz",
        "tvly-abcdefghijklmnop",
        "xi-api-key-abcdefghijklmnop",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.abcdefghijk",
        "Bearer abcdefghijklmnopqrst",
        "4111 1111 1111 1111",
        "someone@example.com",
        "password: hunter2",
        "api_key=abcdef123456",
    ],
)
def test_credential_shaped_content_is_scrubbed(secret: str) -> None:
    cleaned = scrub(f"failed with {secret} attached")

    assert secret not in cleaned
    assert "redacted" in cleaned


def test_a_secret_in_a_log_message_never_reaches_output() -> None:
    payload = render(make_record("provider rejected sk-ant-api03-supersecretvalue"))

    assert "supersecretvalue" not in json.dumps(payload)


# ---------------------------------------------------------------------------
# Field allow-list
# ---------------------------------------------------------------------------
def test_unknown_fields_are_dropped() -> None:
    """The primary defence.

    A deny-list would have to anticipate every field anyone ever adds; the
    allow-list only has to know what is safe.
    """
    kept = safe_fields(
        {
            "trace_id": "t-1",
            "title": "my private memory",
            "transcript": "what the user said",
            "prompt": "system prompt",
        }
    )

    assert kept == {"trace_id": "t-1"}


def test_user_content_cannot_be_logged_even_deliberately() -> None:
    payload = render(
        make_record(
            "memory saved",
            title="Prefers tea",
            summary="A private detail",
            content="raw user text",
        )
    )
    serialised = json.dumps(payload)

    assert "Prefers tea" not in serialised
    assert "A private detail" not in serialised
    assert "raw user text" not in serialised


def test_dropped_fields_are_reportable() -> None:
    assert dropped_fields({"trace_id": "x", "title": "y", "prompt": "z"}) == (
        "prompt",
        "title",
    )


def test_no_content_bearing_name_is_on_the_allow_list() -> None:
    """A guard against the list drifting into unsafe territory."""
    forbidden = {
        "title",
        "summary",
        "content",
        "text",
        "transcript",
        "prompt",
        "message_body",
        "query",
        "memory",
        "arguments",
        "payload",
        "audio",
        "email",
        "password",
        "token",
        "api_key",
        "authorization",
    }

    assert SAFE_FIELDS.isdisjoint(forbidden)


def test_a_structured_value_is_replaced_wholesale() -> None:
    """An allow-listed field holding a dict is a mistake, not a schema."""
    kept = safe_fields({"reason": {"secret": "value"}})

    assert kept["reason"] == "[redacted]"


def test_an_allow_listed_string_is_still_scrubbed() -> None:
    kept = safe_fields({"reason": "rejected sk-ant-api03-abcdefghijklmnop"})

    assert "sk-ant" not in kept["reason"]


def test_an_exception_logs_its_type_not_a_traceback() -> None:
    """A traceback carries paths and local variable reprs."""
    try:
        raise ValueError("secret detail inside the message")
    except ValueError:
        import sys

        record = make_record("operation failed")
        record.exc_info = sys.exc_info()
        payload = render(record)

    assert payload["error_type"] == "ValueError"
    assert "secret detail" not in json.dumps(payload)


def test_a_very_long_message_is_truncated() -> None:
    cleaned = scrub("x" * 10_000)

    assert len(cleaned) < 10_000
    assert cleaned.endswith("[truncated]")


# ---------------------------------------------------------------------------
# Correlation across layers
# ---------------------------------------------------------------------------
def test_correlation_ids_attach_without_being_passed() -> None:
    """The acceptance criterion: one id across layers that share no signature."""
    tokens = bind(request_id="req-1", trace_id="trace-1", user_id="user-1")
    try:
        payload = render(make_record("tool.completed", tool_id="memory.save"))
    finally:
        release(tokens)

    assert payload["request_id"] == "req-1"
    assert payload["trace_id"] == "trace-1"
    assert payload["tool_id"] == "memory.save"


def test_a_request_id_is_generated_when_absent() -> None:
    tokens = bind()
    try:
        assert current_request_id()
    finally:
        release(tokens)


def test_releasing_restores_the_previous_context() -> None:
    """A nested bind must not wipe the outer request's ids."""
    outer = bind(request_id="outer")
    inner = bind(request_id="inner")
    assert current_request_id() == "inner"

    release(inner)
    assert current_request_id() == "outer"

    release(outer)


def test_unset_ids_are_omitted_rather_than_empty() -> None:
    tokens = bind(request_id="req-1")
    try:
        fields = current()
    finally:
        release(tokens)

    assert "trace_id" not in fields
    assert "user_id" not in fields


def test_log_event_keeps_variables_out_of_the_message() -> None:
    """The message is the one place only pattern matching protects."""
    logger = logging.getLogger("pulse-api-test")
    logger.handlers = []
    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger.addHandler(Capture())
    logger.setLevel(logging.INFO)

    log_event(logger, "tool.refused", tool_id="memory.save", outcome="DENIED")

    assert records[0].getMessage() == "tool.refused"
    assert render(records[0])["tool_id"] == "memory.save"


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def test_counters_and_labels_are_recorded() -> None:
    registry = MetricsRegistry()
    registry.increment("http_requests", path="/v1/memories", method="GET")
    registry.increment("http_requests", path="/v1/memories", method="GET")

    counters = _section(registry, "counters")

    assert counters["http_requests{method=GET,path=/v1/memories}"] == 2


def test_latency_is_recorded_even_when_the_block_raises() -> None:
    """A timed-out request is exactly the one whose latency you want."""
    registry = MetricsRegistry()

    with pytest.raises(RuntimeError), registry.timer("model_generate_ms"):
        raise RuntimeError("boom")

    latency = _section(registry, "latency")
    assert any("outcome=error" in key for key in latency)


def test_a_successful_block_is_labelled_ok() -> None:
    registry = MetricsRegistry()

    with registry.timer("model_generate_ms"):
        pass

    assert any("outcome=ok" in key for key in _section(registry, "latency"))


def test_provider_health_is_numeric_for_alerting() -> None:
    """ "Is anything zero" is a question a metrics backend can answer."""
    registry = MetricsRegistry()
    registry.set_gauge("provider_health", 0.0, provider="claude", component="model")

    gauges = _section(registry, "gauges")
    assert gauges["provider_health{component=model,provider=claude}"] == 0.0


def test_label_values_are_bounded() -> None:
    """An unbounded label set turns a metrics store into a log store."""
    registry = MetricsRegistry()
    registry.increment("x", path="y" * 500)

    key = next(iter(_section(registry, "counters")))
    assert len(key) < 200


def test_buckets_span_instant_to_broken() -> None:
    assert LATENCY_BUCKETS_MS[0] <= 100
    assert LATENCY_BUCKETS_MS[-1] >= 10_000


def test_a_histogram_reports_an_average() -> None:
    registry = MetricsRegistry()
    registry.observe("m", 100)
    registry.observe("m", 300)

    assert _section(registry, "latency")["m"]["average_ms"] == 200.0


def test_the_snapshot_carries_no_free_text() -> None:
    """Labels are the classic way private data leaks into observability."""
    registry = MetricsRegistry()
    registry.increment("tool_invocations", tool_id="memory.save", outcome="SUCCESS")

    serialised = json.dumps(registry.snapshot())
    assert "memory.save" in serialised  # a bounded category, not user content
    assert len(serialised) < 500
