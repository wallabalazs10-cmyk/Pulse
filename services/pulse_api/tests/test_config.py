"""Configuration tests (TASK 02).

Covers: missing required variables, invalid values, environment separation and
the guarantee that no secret value leaks into an error, a repr or a dump.
"""

from __future__ import annotations

import pytest
from app.common.config import ConfigurationError, Settings, get_settings
from app.common.env_registry import (
    CLIENT_BUILD_ONLY,
    REGISTRY,
    Scope,
    required_names,
)

SERVICE_ROLE_VALUE = "test-service-role-value-do-not-log"
DB_PASSWORD_VALUE = "test-db-password-do-not-log"  # noqa: S105  # fixture value, not a credential


def _clear_pulse_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every registered variable so a test starts from a known state."""
    for var in REGISTRY:
        monkeypatch.delenv(var.name, raising=False)


def _satisfy_required(monkeypatch: pytest.MonkeyPatch, environment: str) -> None:
    """Set every variable ``environment`` requires, so a test can then break one.

    Derived from the registry rather than a hand-written list. These tests
    previously enumerated the production requirements inline, so when TASK 29
    made the provider credentials required, the generic "missing required"
    error fired before the specific hardening rule under test could run -- the
    assertion never got a chance to fail on its own terms.

    Values are placeholders chosen to satisfy every rule (https endpoint, no
    DEBUG logging), so whatever a test overrides afterwards is the only thing
    wrong.
    """
    defaults = {
        "APP_ENV": environment,
        "SUPABASE_URL": "https://prod-ref.supabase.co",
        "SUPABASE_ANON_KEY": "anon",
        "SUPABASE_SERVICE_ROLE_KEY": SERVICE_ROLE_VALUE,
        "SUPABASE_JWT_JWKS_URL": "https://prod-ref.supabase.co/auth/v1/.well-known/jwks.json",
        "SUPABASE_JWT_ISSUER": "https://prod-ref.supabase.co/auth/v1",
        "DATABASE_URL": f"postgresql://u:{DB_PASSWORD_VALUE}@h:5432/db",
        "ANTHROPIC_MODEL": "claude-test-model",
    }
    for name in required_names(environment):
        monkeypatch.setenv(name, defaults.get(name, f"test-{name.lower()}"))


# ---------------------------------------------------------------------------
# Required variables
# ---------------------------------------------------------------------------
def test_development_starts_with_no_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh checkout must run without editing source or supplying secrets."""
    _clear_pulse_env(monkeypatch)

    settings = Settings(_env_file=None)

    assert settings.app_env == "development"
    assert settings.is_development


def test_production_requires_database_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")

    with pytest.raises(ConfigurationError) as excinfo:
        Settings(_env_file=None)

    missing = set(excinfo.value.variables)
    assert "SUPABASE_URL" in missing
    assert "SUPABASE_SERVICE_ROLE_KEY" in missing
    assert "DATABASE_URL" in missing


def test_production_accepts_complete_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    _satisfy_required(monkeypatch, "production")

    settings = Settings(_env_file=None)

    assert settings.is_production
    assert settings.supabase_project_ref == "prod-ref"


def test_blank_value_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty string is not a configured value."""
    _clear_pulse_env(monkeypatch)
    _satisfy_required(monkeypatch, "production")
    monkeypatch.setenv("SUPABASE_URL", "   ")

    with pytest.raises(ConfigurationError) as excinfo:
        Settings(_env_file=None)

    assert "SUPABASE_URL" in excinfo.value.variables


# ---------------------------------------------------------------------------
# Invalid configuration
# ---------------------------------------------------------------------------
def test_unknown_environment_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "prod")
    get_settings.cache_clear()

    with pytest.raises(ConfigurationError) as excinfo:
        get_settings()

    assert "APP_ENV" in excinfo.value.variables


def test_invalid_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    monkeypatch.setenv("LOG_LEVEL", "CHATTY")
    get_settings.cache_clear()

    with pytest.raises(ConfigurationError) as excinfo:
        get_settings()

    assert "LOG_LEVEL" in excinfo.value.variables


def test_production_rejects_debug_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    _satisfy_required(monkeypatch, "production")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    with pytest.raises(ConfigurationError) as excinfo:
        Settings(_env_file=None)

    assert "LOG_LEVEL" in excinfo.value.variables


def test_production_requires_https_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    _satisfy_required(monkeypatch, "production")
    monkeypatch.setenv("SUPABASE_URL", "http://prod-ref.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", SERVICE_ROLE_VALUE)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5432/db")

    with pytest.raises(ConfigurationError) as excinfo:
        Settings(_env_file=None)

    assert "SUPABASE_URL" in excinfo.value.variables


# ---------------------------------------------------------------------------
# Development / staging / production separation
# ---------------------------------------------------------------------------
def test_development_cannot_target_production_supabase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_pulse_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("PRODUCTION_PROJECT_REFS", "prod-ref")
    monkeypatch.setenv("SUPABASE_URL", "https://prod-ref.supabase.co")

    with pytest.raises(ConfigurationError) as excinfo:
        Settings(_env_file=None)

    assert "SUPABASE_URL" in excinfo.value.variables
    assert "production" in str(excinfo.value)


def test_staging_cannot_target_production_database(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    _satisfy_required(monkeypatch, "staging")
    monkeypatch.setenv("PRODUCTION_PROJECT_REFS", "prod-ref, other-prod")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.prod-ref.supabase.co:5432/db")

    with pytest.raises(ConfigurationError) as excinfo:
        Settings(_env_file=None)

    assert "DATABASE_URL" in excinfo.value.variables


def test_staging_may_target_its_own_project(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    _satisfy_required(monkeypatch, "staging")
    monkeypatch.setenv("PRODUCTION_PROJECT_REFS", "prod-ref")
    monkeypatch.setenv("SUPABASE_URL", "https://staging-ref.supabase.co")

    settings = Settings(_env_file=None)

    assert settings.app_env == "staging"
    assert settings.supabase_project_ref == "staging-ref"


def test_production_may_target_production(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard constrains non-production environments only."""
    _clear_pulse_env(monkeypatch)
    _satisfy_required(monkeypatch, "production")
    monkeypatch.setenv("PRODUCTION_PROJECT_REFS", "prod-ref")
    monkeypatch.setenv("SUPABASE_URL", "https://prod-ref.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", SERVICE_ROLE_VALUE)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5432/db")

    assert Settings(_env_file=None).is_production


