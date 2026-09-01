"""Health endpoint.

This is the only functional endpoint in Task 01. It is intentionally
unauthenticated and exposes no user data, no configuration values and no
secrets — only the service identity and which environment it believes it is
running in.

Anything beyond this (sessions, conversations, memories, permissions, tools)
belongs to later tasks and must not be added here.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.common.config import SERVICE_NAME, SERVICE_VERSION, Settings, get_settings

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Minimal, non-sensitive service descriptor."""

    status: str
    service: str
    version: str
    environment: str


@router.get("/health", response_model=HealthResponse, summary="Service health")
async def health() -> HealthResponse:
    """Report that the service is running.

    Used by local development, CI smoke checks and the platform health probe.
    """
    settings: Settings = get_settings()
    return HealthResponse(
        status="ok",
        service=SERVICE_NAME,
        version=SERVICE_VERSION,
        environment=settings.app_env,
    )
