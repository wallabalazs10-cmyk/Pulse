"""Pulse API entrypoint.

The Pulse backend is a modular monolith (Repository Blueprint §6.1). Domain
modules live side by side under ``app/`` with explicit boundaries, and are wired
together here.

    TASK 01  health route
    TASK 02  configuration validation at startup
    TASK 03  database pool lifecycle
    TASK 04  token verifier lifecycle and authentication routes
    TASK 05  permission center routes
    TASK 06  brain skeleton (no routes yet: conversation is TASK 08)
    TASK 07  model gateway lifecycle
    TASK 08  conversation routes and the active stream registry
    TASK 09  voice session lifecycle
    TASK 10  ElevenLabs speech providers
    TASK 11  embedding gateway lifecycle and memory schema
    TASK 12  memory routes

Each later task registers its own router.

Run locally:

    uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.middleware import RequestContextMiddleware
from app.api.routes import (
    auth,
    conversations,
    documents,
    health,
    language,
    memories,
    permissions,
    privacy,
    tools,
    voice,
)
from app.auth.tokens import AccessTokenVerifier
from app.common.config import SERVICE_NAME, SERVICE_VERSION, ConfigurationError, get_settings
from app.common.database import Database, DatabaseNotConfiguredError
from app.common.env_registry import missing_required
from app.conversation.calendar_read import CalendarQueryRegistry
from app.conversation.streams import StreamRegistry
from app.embedding_gateway.gateway import build_embedding_gateway
from app.knowledge.gateway import build_knowledge_gateway
from app.memory.indexing import wait_for_background_indexing
from app.model_gateway.gateway import build_gateway
from app.telemetry.logging import configure_logging
from app.telemetry.metrics import record_provider_health
from app.voice.factory import build_stt_provider, build_tts_provider, voice_status

configure_logging(SERVICE_NAME)
logger = logging.getLogger(SERVICE_NAME)

#: How long shutdown waits for in-flight post-commit indexing.
INDEXING_SHUTDOWN_GRACE_SECONDS = 10.0


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open the database pool on startup and close it on shutdown.

    The pool is optional while the schema is still being built out: a
    development checkout with no ``DATABASE_URL`` starts normally and serves
    ``/health``. That keeps a fresh clone runnable with no credentials, which
    is a TASK 01 guarantee this task must not break.

    In staging and production ``DATABASE_URL`` is required configuration, so a
    missing pool there is already caught by configuration validation before
    this runs.
    """
    settings = get_settings()

    # Fail fast on a deployment missing what it needs. The registry described
    # these requirements from TASK 02 onward and nothing enforced them, so a
    # staging deploy without ANTHROPIC_API_KEY started cleanly and failed on the
    # first user turn -- the worst moment to find out.
    import os

    absent = missing_required(settings.app_env, dict(os.environ))
    if absent:
        raise RuntimeError(
            f"Missing required configuration for {settings.app_env}: {', '.join(absent)}"
        )
    database = Database(settings)

    try:
        await database.connect(
            min_size=settings.db_pool_min_size,
            max_size=settings.db_pool_max_size,
        )
        logger.info("Database pool opened")
    except DatabaseNotConfiguredError:
        logger.warning(
            "DATABASE_URL is not configured; starting without a database pool. "
            "Routes that require user data will fail until it is set."
        )

    # One verifier for the process, so the JWKS cache is shared rather than
    # refetched per request.
    verifier = AccessTokenVerifier(settings)
    if not verifier.is_configured:
        logger.warning(
            "SUPABASE_JWT_JWKS_URL is not configured; authenticated routes will "
            "return 503 until it is set."
        )

    # One gateway per process so the circuit breaker sees every call. Building
    # it never reaches the network: an unconfigured provider simply reports
    # NOT_CONFIGURED when used.
    model_gateway = build_gateway(settings)
    status = model_gateway.status()
    if not status.usable:
        logger.warning(
            "Model gateway is not usable: %s",
            status.unavailability.reason.value if status.unavailability else "unknown",
        )

    app.state.database = database
    app.state.verifier = verifier
    # Embeddings. Built here so the circuit breaker sees every call; building
    # it never reaches the network.
    embedding_gateway = build_embedding_gateway(settings)
    embedding_status = embedding_gateway.status()
    if not embedding_status.usable:
        logger.warning(
            "Embedding gateway is not usable: %s",
            embedding_status.unavailability.reason.value
            if embedding_status.unavailability
            else "unknown",
        )

    app.state.model_gateway = model_gateway
    app.state.embedding_gateway = embedding_gateway

    # Live information. Building it never reaches the network; an unconfigured
    # provider reports NOT_CONFIGURED when used.
    knowledge_gateway = build_knowledge_gateway(settings)
    app.state.knowledge_gateway = knowledge_gateway
    knowledge_status = knowledge_gateway.status()
    logger.info("Knowledge gateway ready", extra={"component": "knowledge"})
    sources = knowledge_status.get("sources")
    record_provider_health(
        provider=str(sources[0]) if isinstance(sources, list) and sources else "none",
        healthy=bool(knowledge_status.get("configured")),
        component="knowledge",
    )
    # Per process. A cancel arriving at another replica cannot find the
    # stream -- a known limit of the current single-instance deployment.
    app.state.stream_registry = StreamRegistry()
    # Calendar reads the phone has been asked for and has not yet answered.
    # Per process for the same reason, and held in memory only: it never holds
    # the calendar itself, just which question is waiting for which answer.
    app.state.calendar_queries = CalendarQueryRegistry()

    # Speech providers, chosen by configuration. An unconfigured provider
    # yields the null implementation, which raises rather than returning an
    # empty transcript or empty audio -- silence means the user said nothing,
    # and no audio means a wordless reply. Neither claim can honestly be made
    # about a provider that was never reached.
    try:
        app.state.stt_provider = build_stt_provider(settings)
        app.state.tts_provider = build_tts_provider(settings)
        voice = voice_status(settings)
    except ConfigurationError as exc:
        logger.critical("Startup aborted: %s", exc)
        raise
    stt_provider = str(voice.get("stt_provider", "none"))
    requested_stt = settings.voice_stt_provider.strip().lower()
    if requested_stt in ("", "none"):
        logger.info(
            "voice.stt: disabled by configuration (VOICE_STT_PROVIDER=none)",
            extra={"component": "voice"},
        )
    elif not voice.get("stt_configured"):
        # Loud on purpose. A transcriber that is configured by name but has no
        # credential must never look like a working one: voice will refuse with
        # NOT_CONFIGURED, and this line says why before the first request.
        logger.error(
            "voice.stt: VOICE_STT_PROVIDER=%r is not usable -- credential "
            "missing. Voice will refuse with NOT_CONFIGURED. Set "
            "VOICE_STT_API_KEY, or VOICE_STT_PROVIDER=none to run without voice.",
            settings.voice_stt_provider,
            extra={"component": "voice"},
        )
    elif stt_provider == "mock":
        logger.warning(
            "voice.stt: MOCK transcriber active -- transcripts are a fixed "
            "script, not recognised speech. Development and tests only.",
            extra={"component": "voice"},
        )
    logger.info(
        "Voice providers ready: stt=%s tts=%s",
        stt_provider,
        str(voice.get("tts_provider", "none")),
        extra={
            "component": "voice",
            "stt_provider": stt_provider,
            "tts_provider": str(voice.get("tts_provider", "none")),
        },
    )
    record_provider_health(
        provider=str(voice.get("stt_provider", "none")),
        healthy=bool(voice.get("stt_configured")),
        component="voice.stt",
    )
    record_provider_health(
        provider=str(voice.get("tts_provider", "none")),
        healthy=bool(voice.get("tts_configured")),
        component="voice.tts",
    )
    try:
        yield
    finally:
        # Let post-commit memory indexing finish before the pool goes away. A
        # task still running after the grace period is cancelled with the loop
        # and its memory stays pending -- the same state a provider outage
        # leaves it in, and the backlog drain picks it up.
        try:
            await asyncio.wait_for(
                wait_for_background_indexing(), timeout=INDEXING_SHUTDOWN_GRACE_SECONDS
            )
        except TimeoutError:
            logger.warning("Background memory indexing did not finish before shutdown")
        await database.disconnect()
        logger.info("Database pool closed")


def create_app() -> FastAPI:
    """Build the FastAPI application.

    Configuration is resolved here so an invalid environment fails at startup
    rather than on the first request. ``ConfigurationError`` messages contain
    variable names only -- never values -- so this is safe to surface in logs
    and in platform deployment output.
    """
    try:
        settings = get_settings()
    except ConfigurationError as exc:
        logger.critical("Startup aborted: %s", exc)
        raise

    logging.basicConfig(level=settings.log_level)
    logger.info("Configuration loaded: %s", settings.safe_summary())

    app = FastAPI(
        title="Pulse API",
        version=SERVICE_VERSION,
        summary="Pulse AI companion backend",
        # API docs are exposed in development only.
        docs_url="/docs" if settings.is_development else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.is_development else None,
        lifespan=lifespan,
    )

    app.add_middleware(RequestContextMiddleware)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(permissions.router)
    app.include_router(conversations.router)
    app.include_router(memories.router)
    app.include_router(language.router)
    app.include_router(tools.router)
    app.include_router(voice.router)
    app.include_router(documents.router)
    app.include_router(privacy.router)

    return app


app = create_app()

__all__ = ["SERVICE_NAME", "app", "create_app"]
