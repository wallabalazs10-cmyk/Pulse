"""Shared FastAPI dependencies.

The single place a request acquires an identity and database access, so the two
rules that matter are enforced in one reviewable location instead of being
repeated across routes:

1. user data is only reachable through an authenticated session;
2. the identity comes from a verified token, never from the request body.

The chain:

    Authorization: Bearer <token>
        -> get_verified_identity      signature, expiry, issuer, audience
        -> get_current_user_id        the ownership identity
        -> get_authenticated_session  transaction + JWT claim + authenticated role
        -> row level security

``get_registered_device`` is separate and opt-in: routes that must respect
device revocation before the access token expires depend on it as well.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status

from app.auth.devices import DeviceRegistry
from app.auth.errors import (
    DeviceNotRegisteredError,
    InvalidCredentialsError,
    SigningKeyUnavailableError,
)
from app.auth.tokens import AccessTokenVerifier, VerifiedIdentity, extract_bearer_token
from app.common.config import Settings, get_settings
from app.common.database import AuthenticatedSession, Database
from app.conversation.service import ConversationService
from app.embedding_gateway.gateway import EmbeddingGateway
from app.knowledge.gateway import KnowledgeGateway
from app.model_gateway.gateway import ModelGateway
from app.usage.limits import (
    DAILY_LIMIT_CODE,
    DAILY_LIMIT_MESSAGE,
    UsageKind,
    UsageLimiter,
)

#: Header carrying the device registered by POST /v1/auth/session.
DEVICE_HEADER = "X-Pulse-Device-Id"

_UNAUTHENTICATED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated.",
    headers={"WWW-Authenticate": "Bearer"},
)

_IDENTITY_UNAVAILABLE = HTTPException(
    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    detail="Authentication is temporarily unavailable.",
)


def get_database(request: Request) -> Database:
    """Return the application-wide connection pool."""
    database: Database | None = getattr(request.app.state, "database", None)
    if database is None:
        raise RuntimeError("Database is not initialised. It is created during application startup.")
    return database


def get_usage_limiter(request: Request) -> UsageLimiter:
    """The daily allowance, over whatever database the application has.

    Not ``get_database``: that raises when there is no pool, and a missing pool
    must mean "no allowance to count against", not a failed request. The limiter
    lets a request through when it cannot count.
    """
    return UsageLimiter(getattr(request.app.state, "database", None), get_settings())


def require_usage(kind: UsageKind) -> Callable[..., Awaitable[None]]:
    """A route dependency that spends one action of the caller's day.

    Refuses with 429 ``DAILY_LIMIT_REACHED`` and a ``Retry-After`` to the next
    UTC midnight once the day's allowance is used up. It runs before the handler,
    so a refused request does none of the work.
    """

    async def dependency(
        user_id: Annotated[UUID, Depends(get_current_user_id)],
        limiter: Annotated[UsageLimiter, Depends(get_usage_limiter)],
    ) -> None:
        decision = await limiter.consume(user_id, kind)
        if not decision.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "error": DAILY_LIMIT_CODE,
                    "message": DAILY_LIMIT_MESSAGE,
                    "kind": kind.value,
                },
                headers={"Retry-After": str(decision.retry_after_seconds)},
            )

    return dependency


def get_model_gateway(request: Request) -> ModelGateway:
    """Return the process-wide model gateway.

    Shared so the circuit breaker observes every call. A per-request gateway
    would reset its health on each request and never open.
    """
    gateway: ModelGateway | None = getattr(request.app.state, "model_gateway", None)
    if gateway is None:
        raise RuntimeError(
            "Model gateway is not initialised. It is created during application startup."
        )
    return gateway


def get_conversation_service(request: Request) -> ConversationService:
    """Return the conversation service.

    Built per request rather than held on app state: it is a thin coordinator
    over the database and the gateways, all of which are process-wide, so there
    is no shared state worth caching and no risk of one request's history
    window leaking into another.

    The embedding gateway is passed so the Brain can recall memories on a
    ``MEMORY_RETRIEVAL`` turn. It is the same process-wide instance the memory
    routes use, so recall and indexing share one circuit breaker.

    The knowledge gateway is passed for the same reason and on the same terms:
    the Brain looks information up on an ``INFORMATION`` turn, and sharing the
    process-wide instance keeps one circuit breaker across every search instead
    of a fresh, always-healthy one per request.
    """
    return ConversationService(
        get_database(request),
        get_model_gateway(request),
        get_embedding_gateway(request),
        get_knowledge_gateway(request),
        calendar_queries=getattr(request.app.state, "calendar_queries", None),
    )


def get_embedding_gateway(request: Request) -> EmbeddingGateway:
    """Return the process-wide embedding gateway.

    Shared so the circuit breaker observes every call; a per-request gateway
    would reset its health each time and never open.
    """
    gateway: EmbeddingGateway | None = getattr(request.app.state, "embedding_gateway", None)
    if gateway is None:
        raise RuntimeError("Embedding gateway is not initialised. It is created during startup.")
    return gateway


def get_settings_dependency() -> Settings:
    """Expose configuration to routes.

    Named to avoid shadowing ``get_settings`` itself, which is cached and used
    everywhere else.
    """
    return get_settings()


def get_knowledge_gateway(request: Request) -> KnowledgeGateway:
    """Return the process-wide knowledge gateway."""
    gateway: KnowledgeGateway | None = getattr(request.app.state, "knowledge_gateway", None)
    if gateway is None:
        raise RuntimeError("Knowledge gateway is not initialised. It is created during startup.")
    return gateway


def get_token_verifier(request: Request) -> AccessTokenVerifier:
    """Return the shared token verifier, which owns the JWKS cache."""
    verifier: AccessTokenVerifier | None = getattr(request.app.state, "verifier", None)
    if verifier is None:
        raise RuntimeError(
            "Token verifier is not initialised. It is created during application startup."
        )
    return verifier


async def get_verified_identity(
    authorization: Annotated[str | None, Header()] = None,
    verifier: AccessTokenVerifier = Depends(get_token_verifier),
) -> VerifiedIdentity:
    """Verify the bearer token and return the caller.

    Every rejection reason produces the same 401 so the response cannot be used
    to probe which claim failed. An unreachable key set is a 503 instead: the
    credential may be fine and the fault is ours, and reporting that as 401
    would send every user to a login screen that cannot help them.
    """
    try:
        token = extract_bearer_token(authorization)
        return await verifier.verify(token)
    except SigningKeyUnavailableError:
        raise _IDENTITY_UNAVAILABLE from None
    except InvalidCredentialsError:
        raise _UNAUTHENTICATED from None


async def get_current_user_id(
    identity: VerifiedIdentity = Depends(get_verified_identity),
) -> UUID:
    """The authenticated caller's ownership identity."""
    return identity.user_id