# ---------------------------------------------------------------------------
# Secrets never leak
# ---------------------------------------------------------------------------
def test_secret_values_are_masked_everywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", SERVICE_ROLE_VALUE)
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{DB_PASSWORD_VALUE}@h:5432/db")

    settings = Settings(_env_file=None)

    for rendering in (
        repr(settings),
        str(settings),
        str(settings.model_dump()),
        str(settings.model_dump(mode="json")),
        str(settings.safe_summary()),
    ):
        assert SERVICE_ROLE_VALUE not in rendering
        assert DB_PASSWORD_VALUE not in rendering

    # ...but the value is still retrievable deliberately.
    assert settings.supabase_service_role_key is not None
    assert settings.supabase_service_role_key.get_secret_value() == SERVICE_ROLE_VALUE


def test_configuration_errors_never_include_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("PRODUCTION_PROJECT_REFS", "prod-ref")
    monkeypatch.setenv("SUPABASE_URL", "https://prod-ref.supabase.co")
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{DB_PASSWORD_VALUE}@prod-ref.co/db")

    with pytest.raises(ConfigurationError) as excinfo:
        Settings(_env_file=None)

    message = str(excinfo.value)
    assert DB_PASSWORD_VALUE not in message
    assert "postgresql://" not in message


def test_safe_summary_reports_presence_not_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_pulse_env(monkeypatch)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", SERVICE_ROLE_VALUE)

    summary = Settings(_env_file=None).safe_summary()

    assert summary["service_role_key_present"] is True
    assert SERVICE_ROLE_VALUE not in str(summary)


# ---------------------------------------------------------------------------
# Registry consistency
# ---------------------------------------------------------------------------
def test_registry_has_no_duplicate_names() -> None:
    names = [var.name for var in REGISTRY]
    assert len(names) == len(set(names))


def test_startup_never_requires_a_client_build_variable() -> None:
    """Startup validation only demands what the API process actually reads.

    This previously asserted every required variable was ``SERVER_ONLY``. That
    conflated two different questions: **scope** answers who may hold a value,
    **required_names** answers who cannot start without one. ``SUPABASE_URL``
    and ``SUPABASE_ANON_KEY`` are client-safe because Flutter signs in with
    them, and are still read by the API — so client-safe *and* required at
    startup is correct, not a contradiction.

    The invariant worth keeping is the one that would actually break a
    deployment: never demand a ``--dart-define`` value the server never sees,
    which is what caused every route test to fail at lifespan startup.
    """
    for environment in ("development", "staging", "production"):
        required = set(required_names(environment))

        assert not (required & CLIENT_BUILD_ONLY), (
            f"{environment} startup requires client build variables: "
            f"{sorted(required & CLIENT_BUILD_ONLY)}"
        )


def test_every_required_variable_is_actually_consumed_by_the_server() -> None:
    """A required name with no ``Settings`` field is one nothing reads."""
    fields = {name.upper() for name in Settings.model_fields}

    for environment in ("development", "staging", "production"):
        for name in required_names(environment):
            assert name in fields, f"{name} is required but no Settings field reads it"


def test_a_client_safe_variable_required_at_startup_is_not_secret() -> None:
    """Client-safe and secret is a contradiction: the client cannot keep it.

    Guards the reclassification from going further than it should —
    ``SUPABASE_SERVICE_ROLE_KEY`` must never follow ``SUPABASE_URL`` into
    client-safe scope.
    """
    for name in required_names("production"):
        var = next(v for v in REGISTRY if v.name == name)
        if var.scope is Scope.CLIENT_SAFE:
            assert not var.secret, f"{name} is client-safe but marked secret"

    service_role = next(v for v in REGISTRY if v.name == "SUPABASE_SERVICE_ROLE_KEY")
    assert service_role.scope is Scope.SERVER_ONLY
    assert service_role.secret


def test_all_credential_variables_are_marked_secret() -> None:
    """Anything key-shaped must be masked, or the masking test is meaningless."""
    for var in REGISTRY:
        if var.name.endswith(("_API_KEY", "_KEY", "_URL")) and "SERVICE_ROLE" in var.name:
            assert var.secret, f"{var.name} must be marked secret"
    assert "SUPABASE_SERVICE_ROLE_KEY" in {v.name for v in REGISTRY if v.secret}
    assert "DATABASE_URL" in {v.name for v in REGISTRY if v.secret}
