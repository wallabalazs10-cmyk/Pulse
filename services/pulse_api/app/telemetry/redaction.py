"""Log redaction.

TASK 23's acceptance criterion is that a request can be traced across the
Brain, model and tool layers **without logging secrets**. This module is what
makes that true rather than aspirational.

Two mechanisms, and the first matters more:

**Structured fields are allow-listed.** Only field names on
:data:`SAFE_FIELDS` are emitted. Anything else is dropped, so a well-meaning
``logger.info("saved", extra={"title": memory.title})`` cannot leak a user's
memory into a log file. A deny-list would need to anticipate every field anyone
will ever add; an allow-list only needs to know what is safe, which is a much
smaller and more stable set.

**Message strings are scrubbed.** Formatted messages are free text, so patterns
that look like credentials, tokens, card numbers or email addresses are replaced
before the record is written. This is the backstop, not the primary defence:
pattern matching cannot know that a sentence is a user's private thought.

The rule for anything added later: **if a field could contain something the user
said, typed or was told, it does not belong in a log.**
"""

from __future__ import annotations

import re
from typing import Any, Final

#: Field names permitted in structured log output.
#:
#: Every entry is an identifier, a category, a count or a duration -- something
#: that describes the *shape* of what happened rather than its content. None of
#: them can carry a user's words.
SAFE_FIELDS: Final[frozenset[str]] = frozenset(
    {
        # Correlation
        "request_id",
        "trace_id",
        "operation_id",
        "conversation_id",
        "memory_id",
        "device_id",
        "user_id",
        # What happened
        "event",
        "component",
        "outcome",
        "state",
        "failed_step",
        "reason",
        "error_code",
        "capability",
        "tool_id",
        "provider",
        "model_id",
        "strategy",
        "language",
        "category",
        "source_type",
        # How much and how long
        "duration_ms",
        "status_code",
        "count",
        "attempt",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "candidates_examined",
        "retryable",
        "method",
        "path",
    }
)

#: Patterns scrubbed from free-text messages.
#:
#: Ordered most specific first: a JWT would otherwise be partly matched by the
#: generic long-token rule and replaced piecemeal, leaving fragments behind.
_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    # JSON Web Tokens
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+"), "[redacted-jwt]"),
    # Provider credentials: sk-…, tvly-…, xi-…, and Bearer values
    (re.compile(r"\b(?:sk|tvly|xi|pk|rk)[-_][A-Za-z0-9_-]{8,}"), "[redacted-key]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE), "[redacted-key]"),
    # Payment card shaped digit runs
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[redacted-number]"),
    # Email addresses
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]{2,}\b"), "[redacted-email]"),
    # Anything explicitly named as a secret in a key=value fragment
    (
        re.compile(
            r"\b(?:password|passwd|secret|token|api[_-]?key|authorization)"
            r"\s*[:=]\s*\S+",
            re.IGNORECASE,
        ),
        "[redacted-secret]",
    ),
)

#: Replaces a value that is present but must not be shown.
REDACTED: Final = "[redacted]"

#: Longest message kept. A very long line is almost always accidentally
#: interpolated content, and truncating bounds the damage.
MAX_MESSAGE_LENGTH: Final = 2_000


def scrub(text: str) -> str:
    """Remove credential-shaped and identifying substrings from free text."""
    if not text:
        return text

    cleaned = text
    for pattern, replacement in _PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)

    if len(cleaned) > MAX_MESSAGE_LENGTH:
        cleaned = cleaned[:MAX_MESSAGE_LENGTH] + "…[truncated]"
    return cleaned


def safe_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Keep only allow-listed fields, with their values sanitised.

    Dropped silently rather than raising. A logging call is not a place to fail
    a request, and an exception here would turn an over-eager log line into an
    outage.
    """
    kept: dict[str, Any] = {}
    for name, value in fields.items():
        if name not in SAFE_FIELDS:
            continue
        kept[name] = _sanitise(value)
    return kept


def _sanitise(value: Any) -> Any:
    """Coerce a field value into something safe to serialise.

    Nested structures are *not* walked. An allow-listed field carrying a dict
    is almost certainly a mistake, and rendering its keys would be guessing at
    which of them are safe -- so it is replaced wholesale.
    """
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict | list | tuple | set):
        return REDACTED
    return scrub(str(value))


def dropped_fields(fields: dict[str, Any]) -> tuple[str, ...]:
    """Which field names were refused. Used by tests and by review."""
    return tuple(sorted(name for name in fields if name not in SAFE_FIELDS))


__all__ = [
    "MAX_MESSAGE_LENGTH",
    "REDACTED",
    "SAFE_FIELDS",
    "dropped_fields",
    "safe_fields",
    "scrub",
]
