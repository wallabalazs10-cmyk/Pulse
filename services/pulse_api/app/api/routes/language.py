"""Language routes.

    GET  /v1/language            supported languages and the current preference
    PUT  /v1/language            set or clear the preference
    POST /v1/language/detect     identify the language of a piece of text

Ownership comes from the verified token; no request model carries a user id.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.dependencies import get_authenticated_session
from app.common.database import AuthenticatedSession
from app.language.detection import detect
from app.language.service import LanguageService, UnsupportedLanguageError

router = APIRouter(prefix="/v1/language", tags=["language"])


class LanguageEntry(BaseModel):
    code: str
    display_name: str
    endonym: str
    can_transcribe: bool
    can_speak: bool


class LanguageStateResponse(BaseModel):
    preferred: str | None
    fallback: str
    supported: list[LanguageEntry]


class SetPreferenceRequest(BaseModel):
    """``null`` clears the preference and returns to per-turn detection."""

    language: str | None = Field(default=None, max_length=35)


class DetectRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class DetectResponse(BaseModel):
    """``language`` is null when the evidence was too weak to claim one.

    That is a real answer, not a failure: a wrong detection overrides the
    user's stated preference, while no detection falls back to it.
    """

    language: str | None
    score: float | None
    reason: str | None


def _state(service: LanguageService, preferred: str | None) -> LanguageStateResponse:
    return LanguageStateResponse(
        preferred=preferred,
        fallback=service.fallback(),
        supported=[
            LanguageEntry(
                code=language.code,
                display_name=language.display_name,
                endonym=language.endonym,
                can_transcribe=language.stt_supported,
                can_speak=language.tts_supported,
            )
            for language in service.supported()
        ],
    )


@router.get("", response_model=LanguageStateResponse, summary="Language settings")
async def read_language(
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> LanguageStateResponse:
    service = LanguageService(session)
    return _state(service, await service.get_preference())


@router.put(
    "", response_model=LanguageStateResponse, summary="Set or clear the preference"
)
async def set_language(
    payload: SetPreferenceRequest,
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> LanguageStateResponse:
    service = LanguageService(session)
    try:
        preferred = await service.set_preference(payload.language)
    except UnsupportedLanguageError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from None
    return _state(service, preferred)


@router.post(
    "/detect", response_model=DetectResponse, summary="Identify a text's language"
)
async def detect_language(
    payload: DetectRequest,
    session: AuthenticatedSession = Depends(get_authenticated_session),
) -> DetectResponse:
    guess = detect(payload.text)
    if guess is None:
        return DetectResponse(language=None, score=None, reason=None)
    return DetectResponse(
        language=guess.code, score=guess.score, reason=guess.reason
    )


__all__ = ["router"]