async def get_authenticated_session(
    database: Database = Depends(get_database),
    user_id: UUID = Depends(get_current_user_id),
) -> AsyncIterator[AuthenticatedSession]:
    """Yield a database session scoped to the authenticated caller.

    Every repository that touches user data depends on this. Nothing else in
    the request path is given a raw connection or the pool.
    """
    async with database.authenticated_session(user_id) as session:
        yield session


async def get_registered_device(
    session: AuthenticatedSession = Depends(get_authenticated_session),
    x_pulse_device_id: Annotated[UUID | None, Header()] = None,
) -> UUID:
    """Require a device that is still registered to the caller.

    A Supabase access token is a bearer credential and stays valid until it
    expires, so deleting a device record alone would not lock it out
    immediately. Routes that depend on this refuse a revoked device on the very
    next request.
    """
    if x_pulse_device_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"{DEVICE_HEADER} header is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        await DeviceRegistry(session).ensure_device_registered(x_pulse_device_id)
    except DeviceNotRegisteredError:
        raise _UNAUTHENTICATED from None
    return x_pulse_device_id


__all__ = [
    "DEVICE_HEADER",
    "get_authenticated_session",
    "get_conversation_service",
    "get_current_user_id",
    "get_database",
    "get_embedding_gateway",
    "get_knowledge_gateway",
    "get_model_gateway",
    "get_registered_device",
    "get_settings_dependency",
    "get_token_verifier",
    "get_verified_identity",
]
