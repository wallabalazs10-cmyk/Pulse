"""Access token verification.

Turns a bearer token into a :class:`VerifiedIdentity`, or refuses. Nothing else
in Pulse is allowed to decide who the caller is.

What is checked, and why each one matters:

* **Signature**, against a key from the provider's JWKS. Without it every other
  claim is attacker-supplied.
* **Algorithm allow-list.** Only the asymmetric algorithms Supabase uses are
  accepted. ``alg: none`` and an HMAC algorithm confused with an RSA public key
  are the two classic forgeries, and an explicit list closes both.
* **Expiry**, with a small clock-skew allowance.
* **Issuer**, when configured. This is what stops a validly-signed token from
  *another* Supabase project being accepted here.
* **Audience**, when configured.
* **Subject**, which must parse as a UUID, because it becomes the ownership
  identity every row level security policy compares against.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

import jwt

from app.auth.errors import InvalidCredentialsError, SigningKeyUnavailableError
from app.auth.jwks import JwksCache
from app.common.config import Settings

if TYPE_CHECKING:
    from jwt.types import Options

#: Asymmetric algorithms only. An allow-list is the defence against both the
#: `alg: none` forgery and the HMAC-signed-with-the-public-key confusion.
ALLOWED_ALGORITHMS: Final = ("RS256", "ES256", "RS512", "ES512")

_BEARER_PREFIX: Final = "bearer "


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    """A caller whose token has been verified.

    Construction implies verification: there is no code path that produces one
    of these from an unchecked token.
    """

    user_id: UUID
    session_id: str | None
    issued_at: datetime | None
    expires_at: datetime | None

    def __repr__(self) -> str:
        # Keeps the session id out of logs and tracebacks.
        return f"VerifiedIdentity(user_id={self.user_id!s})"


def extract_bearer_token(header_value: str | None) -> str:
    """Pull the token out of an ``Authorization`` header.

    Raises :class:`InvalidCredentialsError` for a missing header, a non-Bearer
    scheme or an empty token, so a malformed header never reaches the verifier.
    """
    if not header_value:
        raise InvalidCredentialsError("Authorization header is missing.")
    if not header_value.lower().startswith(_BEARER_PREFIX):
        raise InvalidCredentialsError("Authorization header must use the Bearer scheme.")
    token = header_value[len(_BEARER_PREFIX) :].strip()
    if not token:
        raise InvalidCredentialsError("Bearer token is empty.")
    return token


class AccessTokenVerifier:
    """Verifies Supabase-issued access tokens."""

    __slots__ = ("_audience", "_issuer", "_jwks", "_leeway")

    def __init__(self, settings: Settings, *, jwks: JwksCache | None = None) -> None:
        self._jwks = jwks or JwksCache(
            settings.supabase_jwt_jwks_url,
            ttl_seconds=settings.jwks_cache_ttl_seconds,
        )
        self._issuer = settings.supabase_jwt_issuer or None
        self._audience = settings.supabase_jwt_audience or None
        self._leeway = float(settings.jwt_leeway_seconds)

    @property
    def is_configured(self) -> bool:
        return self._jwks.is_configured

    async def verify(self, token: str) -> VerifiedIdentity:
        """Verify ``token`` and return the caller's identity.

        Raises :class:`InvalidCredentialsError` for anything wrong with the
        token, and :class:`SigningKeyUnavailableError` when the keys cannot be
        obtained -- a distinction that matters because the second is our fault,
        not the caller's.
        """
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise InvalidCredentialsError("Token header is malformed.") from exc

        # Read the kid without trusting anything else in the header.
        key = await self._jwks.get_signing_key(header.get("kid"))

        options: Options = {
            "require": ["exp", "sub"],
            "verify_signature": True,
            "verify_exp": True,
            "verify_aud": self._audience is not None,
            "verify_iss": self._issuer is not None,
        }

        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key,
                algorithms=list(ALLOWED_ALGORITHMS),
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options=options,
            )
        except SigningKeyUnavailableError:
            raise
        except jwt.PyJWTError as exc:
            # One error for every rejection reason: expiry, bad signature,
            # wrong issuer and wrong audience are indistinguishable to the
            # caller, so the response cannot be used to probe.
            raise InvalidCredentialsError("Token is not valid.") from exc

        return _identity_from_claims(claims)


def _identity_from_claims(claims: dict[str, Any]) -> VerifiedIdentity:
    subject = claims.get("sub")
    if not isinstance(subject, str):
        raise InvalidCredentialsError("Token subject is missing.")
    try:
        user_id = UUID(subject)
    except ValueError as exc:
        # Supabase subjects are UUIDs, and the value becomes the ownership
        # identity in every RLS policy. Anything else is rejected here rather
        # than failing later as a database type error.
        raise InvalidCredentialsError("Token subject is not a valid identity.") from exc

    session_id = claims.get("session_id")
    return VerifiedIdentity(
        user_id=user_id,
        session_id=session_id if isinstance(session_id, str) else None,
        issued_at=_timestamp(claims.get("iat")),
        expires_at=_timestamp(claims.get("exp")),
    )


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, int | float):
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


__all__ = [
    "ALLOWED_ALGORITHMS",
    "AccessTokenVerifier",
    "VerifiedIdentity",
    "extract_bearer_token",
]
