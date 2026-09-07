"""Access token verification tests (TASK 04).

No network and no database. An RSA key pair is generated in-process, a JWKS
document is built from it, and tokens are signed locally -- so these exercise
the real verifier against real signatures.

The forgeries matter as much as the happy path: `alg: none`, an HMAC token
signed with the public key, a token from another issuer, and an expired one are
each a way in if the verifier is sloppy.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.auth.errors import InvalidCredentialsError, SigningKeyUnavailableError
from app.auth.jwks import JwksCache
from app.auth.tokens import AccessTokenVerifier, extract_bearer_token
from app.common.config import Settings

ISSUER = "https://project-ref.supabase.co/auth/v1"
AUDIENCE = "authenticated"
KID = "test-key-1"


@pytest.fixture(scope="module")
def key_pair() -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    """A signing key and the JWKS document that publishes its public half."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    jwk.update({"kid": KID, "use": "sig", "alg": "RS256"})
    return private_key, {"keys": [jwk]}


class StubJwks(JwksCache):
    """JWKS cache backed by an in-memory document instead of HTTP."""

    def __init__(self, document: dict[str, Any]) -> None:
        super().__init__("https://stub.invalid/jwks", ttl_seconds=600)
        self._document = document
        self.fetch_count = 0

    async def _fetch(self) -> dict[str, Any]:
        self.fetch_count += 1
        return self._document


@pytest.fixture
def verifier(key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]) -> AccessTokenVerifier:
    _, jwks_document = key_pair
    settings = Settings(
        _env_file=None,
        supabase_jwt_jwks_url="https://stub.invalid/jwks",
        supabase_jwt_issuer=ISSUER,
        supabase_jwt_audience=AUDIENCE,
    )
    return AccessTokenVerifier(settings, jwks=StubJwks(jwks_document))


def make_token(
    private_key: rsa.RSAPrivateKey,
    *,
    subject: str | None = None,
    issuer: str | None = ISSUER,
    audience: str | None = AUDIENCE,
    expires_in: int = 3600,
    algorithm: str = "RS256",
    kid: str | None = KID,
    extra: dict[str, Any] | None = None,
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {"iat": now, "exp": now + expires_in}
    if subject is not None:
        claims["sub"] = subject
    if issuer is not None:
        claims["iss"] = issuer
    if audience is not None:
        claims["aud"] = audience
    if extra:
        claims.update(extra)
    headers = {"kid": kid} if kid else {}
    return jwt.encode(claims, private_key, algorithm=algorithm, headers=headers)


# ---------------------------------------------------------------------------
# Header parsing
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "header",
    [None, "", "token-without-scheme", "Basic abc123", "Bearer", "Bearer    "],
)
def test_malformed_authorization_headers_are_rejected(header: str | None) -> None:
    with pytest.raises(InvalidCredentialsError):
        extract_bearer_token(header)


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_bearer_scheme_is_case_insensitive(scheme: str) -> None:
    assert extract_bearer_token(f"{scheme} abc.def.ghi") == "abc.def.ghi"


