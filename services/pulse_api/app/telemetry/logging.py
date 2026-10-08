"""Structured logging.

One JSON object per line, with correlation ids attached automatically and every
field passed through :mod:`app.telemetry.redaction`.

**Redaction happens in the formatter, not at the call site.** A caller who
forgets to sanitise is the normal case, not the exception, so the last thing
before the write is where the guarantee has to live.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.telemetry.context import current
from app.telemetry.redaction import safe_fields, scrub

#: Attributes the logging module puts on every record. Not application fields,
#: and not worth re-emitting.
_STANDARD: frozenset[str] = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


class StructuredFormatter(logging.Formatter):
    """Renders a record as a single redacted JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "message": scrub(record.getMessage()),
            **current(),
        }

        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _STANDARD and not key.startswith("_")
        }
        payload.update(safe_fields(extras))

        if record.exc_info:
            # The type only. A traceback carries file paths, local variable
            # reprs and occasionally the very content this module exists to
            # keep out of logs.
            exc_type = record.exc_info[0]
            payload["error_type"] = exc_type.__name__ if exc_type else "Exception"

        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(service_name: str, *, level: int = logging.INFO) -> None:
    """Install the structured formatter on the service logger.

    Replaces existing handlers rather than adding one, so a reload does not
    produce duplicate lines -- and so a plain-text handler installed elsewhere
    cannot quietly write unredacted output alongside this one.
    """
    handler = logging.StreamHandler()
    handler.setFormatter(StructuredFormatter())

    logger = logging.getLogger(service_name)
    logger.handlers = [handler]
    logger.setLevel(level)
    logger.propagate = False


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    **fields: Any,
) -> None:
    """Emit a structured event.

    The message is the event name alone. Anything variable belongs in a field,
    where the allow-list applies -- interpolating it into the message would put
    it in the one place only pattern matching protects.
    """
    logger.log(level, event, extra={"event": event, **fields})


__all__ = ["StructuredFormatter", "configure_logging", "log_event"]
