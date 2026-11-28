"""Request correlation and latency middleware.

Binds a request id for the whole request, times it, counts errors, and returns
the id in a header so a user reporting a problem can quote something that
appears in the logs.

An inbound ``X-Request-Id`` is **accepted but not trusted as unique**: it is
useful for correlating with a caller's own logs, and it is bounded and scrubbed
before use so a header cannot inject content into a log line.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from uuid import uuid4

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.common.config import get_settings
from app.security.rate_limit import categorise, limiter
from app.telemetry.context import bind, release
from app.telemetry.logging import log_event
from app.telemetry.metrics import (
    REQUEST_COUNT,
    REQUEST_ERRORS,
    REQUEST_LATENCY,
    metrics,
)
from app.telemetry.redaction import scrub

logger = logging.getLogger("pulse-api")

REQUEST_ID_HEADER = "X-Request-Id"

#: Longest inbound request id accepted. Bounded because it reaches a log line.
MAX_INBOUND_ID_LENGTH = 64

#: Machine-readable code and the sentence a person sees while the beta is
#: paused. The client recognises the code and shows its own wording.
#:
#: Deliberately not the name of the environment variable (``BETA_PAUSED``): the
#: repository forbids any server-only variable name from appearing in client
#: sources, and the client has to know this code.
BETA_PAUSED_CODE = "SERVICE_PAUSED"
BETA_PAUSED_MESSAGE = "Pulse is paused for now. Please try again later."

#: Seconds suggested in ``Retry-After``. The switch is flipped by a restart, so
#: asking again within the minute would only find the same answer.
BETA_PAUSED_RETRY_SECONDS = 300

#: Paths that keep answering while the beta is paused, so the platform health
#: probe does not take the service down for being paused.
BETA_PAUSE_EXEMPT_PATHS = frozenset({"/health"})


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Correlates, times and counts every request."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = _inbound_id(request) or str(uuid4())
        tokens = bind(request_id=request_id)

        # The route template, not the resolved path: `/v1/memories/{memory_id}`
        # rather than a URL containing a real memory id. Logging the latter
        # would put identifiers in a field the allow-list cannot inspect.
        route = _route_template(request)

        if get_settings().beta_paused and request.url.path not in BETA_PAUSE_EXEMPT_PATHS:
            # Before the limiter and before any handler: a paused beta does no
            # work for the caller, not even a database round trip.
            log_event(
                logger,
                "request.beta_paused",
                level=logging.INFO,
                method=request.method,
                path=route,
            )
            metrics.increment("http_beta_paused", path=route)
            release(tokens)
            return JSONResponse(
                status_code=503,
                content={"error": BETA_PAUSED_CODE, "message": BETA_PAUSED_MESSAGE},
                headers={
                    "Retry-After": str(BETA_PAUSED_RETRY_SECONDS),
                    REQUEST_ID_HEADER: request_id,
                },
            )

        decision = limiter.check(_identity(request), categorise(route))
        if not decision.allowed:
            # Refused before the handler runs, so a rate-limited caller costs
            # nothing beyond the check itself -- which is the point.
            log_event(
                logger,
                "request.rate_limited",
                level=logging.WARNING,
                method=request.method,
                path=route,
            )
            metrics.increment("http_rate_limited", path=route)
            release(tokens)
            return JSONResponse(
                status_code=429,
                content={
                    "error": "RATE_LIMITED",
                    "message": "Too many requests. Try again shortly.",
                },
                headers={**decision.headers, REQUEST_ID_HEADER: request_id},
            )

        try:
            with metrics.timer(REQUEST_LATENCY, path=route, method=request.method):
                response = await call_next(request)
        except Exception:
            metrics.increment(REQUEST_ERRORS, path=route, method=request.method)
            log_event(
                logger,
                "request.failed",
                level=logging.ERROR,
                method=request.method,
                path=route,
            )
            release(tokens)
            raise

        metrics.increment(
            REQUEST_COUNT,
            path=route,
            method=request.method,
            status_code=str(response.status_code),
        )
        if response.status_code >= 500:
            metrics.increment(REQUEST_ERRORS, path=route, method=request.method)

        log_event(
            logger,
            "request.completed",
            method=request.method,
            path=route,
            status_code=response.status_code,
        )

        response.headers[REQUEST_ID_HEADER] = request_id
        release(tokens)
        return response


def _identity(request: Request) -> str:
    """Who to rate-limit.

    The authenticated subject when present, falling back to the client address.
    Per identity rather than per connection: an attacker chooses how many
    connections to open, so a per-connection limit limits nothing.

    The bearer token is hashed, never used raw -- it would otherwise become a
    dictionary key holding a live credential in memory.
    """
    authorization = request.headers.get("authorization", "")
    if authorization:
        import hashlib

        return "sub:" + hashlib.sha256(authorization.encode()).hexdigest()[:32]
    client = request.client
    return f"ip:{client.host}" if client else "ip:unknown"


def _inbound_id(request: Request) -> str | None:
    raw = request.headers.get(REQUEST_ID_HEADER)
    if not raw:
        return None
    return scrub(raw.strip()[:MAX_INBOUND_ID_LENGTH]) or None


def _route_template(request: Request) -> str:
    """The matched route pattern, falling back to the raw path.

    The fallback is only reached for unmatched routes -- a 404 -- where the path
    is by definition not one of ours and is scrubbed before use.
    """
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str) and path:
        return path
    return scrub(request.url.path)


__all__ = ["REQUEST_ID_HEADER", "RequestContextMiddleware"]
