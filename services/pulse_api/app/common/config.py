"""Application configuration.

Configuration is separated from code (MVP Technical Master Specification §26).
Every value is read from the environment; nothing here contains a real
credential or a production endpoint.

Three properties this module is responsible for:

1. **Fail fast.** Missing required variables stop the service at startup rather
   than surfacing as a confusing runtime failure later.
2. **Safe errors.** A configuration error names the *variable*, never its value.
   Secrets are wrapped in ``SecretStr`` so they cannot be printed by accident,
   including via ``repr()``, logging or ``model_dump(mode="json")``.
3. **Environment separation.** A development or staging process cannot start
   while pointing at a production Supabase project.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.common.env_registry import AppEnv, required_names

SERVICE_NAME = "pulse-api"
SERVICE_VERSION = "0.1.0"

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class ConfigurationError(Exception):
    """Configuration is missing or invalid.

    Deliberately not a ``ValueError``: pydantic wraps ``ValueError`` raised
    inside a validator into a ``ValidationError``, which may echo input values.
    This exception carries variable *names* and a fixed explanation only, so it
    is always safe to log and safe to show in a startup failure.
    """

    def __init__(self, message: str, variables: tuple[str, ...] = ()) -> None:
        self.variables = variables
        detail = f" Variables: {', '.join(sorted(variables))}." if variables else ""
        super().__init__(f"{message}{detail}")


class Settings(BaseSettings):
    """Runtime settings for the Pulse API.

    Values come from the process environment, optionally seeded from a local
    ``.env`` during development. ``.env`` is git-ignored; ``.env.example`` and
    the templates under ``infrastructure/environments/`` document the shape with
    placeholder values only.

    Only variables the code reads today are fields here. Every variable -- read
    or not -- is described in ``app.common.env_registry``.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Runtime ---------------------------------------------------------
    app_env: AppEnv = "development"
    log_level: LogLevel = "INFO"

    # --- Environment separation guard ------------------------------------
    production_project_refs: str = Field(
        default="",
        description="Comma-separated Supabase project refs owned by production.",
    )

    # --- Supabase / database (read from TASK 03 onward) -------------------
    supabase_url: str = ""
    supabase_anon_key: SecretStr | None = None
    supabase_service_role_key: SecretStr | None = None
    database_url: SecretStr | None = None
    db_pool_min_size: int = 1
    db_pool_max_size: int = 10

    # --- Model gateway (TASK 07) ---
    model_provider_primary: str = "claude"
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = ""
    #: Optional. Required only when ANTHROPIC_API_KEY is not scoped to a
    #: workspace; sent as the ``anthropic-workspace-id`` request header. Not a
    #: secret, but kept out of tracked files like every other deployment value.
    anthropic_workspace_id: str = ""
    model_timeout_seconds: float = 30.0
    model_max_tokens: int = 1024
    model_circuit_failure_threshold: int = 5
    model_circuit_cooldown_seconds: float = 30.0

    # --- Embedding gateway (TASK 11-A) ---
    embedding_provider: str = "openai"
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 1536
    embedding_timeout_seconds: float = 30.0
    openai_api_key: SecretStr | None = None

    # --- Knowledge (TASK 16) ---
    knowledge_provider: str = "tavily"
    knowledge_api_key: SecretStr | None = None
    knowledge_timeout_seconds: float = 10.0

    # --- Voice providers (TASK 10) ---
    voice_stt_provider: str = "elevenlabs"
    voice_stt_model: str = "scribe_v2_realtime"
    voice_stt_api_key: SecretStr | None = None
    voice_stt_language_hints: bool = True
    """Tell the recogniser which two languages an interpreter session expects.
    A switch to turn it off without a new release if it ever makes things worse."""
    voice_tts_provider: str = "elevenlabs"
    voice_tts_model: str = "eleven_flash_v2_5"
    voice_tts_api_key: SecretStr | None = None
    voice_tts_voice_id: str = ""
    voice_connect_timeout_seconds: float = 10.0
    voice_idle_timeout_seconds: float = 30.0

    # --- Authentication (TASK 04) ---
    supabase_jwt_jwks_url: str = ""
    supabase_jwt_issuer: str = ""
    supabase_jwt_audience: str = "authenticated"
    jwks_cache_ttl_seconds: int = 600
    jwt_leeway_seconds: int = 30

    # --- Feature flags ----------------------------------------------------
    feature_vision: bool = False
    feature_actions: bool = False
    feature_auto_memory: bool = False

    # --- Beta stop switch -------------------------------------------------
    # When true every request except /health is refused with 503 and the voice
    # socket is closed on arrival, so a beta can be stopped without shipping
    # a new build. Off by default. Read at start-up: changing the variable
    # restarts the service, so it takes effect in a minute or two.
    beta_paused: bool = False

    # --- Daily usage allowance (beta) -------------------------------------
    # Actions per person per UTC day: a message or spoken utterance, and a file
    # read or asked about. 0 switches that allowance off. Read at start-up.
    usage_daily_turns: int = Field(default=100, ge=0)
    usage_daily_documents: int = Field(default=10, ge=0)

    # ------------------------------------------------------------------
    # Derived properties
    # ------------------------------------------------------------------
    @property
    def is_development(self) -> bool:
        return self.app_env == "development"

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def production_refs(self) -> frozenset[str]:
        """Parsed production project refs."""
        return frozenset(
            ref.strip() for ref in self.production_project_refs.split(",") if ref.strip()
        )

    @property
    def supabase_project_ref(self) -> str | None:
        """Project ref extracted from ``SUPABASE_URL``.

        A Supabase URL looks like ``https://<ref>.supabase.co``.
        """
        if not self.supabase_url:
            return None
        host = urlparse(self.supabase_url).hostname
        if not host:
            return None
        return host.split(".")[0] or None

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    @model_validator(mode="after")
    def _validate(self) -> Settings:
        self._require_present()
        self._reject_production_target()
        self._enforce_production_rules()
        return self

    def _require_present(self) -> None:
        """Every variable required for this environment must have a value."""
        missing = tuple(name for name in required_names(self.app_env) if not _has_value(self, name))
        if missing:
            raise ConfigurationError(
                f"Missing required configuration for APP_ENV={self.app_env}.",
                missing,
            )

    def _reject_production_target(self) -> None:
        """A non-production process must not point at a production project.

        Set ``PRODUCTION_PROJECT_REFS`` in development and staging to activate
        this guard. Without it the check cannot know which project is
        production, and a misconfiguration would go unnoticed.
        """
        if self.is_production or not self.production_refs:
            return

        offenders: list[str] = []

        ref = self.supabase_project_ref
        if ref and ref in self.production_refs:
            offenders.append("SUPABASE_URL")

        if self.database_url is not None:
            dsn = self.database_url.get_secret_value()
            if any(prod_ref in dsn for prod_ref in self.production_refs):
                offenders.append("DATABASE_URL")

        if offenders:
            raise ConfigurationError(
                f"APP_ENV={self.app_env} is pointing at a production project. Refusing to start.",
                tuple(offenders),
            )

    def _enforce_production_rules(self) -> None:
        """Production-only hardening."""
        if not self.is_production:
            return

        problems: list[str] = []

        if self.log_level == "DEBUG":
            problems.append("LOG_LEVEL")

        if self.supabase_url and urlparse(self.supabase_url).scheme != "https":
            problems.append("SUPABASE_URL")

        if problems:
            raise ConfigurationError(
                "Invalid configuration for production: DEBUG logging is not "
                "permitted and endpoints must use https.",
                tuple(problems),
            )

    # ------------------------------------------------------------------
    # Safe rendering
    # ------------------------------------------------------------------
    def safe_summary(self) -> dict[str, str | bool]:
        """Non-sensitive configuration summary, safe to log at startup.

        Secrets are reported as presence booleans, never as values.
        """
        return {
            "service": SERVICE_NAME,
            "version": SERVICE_VERSION,
            "app_env": self.app_env,
            "log_level": self.log_level,
            "supabase_configured": bool(self.supabase_url),
            "supabase_project_ref": self.supabase_project_ref or "",
            "service_role_key_present": self.supabase_service_role_key is not None,
            "database_configured": self.database_url is not None,
            "feature_vision": self.feature_vision,
            "feature_actions": self.feature_actions,
            "feature_auto_memory": self.feature_auto_memory,
        }


