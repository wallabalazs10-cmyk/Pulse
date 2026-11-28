"""Environment variable registry.

A single declarative description of every environment variable Pulse uses,
across both the backend and the client. Names follow Repository & Implementation
Blueprint §20.

The registry is the source of truth for three things that would otherwise drift:

1. **Scope** — whether a variable is server-only or safe to ship to the client.
   Enforced by a test that scans the Flutter source tree.
2. **Secrecy** — whether a value must be masked in logs, errors and dumps.
3. **Required-by-environment** — which variables must be present for a given
   ``APP_ENV`` before the service is allowed to start.

Adding a variable means adding an entry here. Later tasks flip ``required_in``
as their features land; the ``owner_task`` field records which task owns each
variable so this stays auditable.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

AppEnv = Literal["development", "staging", "production"]

ALL_ENVIRONMENTS: frozenset[AppEnv] = frozenset({"development", "staging", "production"})
DEPLOYED_ENVIRONMENTS: frozenset[AppEnv] = frozenset({"staging", "production"})
PRODUCTION_ONLY: frozenset[AppEnv] = frozenset({"production"})
NOT_REQUIRED_YET: frozenset[AppEnv] = frozenset()


class Scope(StrEnum):
    """Where a variable is allowed to exist."""

    SERVER_ONLY = "server-only"
    """Backend process only. Must never appear in client source or build output."""

    CLIENT_SAFE = "client-safe"
    """Non-sensitive value the client may be built with."""


@dataclass(frozen=True, slots=True)
class EnvVar:
    """Description of one environment variable."""

    name: str
    scope: Scope
    secret: bool
    description: str
    required_in: frozenset[str]
    owner_task: str


# ---------------------------------------------------------------------------
# Registry
#
# `required_in` reflects what the code actually needs *today*. A variable that
# belongs to an unimplemented module is registered (so its scope and secrecy are
# enforced from now on) but not yet required.
# ---------------------------------------------------------------------------
REGISTRY: tuple[EnvVar, ...] = (
    # --- Runtime ---------------------------------------------------------
    EnvVar(
        name="APP_ENV",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Which environment the service is running as.",
        required_in=ALL_ENVIRONMENTS,
        owner_task="TASK 02",
    ),
    EnvVar(
        name="LOG_LEVEL",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Logging verbosity. DEBUG is rejected in production.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 02",
    ),
    EnvVar(
        name="PRODUCTION_PROJECT_REFS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Comma-separated Supabase project refs that belong to production. "
            "A non-production environment pointing at any of them fails to start."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 02",
    ),
    # --- Supabase / database (TASK 03) -----------------------------------
    EnvVar(
        name="SUPABASE_URL",
        scope=Scope.CLIENT_SAFE,
        secret=False,
        description=(
            "Supabase project URL. Needed by both sides: the server verifies "
            "tokens against this project, and the client signs in against it."
        ),
        required_in=DEPLOYED_ENVIRONMENTS,
        owner_task="TASK 03",
    ),
    EnvVar(
        name="SUPABASE_ANON_KEY",
        scope=Scope.CLIENT_SAFE,
        secret=False,
        description=(
            "Supabase anon key, used by the client to sign in. Client-safe by "
            "design: it identifies the project and grants nothing on its own. "
            "Authorization comes from the user's token, which every Pulse route "
            "re-verifies, and from row level security. Reclassified from "
            "server-only when sign-in was implemented -- the original note said "
            "the client never talks to Supabase, which stopped being true the "
            "moment it had to obtain a token. SUPABASE_SERVICE_ROLE_KEY remains "
            "server-only and secret; that is the one that bypasses RLS."
        ),
        required_in=DEPLOYED_ENVIRONMENTS,
        owner_task="TASK 03",
    ),
    EnvVar(
        name="SUPABASE_SERVICE_ROLE_KEY",
        scope=Scope.SERVER_ONLY,
        secret=True,
        description=(
            "Bypasses Row Level Security. Restricted to explicitly privileged "
            "server-side operations. Must never reach the client."
        ),
        required_in=PRODUCTION_ONLY,
        owner_task="TASK 03",
    ),
    EnvVar(
        name="DB_POOL_MIN_SIZE",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Minimum pooled database connections.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 03",
    ),
    EnvVar(
        name="DB_POOL_MAX_SIZE",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Maximum pooled database connections.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 03",
    ),
    EnvVar(
        name="TEST_DATABASE_URL",
        scope=Scope.SERVER_ONLY,
        secret=True,
        description=(
            "PostgreSQL DSN used by the row level security test suite. When "
            "unset those tests skip. Must never point at staging or production."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 03",
    ),
    EnvVar(
        name="SUPABASE_JWT_JWKS_URL",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="JWKS endpoint used to verify Supabase-issued JWTs.",
        required_in=PRODUCTION_ONLY,
        owner_task="TASK 04",
    ),
    EnvVar(
        name="SUPABASE_JWT_ISSUER",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Expected `iss` claim, normally https://<ref>.supabase.co/auth/v1. "
            "Rejecting an unexpected issuer is what stops a token minted by "
            "another project from being accepted."
        ),
        required_in=PRODUCTION_ONLY,
        owner_task="TASK 04",
    ),
    EnvVar(
        name="SUPABASE_JWT_AUDIENCE",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Expected `aud` claim. Supabase issues 'authenticated'.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 04",
    ),
    EnvVar(
        name="JWKS_CACHE_TTL_SECONDS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="How long a fetched JWKS is reused before refetching.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 04",
    ),
    EnvVar(
        name="JWT_LEEWAY_SECONDS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Clock-skew tolerance when validating exp and nbf.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 04",
    ),
    EnvVar(
        name="DATABASE_URL",
        scope=Scope.SERVER_ONLY,
        secret=True,
        description="PostgreSQL connection string. Contains a password.",
        required_in=PRODUCTION_ONLY,
        owner_task="TASK 03",
    ),
    # --- Model gateway (TASK 07-A) ---------------------------------------
    EnvVar(
        name="MODEL_PROVIDER_PRIMARY",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Primary LLM provider. Canonical value: claude.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07-A",
    ),
    EnvVar(
        name="MODEL_PROVIDER_SECONDARY",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Optional secondary LLM provider. Not used in the MVP.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07-A",
    ),
    EnvVar(
        name="ANTHROPIC_API_KEY",
        scope=Scope.SERVER_ONLY,
        secret=True,
        description="Claude API credential.",
        required_in=DEPLOYED_ENVIRONMENTS,
        owner_task="TASK 07-A",
    ),
    EnvVar(
        name="ANTHROPIC_WORKSPACE_ID",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Anthropic workspace id, only when ANTHROPIC_API_KEY is not already "
            "scoped to a workspace. Blank for a workspace-scoped key."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07-A",
    ),
    EnvVar(
        name="ANTHROPIC_MODEL",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Claude model identifier. Deliberately has no default: an invented "
            "model id would fail at the provider with a confusing error, so an "
            "unset value reports NOT_CONFIGURED instead."
        ),
        required_in=DEPLOYED_ENVIRONMENTS,
        owner_task="TASK 07",
    ),
    EnvVar(
        name="MODEL_TIMEOUT_SECONDS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Per-request timeout for model calls.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07",
    ),
    EnvVar(
        name="MODEL_MAX_TOKENS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Default output token ceiling.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07",
    ),
    EnvVar(
        name="MODEL_CIRCUIT_FAILURE_THRESHOLD",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Consecutive provider failures before the circuit opens.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07",
    ),
    EnvVar(
        name="MODEL_CIRCUIT_COOLDOWN_SECONDS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="How long the circuit stays open before probing.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07",
    ),
    # --- Embedding gateway (TASK 07-B) -----------------------------------
    EnvVar(
        name="EMBEDDING_PROVIDER",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Embedding provider. Canonical value: openai.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07-B",
    ),
    EnvVar(
        name="EMBEDDING_MODEL",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Canonical value: text-embedding-3-small.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07-B",
    ),
    EnvVar(
        name="EMBEDDING_DIMENSIONS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Vector width. Canonical value: 1536. Changing this requires "
            "re-embedding all memories and rebuilding the HNSW index."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 07-B",
    ),
    EnvVar(
        name="OPENAI_API_KEY",
        scope=Scope.SERVER_ONLY,
        secret=True,
        description="OpenAI credential, used for embeddings.",
        required_in=DEPLOYED_ENVIRONMENTS,
        owner_task="TASK 07-B",
    ),
    # --- Voice (TASK 10) --------------------------------------------------
    EnvVar(
        name="VOICE_STT_PROVIDER",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Speech-to-text provider. Canonical value: elevenlabs.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_STT_MODEL",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Canonical value: scribe_v2_realtime.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_STT_LANGUAGE_HINTS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Tell the recogniser which two languages an interpreter session "
            "expects. Default true; false turns the hint off."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_STT_API_KEY",
        scope=Scope.SERVER_ONLY,
        secret=True,
        description="STT credential.",
        required_in=DEPLOYED_ENVIRONMENTS,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_TTS_PROVIDER",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Text-to-speech provider. Canonical value: elevenlabs.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_TTS_MODEL",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Canonical value: eleven_flash_v2_5. Covers all 15 MVP languages; "
            "eleven_multilingual_v2 does not support Hungarian."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_TTS_API_KEY",
        scope=Scope.SERVER_ONLY,
        secret=True,
        description="TTS credential. Same ElevenLabs key as STT in the MVP.",
        required_in=DEPLOYED_ENVIRONMENTS,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_TTS_VOICE_ID",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Voice identifier for synthesis. No default: an invented id fails "
            "at the provider with a confusing error, so an unset one reports "
            "NOT_CONFIGURED and names the variable."
        ),
        required_in=DEPLOYED_ENVIRONMENTS,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_CONNECT_TIMEOUT_SECONDS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="How long to wait for a provider socket to open.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 10",
    ),
    EnvVar(
        name="VOICE_IDLE_TIMEOUT_SECONDS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="How long a provider socket may go silent before it is dropped.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 10",
    ),
    # --- Knowledge (TASK 16) ----------------------------------------------
    EnvVar(
        name="KNOWLEDGE_PROVIDER",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="General web search provider. Canonical value: tavily.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 16",
    ),
    EnvVar(
        name="KNOWLEDGE_API_KEY",
        scope=Scope.SERVER_ONLY,
        secret=True,
        description="Knowledge provider credential.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 16",
    ),
    EnvVar(
        name="EMBEDDING_TIMEOUT_SECONDS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Per-request timeout for embedding generation.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 11-A",
    ),
    EnvVar(
        name="KNOWLEDGE_TIMEOUT_SECONDS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Per-request timeout for live information lookups.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 16",
    ),
    # --- Telemetry (TASK 23) ----------------------------------------------
    EnvVar(
        name="OTEL_ENDPOINT",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="OpenTelemetry collector endpoint.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 23",
    ),
    # --- Feature flags ----------------------------------------------------
    EnvVar(
        name="FEATURE_VISION",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Vision is out of MVP scope. Must remain false.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 02",
    ),
    EnvVar(
        name="FEATURE_ACTIONS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description="Tool execution. Enabled from TASK 18.",
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 02",
    ),
    EnvVar(
        name="FEATURE_AUTO_MEMORY",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Automatic memory candidate detection. Built in TASK 14, shipped "
            "disabled by canonical decision."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="TASK 02",
    ),
    EnvVar(
        name="BETA_PAUSED",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Beta stop switch. When true every request except /health is "
            "refused with 503 SERVICE_PAUSED and voice sessions are closed. "
            "Defaults to false."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="BETA",
    ),
    EnvVar(
        name="USAGE_DAILY_TURNS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Messages and spoken utterances one person may use per UTC day "
            "(beta). 0 means no limit. Defaults to 100."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="BETA",
    ),
    EnvVar(
        name="USAGE_DAILY_DOCUMENTS",
        scope=Scope.SERVER_ONLY,
        secret=False,
        description=(
            "Files one person may have read or asked about per UTC day (beta). "
            "0 means no limit. Defaults to 10."
        ),
        required_in=NOT_REQUIRED_YET,
        owner_task="BETA",
    ),
    # --- Client (build-time, --dart-define) -------------------------------
    EnvVar(
        name="PULSE_ENV",
        scope=Scope.CLIENT_SAFE,
        secret=False,
        description="Client-side environment name.",
        required_in=ALL_ENVIRONMENTS,
        owner_task="TASK 02",
    ),
    EnvVar(
        name="PULSE_API_BASE_URL",
        scope=Scope.CLIENT_SAFE,
        secret=False,
        description="Base URL of the Pulse API the client talks to.",
        required_in=ALL_ENVIRONMENTS,
        owner_task="TASK 02",
    ),
)


def by_name(name: str) -> EnvVar | None:
    """Look up a registry entry."""
    return next((var for var in REGISTRY if var.name == name), None)


def server_only_names() -> tuple[str, ...]:
    """Names that must never appear in client source or build output."""
    return tuple(var.name for var in REGISTRY if var.scope is Scope.SERVER_ONLY)


def client_safe_names() -> tuple[str, ...]:
    """Names the client is allowed to be built with."""
    return tuple(var.name for var in REGISTRY if var.scope is Scope.CLIENT_SAFE)


def secret_names() -> tuple[str, ...]:
    """Names whose values must be masked in logs, errors and dumps."""
    return tuple(var.name for var in REGISTRY if var.secret)


def required_names(environment: str) -> tuple[str, ...]:
    """Names the API process must have to start, for ``environment``.

    Delegates to :func:`required_at_startup` so the two cannot diverge. They
    already had: this function filtered on ``scope is SERVER_ONLY``, and when
    ``SUPABASE_URL`` and ``SUPABASE_ANON_KEY`` were reclassified as client-safe
    to let the Flutter client sign in, both silently dropped out of
    ``Settings`` validation -- so staging and production would start with no
    Supabase configuration at all.

    Scope answers *who may hold a value*; startup requirement answers *who
    cannot start without one*. ``SUPABASE_URL`` is both client-safe and read by
    the server, which is exactly the case the scope filter got wrong.
    """
    return tuple(var.name for var in required_at_startup(environment))


# ---------------------------------------------------------------------------
# Enforcement
#
# Until TASK 29 the registry was declarative: it described what each
# environment needs and nothing checked it. A staging deployment missing
# ANTHROPIC_API_KEY started cleanly and failed on the first user turn, which is
# the worst moment to discover it.


#: Variables the API process never reads.
#:
#: Supplied to the Flutter build via ``--dart-define``, so a correctly
#: configured server legitimately has no such environment entry. The deployment
#: templates still document them and the release checklist still enforces that
#: documentation -- they are simply not the server's to require at startup.
CLIENT_BUILD_ONLY: frozenset[str] = frozenset({"PULSE_ENV", "PULSE_API_BASE_URL"})


def required_for(environment: str) -> tuple[EnvVar, ...]:
    """Variables that must be set in ``environment``, whoever supplies them."""
    return tuple(var for var in REGISTRY if environment in var.required_in)


def required_at_startup(environment: str) -> tuple[EnvVar, ...]:
    """Variables the **API process** must have to start.

    Everything ``required_for`` demands, minus the client build values the
    server never reads. Enforcing those at startup would fail every deployment,
    because the value lives in the Flutter binary rather than the server's
    environment.

    Note this is narrower than "server-only scope": ``SUPABASE_URL`` is
    client-safe and still required here, because the server genuinely reads it.
    Scope says who may hold a value; this says who cannot start without one.
    """
    return tuple(var for var in required_for(environment) if var.name not in CLIENT_BUILD_ONLY)


def missing_required(environment: str, present: dict[str, str | None]) -> tuple[str, ...]:
    """Names required in ``environment`` that are absent or blank.

    Blank counts as missing: an empty string in a deployment template is an
    unfilled placeholder, not a deliberate value.
    """
    missing = []
    for var in required_at_startup(environment):
        value = present.get(var.name)
        if value is None or not str(value).strip():
            missing.append(var.name)
    return tuple(sorted(missing))


__all__ = [
    "ALL_ENVIRONMENTS",
    "CLIENT_BUILD_ONLY",
    "DEPLOYED_ENVIRONMENTS",
    "NOT_REQUIRED_YET",
    "PRODUCTION_ONLY",
    "REGISTRY",
    "EnvVar",
    "Scope",
    "missing_required",
    "required_at_startup",
    "required_for",
]
