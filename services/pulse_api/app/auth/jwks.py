"""JWKS retrieval and caching.

Supabase signs access tokens with keys published at a JWKS endpoint. Verifying
a token means finding the key whose ``kid`` matches the token header, so the key
set has to be available locally and kept reasonably fresh.

Two failure modes this module is built around:

**Stale keys.** Supabase rotates signing keys. A cache that never refreshes
would start rejecting perfectly valid tokens, and the symptom -- everyone
logged out at once -- looks nothing like its cause.

**Refresh storms.** A cache that refetches on every unknown ``kid`` hands an
attacker a cheap amplifier: send tokens with random key ids and each one
becomes an outbound request. Refreshes are therefore rate limited, and an
unknown ``kid`` triggers at most one refetch per cooldown window.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
import jwt

from app.auth.errors import SigningKeyUnavailableError

logger = logging.getLogger("pulse-api")

#: Minimum gap between refreshes triggered by an unknown key id.
UNKNOWN_KID_COOLDOWN_SECONDS = 60.0

#: How long to wait for the JWKS endpoint before giving up.
FETCH_TIMEOUT_SECONDS = 5.0


class JwksCache:
    """Caches the JWKS and resolves a signing key by ``kid``.

    Safe for concurrent use: a single lock ensures that a burst of requests
    arriving after expiry produces one fetch rather than one per request.
    """

    __slots__ = (
        "_client",
        "_fetched_at",
        "_keys",
        "_last_refresh_attempt",
        "_lock",
        "_ttl",
        "_url",
    )

    def __init__(
        self,
        jwks_url: str,
        *,
        ttl_seconds: int = 600,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = jwks_url
        self._ttl = float(ttl_seconds)
        self._client = client
        self._keys: dict[str, Any] = {}
        self._fetched_at: float = 0.0
        self._last_refresh_attempt: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def is_configured(self) -> bool:
        return bool(self._url)

    async def get_signing_key(self, kid: str | None) -> Any:
        """Return the signing key for ``kid``.

        Refetches when the cache is empty or expired, and once more -- subject
        to the cooldown -- when the key id is unknown, which is what a rotation
        looks like from here.
        """
        if not self._url:
            raise SigningKeyUnavailableError("SUPABASE_JWT_JWKS_URL is not configured.")
        if kid is None:
            raise SigningKeyUnavailableError("Token header carries no key id.")

        if self._is_expired():
            await self._refresh()

        key = self._keys.get(kid)
        if key is not None:
            return key

        # Unknown kid: plausibly a rotation, so try once more if the cooldown
        # has elapsed. Without the cooldown this branch is a request amplifier.
        if time.monotonic() - self._last_refresh_attempt >= UNKNOWN_KID_COOLDOWN_SECONDS:
            await self._refresh()
            key = self._keys.get(kid)
            if key is not None:
                return key

        raise SigningKeyUnavailableError("No signing key matches the token's key id.")

    def _is_expired(self) -> bool:
        return not self._keys or (time.monotonic() - self._fetched_at) >= self._ttl

    async def _refresh(self) -> None:
        async with self._lock:
            # Another coroutine may have refreshed while this one waited.
            if self._keys and not self._is_expired():
                return
            self._last_refresh_attempt = time.monotonic()
            document = await self._fetch()
            self._keys = _parse_jwks(document)
            self._fetched_at = time.monotonic()

    async def _fetch(self) -> dict[str, Any]:
        try:
            if self._client is not None:
                response = await self._client.get(self._url, timeout=FETCH_TIMEOUT_SECONDS)
            else:
                async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_SECONDS) as client:
                    response = await client.get(self._url)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            # The URL may embed a project ref; the message must not carry it.
            raise SigningKeyUnavailableError(
                "Could not retrieve the signing keys from the identity provider."
            ) from exc

        if not isinstance(payload, dict):
            raise SigningKeyUnavailableError("Signing key document is malformed.")
        return payload


def _parse_jwks(document: dict[str, Any]) -> dict[str, Any]:
    """Turn a JWKS document into ``{kid: key}``.

    Keys that fail to parse are skipped rather than failing the whole set: one
    unsupported algorithm in the document must not lock every user out.
    """
    keys: dict[str, Any] = {}
    for entry in document.get("keys", []):
        if not isinstance(entry, dict):
            continue
        kid = entry.get("kid")
        if not isinstance(kid, str):
            continue
        try:
            keys[kid] = jwt.PyJWK(entry).key
        except Exception:
            # One malformed entry must not take the whole key set down; the
            # kid is a public identifier, the key material is never logged.
            logger.warning("jwks: skipping unusable key entry kid=%s", kid)
            continue
    if not keys:
        raise SigningKeyUnavailableError("Signing key document contains no usable keys.")
    return keys


__all__ = ["UNKNOWN_KID_COOLDOWN_SECONDS", "JwksCache"]