def _has_value(settings: Settings, env_name: str) -> bool:
    """Whether the field backing ``env_name`` holds a usable value.

    Falls back to the raw environment for registered variables that are not yet
    modelled as fields, so ``required_in`` can be tightened by a later task
    before that task adds its settings fields.
    """
    field_name = env_name.lower()
    if field_name in type(settings).model_fields:
        value = getattr(settings, field_name)
        if value is None:
            return False
        if isinstance(value, SecretStr):
            return bool(value.get_secret_value())
        if isinstance(value, str):
            return bool(value.strip())
        return True
    return bool(os.environ.get(env_name, "").strip())


def _offending_fields(exc: Exception) -> tuple[str, ...]:
    """Extract offending variable names from a pydantic error, without values."""
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return ()
    names: set[str] = set()
    try:
        for error in errors():
            location = error.get("loc") or ()
            for part in location:
                if isinstance(part, str):
                    names.add(part.upper())
    except Exception:
        return ()
    return tuple(sorted(names))


@lru_cache
def get_settings() -> Settings:
    """Return cached settings, raising a safe error if configuration is invalid.

    Cached so configuration is parsed once per process. Tests that vary
    configuration must call ``get_settings.cache_clear()``.
    """
    try:
        return Settings()
    except ConfigurationError:
        raise
    except Exception as exc:
        names = _offending_fields(exc)
        # `from None` so no chained traceback can echo an offending value.
        raise ConfigurationError(
            "Invalid configuration. Check the variable names and allowed values "
            "documented in docs/environments.md.",
            names,
        ) from None


__all__ = [
    "SERVICE_NAME",
    "SERVICE_VERSION",
    "ConfigurationError",
    "Settings",
    "get_settings",
]
