"""Release readiness (TASK 29).

Covers the enforcement added by this task: a deployment missing what it needs
must fail at startup, not on the first user turn.
"""

from __future__ import annotations

import pytest
from app.common.env_registry import (
    DEPLOYED_ENVIRONMENTS,
    REGISTRY,
    missing_required,
    required_for,
)

BETA_CREDENTIALS = {
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_MODEL",
    "OPENAI_API_KEY",
    "VOICE_STT_API_KEY",
    "VOICE_TTS_API_KEY",
    "VOICE_TTS_VOICE_ID",
}


def test_the_beta_requires_the_providers_it_cannot_run_without() -> None:
    """A beta that boots with no model is a beta that fails on turn one."""
    required = {var.name for var in required_for("staging")}

    assert BETA_CREDENTIALS <= required


def test_development_stays_runnable_without_provider_credentials() -> None:
    """Contributors must not need every vendor key to start the service."""
    required = {var.name for var in required_for("development")}

    assert not (BETA_CREDENTIALS & required)


def test_missing_configuration_is_reported() -> None:
    absent = missing_required("staging", {})

    assert BETA_CREDENTIALS <= set(absent)


def test_a_blank_value_counts_as_missing() -> None:
    """An empty string in a template is an unfilled placeholder."""
    absent = missing_required("staging", {"ANTHROPIC_API_KEY": "   "})

    assert "ANTHROPIC_API_KEY" in absent


def test_a_satisfied_environment_reports_nothing_missing() -> None:
    present: dict[str, str | None] = {var.name: "value" for var in required_for("production")}

    assert missing_required("production", present) == ()


def test_startup_fails_fast_on_missing_configuration() -> None:
    """The registry was declarative until now; nothing enforced it."""
    from pathlib import Path

    main = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")

    assert "missing_required(" in main
    assert "Missing required configuration" in main


def test_every_registered_variable_declares_an_owner() -> None:
    """A variable nobody owns is one nobody removes when it stops being used."""
    for var in REGISTRY:
        assert var.owner_task.strip()
        assert var.description.strip()


def test_deployed_environments_covers_staging_and_production() -> None:
    assert DEPLOYED_ENVIRONMENTS == frozenset({"staging", "production"})


# ---------------------------------------------------------------------------
# Deployment templates must survive startup (pre-staging verification)
# ---------------------------------------------------------------------------
def _template(environment: str) -> str:
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[3]
        / "infrastructure"
        / "environments"
        / f"{environment}.env.example"
    )
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_no_required_server_variable_is_blank(environment: str) -> None:
    """Blank is what the startup guard treats as missing.

    Both templates shipped `ANTHROPIC_MODEL` and `VOICE_TTS_VOICE_ID` empty, so
    a deploy from either would have failed before serving a request while the
    checklist reported green.
    """
    import re

    from app.common.env_registry import REGISTRY

    by_name = {var.name: var for var in REGISTRY}
    template = _template(environment)

    blank = [
        var.name
        for var in required_for(environment)
        if by_name[var.name].scope.value == "server-only"
        and re.search(rf"^{var.name}=\s*$", template, re.M)
    ]

    assert blank == []


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_every_required_server_variable_is_present(environment: str) -> None:
    import re

    from app.common.env_registry import REGISTRY

    by_name = {var.name: var for var in REGISTRY}
    template = _template(environment)

    absent = [
        var.name
        for var in required_for(environment)
        if by_name[var.name].scope.value == "server-only"
        and not re.search(rf"^{var.name}=", template, re.M)
    ]

    assert absent == []


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_client_build_variables_are_documented(environment: str) -> None:
    """They are `--dart-define`, not server environment.

    Not expected as KEY=VALUE lines, but a template that omits them entirely
    leaves a deployer no way to know the build needs them.
    """
    from app.common.env_registry import REGISTRY

    by_name = {var.name: var for var in REGISTRY}
    template = _template(environment)

    undocumented = [
        var.name
        for var in required_for(environment)
        if by_name[var.name].scope.value == "client-safe" and var.name not in template
    ]

    assert undocumented == []


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_templates_carry_placeholders_not_real_values(environment: str) -> None:
    """Non-blank for the startup guard, recognisable for the secret scanner.

    The two rules were in direct conflict and nobody had noticed, because no
    template had ever been filled in.
    """
    template = _template(environment)

    for line in template.splitlines():
        if line.startswith(("ANTHROPIC_MODEL=", "VOICE_TTS_VOICE_ID=")):
            value = line.split("=", 1)[1]
            assert value.strip()
            assert value.startswith(("your-", "replace-me", "injected-by-platform"))


# ---------------------------------------------------------------------------
# The startup guard must not demand client build values
# ---------------------------------------------------------------------------
def test_the_server_does_not_require_client_build_variables() -> None:
    """Regression: `Missing required configuration for development:
    PULSE_API_BASE_URL, PULSE_ENV`.

    Both are supplied to the Flutter build via `--dart-define`, so a correctly
    configured server never has them in its environment. Requiring them at
    startup failed every test that boots the app — and would have failed every
    real deployment identically.
    """
    from app.common.env_registry import CLIENT_BUILD_ONLY, missing_required

    absent = missing_required("development", {"APP_ENV": "development"})

    assert absent == ()
    assert {"PULSE_ENV", "PULSE_API_BASE_URL"} == set(CLIENT_BUILD_ONLY)


def test_client_build_variables_are_still_a_documented_requirement() -> None:
    """Narrowing the startup guard must not drop them from the contract."""
    required = {var.name for var in required_for("staging")}

    assert {"PULSE_ENV", "PULSE_API_BASE_URL"} <= required


def test_a_server_read_client_safe_variable_is_still_required() -> None:
    """`SUPABASE_URL` is client-safe *and* read by the server.

    Filtering the guard by scope alone would have stopped enforcing it, which
    is why the filter is "does the server read it", not "is it server-only".
    """
    from app.common.env_registry import missing_required, required_at_startup

    names = {var.name for var in required_at_startup("staging")}

    assert "SUPABASE_URL" in names
    assert "SUPABASE_URL" in missing_required("staging", {"APP_ENV": "staging"})


# ---------------------------------------------------------------------------
# required_names must not diverge from required_at_startup
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("environment", ["development", "staging", "production"])
def test_required_names_matches_required_at_startup(environment: str) -> None:
    """Regression: two functions answered one question and drifted apart.

    `required_names()` filtered on `scope is SERVER_ONLY`. When SUPABASE_URL and
    SUPABASE_ANON_KEY were reclassified client-safe so the Flutter client could
    sign in, both silently dropped out of `Settings` validation — staging and
    production would have started with no Supabase configuration at all.
    """
    from app.common.env_registry import required_at_startup, required_names

    assert required_names(environment) == tuple(
        var.name for var in required_at_startup(environment)
    )


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_supabase_configuration_is_required_to_start(environment: str) -> None:
    """Client-safe, but the server reads them, so it cannot start without them."""
    from app.common.env_registry import required_names

    assert {"SUPABASE_URL", "SUPABASE_ANON_KEY"} <= set(required_names(environment))


def test_client_build_variables_are_not_required_to_start() -> None:
    """`--dart-define` values the API process never reads."""
    from app.common.env_registry import required_names

    assert not ({"PULSE_ENV", "PULSE_API_BASE_URL"} & set(required_names("staging")))