# ---------------------------------------------------------------------------
# Valid tokens
# ---------------------------------------------------------------------------
async def test_valid_token_yields_the_identity(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    private_key, _ = key_pair
    user_id = uuid4()
    token = make_token(private_key, subject=str(user_id))

    identity = await verifier.verify(token)

    assert identity.user_id == user_id
    assert identity.expires_at is not None


async def test_session_id_is_captured_when_present(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    private_key, _ = key_pair
    token = make_token(
        private_key, subject=str(uuid4()), extra={"session_id": "sess-123"}
    )

    identity = await verifier.verify(token)

    assert identity.session_id == "sess-123"


async def test_identity_repr_hides_the_session(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    """Identities end up in logs and tracebacks; the session must not."""
    private_key, _ = key_pair
    token = make_token(
        private_key, subject=str(uuid4()), extra={"session_id": "sess-secret"}
    )

    identity = await verifier.verify(token)

    assert "sess-secret" not in repr(identity)


# ---------------------------------------------------------------------------
# Rejections
# ---------------------------------------------------------------------------
async def test_expired_token_is_rejected(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    private_key, _ = key_pair
    token = make_token(private_key, subject=str(uuid4()), expires_in=-3600)

    with pytest.raises(InvalidCredentialsError):
        await verifier.verify(token)


async def test_token_from_another_issuer_is_rejected(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    """A validly-signed token from a different project must not be accepted."""
    private_key, _ = key_pair
    token = make_token(
        private_key,
        subject=str(uuid4()),
        issuer="https://someone-elses-project.supabase.co/auth/v1",
    )

    with pytest.raises(InvalidCredentialsError):
        await verifier.verify(token)


async def test_wrong_audience_is_rejected(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    private_key, _ = key_pair
    token = make_token(private_key, subject=str(uuid4()), audience="anon")

    with pytest.raises(InvalidCredentialsError):
        await verifier.verify(token)


async def test_token_signed_by_an_unknown_key_is_rejected(
    verifier: AccessTokenVerifier,
) -> None:
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = make_token(other_key, subject=str(uuid4()))

    with pytest.raises((InvalidCredentialsError, SigningKeyUnavailableError)):
        await verifier.verify(token)


async def test_unsigned_token_is_rejected(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    """The `alg: none` forgery."""
    del key_pair
    now = int(time.time())
    token = jwt.encode(
        {"sub": str(uuid4()), "iss": ISSUER, "aud": AUDIENCE, "exp": now + 3600},
        key="",
        algorithm="none",
        headers={"kid": KID},
    )

    with pytest.raises(InvalidCredentialsError):
        await verifier.verify(token)


async def test_hmac_token_signed_with_the_public_key_is_rejected(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    """The algorithm-confusion forgery.

    An attacker who knows the public key signs an HS256 token with it. A
    verifier that trusts the header's `alg` treats the public key as an HMAC
    secret and accepts. The algorithm allow-list is what prevents this.
    """
    private_key, _ = key_pair
    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    now = int(time.time())

    # Forged by hand rather than with `jwt.encode`. PyJWT >= 2.10 refuses to
    # *create* an HS256 token from an asymmetric key, raising InvalidKeyError
    # during setup -- so the test failed before reaching the verifier and proved
    # nothing about Pulse. A real attacker is under no such constraint, so the
    # token is assembled directly to present the verifier with exactly what it
    # would receive in the wild.
    def b64(raw: bytes) -> bytes:
        return base64.urlsafe_b64encode(raw).rstrip(b"=")

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": KID}).encode())
    payload = b64(
        json.dumps(
            {"sub": str(uuid4()), "iss": ISSUER, "aud": AUDIENCE, "exp": now + 3600}
        ).encode()
    )
    signing_input = header + b"." + payload
    signature = b64(
        hmac.new(public_pem.encode(), signing_input, hashlib.sha256).digest()
    )
    token = (signing_input + b"." + signature).decode()

    with pytest.raises(InvalidCredentialsError):
        await verifier.verify(token)


async def test_token_without_subject_is_rejected(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    private_key, _ = key_pair
    token = make_token(private_key, subject=None)

    with pytest.raises(InvalidCredentialsError):
        await verifier.verify(token)


async def test_non_uuid_subject_is_rejected(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    """The subject becomes the ownership identity in every RLS policy."""
    private_key, _ = key_pair
    token = make_token(private_key, subject="not-a-uuid")

    with pytest.raises(InvalidCredentialsError):
        await verifier.verify(token)


async def test_token_without_key_id_is_rejected(
    verifier: AccessTokenVerifier, key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]]
) -> None:
    private_key, _ = key_pair
    token = make_token(private_key, subject=str(uuid4()), kid=None)

    with pytest.raises((InvalidCredentialsError, SigningKeyUnavailableError)):
        await verifier.verify(token)


@pytest.mark.parametrize("garbage", ["", "abc", "a.b", "a.b.c", "...", "Bearer"])
async def test_garbage_is_rejected(
    verifier: AccessTokenVerifier, garbage: str
) -> None:
    with pytest.raises((InvalidCredentialsError, SigningKeyUnavailableError)):
        await verifier.verify(garbage)


# ---------------------------------------------------------------------------
# JWKS cache behaviour
# ---------------------------------------------------------------------------
async def test_keys_are_fetched_once_and_reused(
    key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]],
) -> None:
    private_key, document = key_pair
    cache = StubJwks(document)
    settings = Settings(
        _env_file=None,
        supabase_jwt_jwks_url="https://stub.invalid/jwks",
        supabase_jwt_issuer=ISSUER,
        supabase_jwt_audience=AUDIENCE,
    )
    verifier = AccessTokenVerifier(settings, jwks=cache)

    for _ in range(3):
        await verifier.verify(make_token(private_key, subject=str(uuid4())))

    assert cache.fetch_count == 1


async def test_unknown_key_id_does_not_refetch_repeatedly(
    key_pair: tuple[rsa.RSAPrivateKey, dict[str, Any]],
) -> None:
    """Random key ids must not become an outbound-request amplifier."""
    _, document = key_pair
    cache = StubJwks(document)

    await cache.get_signing_key(KID)
    baseline = cache.fetch_count

    for _ in range(5):
        with pytest.raises(SigningKeyUnavailableError):
            await cache.get_signing_key("unknown-kid")

    # One refresh attempt at most, then the cooldown suppresses the rest.
    assert cache.fetch_count - baseline <= 1


async def test_unconfigured_jwks_reports_unavailable_not_invalid() -> None:
    """A missing configuration is our fault, not the caller's credential."""
    cache = JwksCache("", ttl_seconds=600)

    assert cache.is_configured is False
    with pytest.raises(SigningKeyUnavailableError):
        await cache.get_signing_key(KID)


async def test_empty_key_document_is_reported_as_unavailable() -> None:
    class EmptyJwks(StubJwks):
        async def _fetch(self) -> dict[str, Any]:
            self.fetch_count += 1
            return {"keys": []}

    cache = EmptyJwks({"keys": []})

    with pytest.raises(SigningKeyUnavailableError):
        await cache.get_signing_key(KID)
