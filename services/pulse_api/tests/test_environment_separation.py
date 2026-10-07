"""Client-exposure and template safety tests (TASK 02).

These enforce, as executable rules rather than documentation:

* no server-only variable name appears in Flutter source or client build config;
* the Supabase service-role key in particular is nowhere near the client;
* committed templates contain placeholders, never real-looking credentials;
* every variable used by the backend or the client is registered.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.common.env_registry import (
    CLIENT_BUILD_ONLY,
    REGISTRY,
    Scope,
    client_safe_names,
    server_only_names,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CLIENT_ROOT = REPO_ROOT / "apps" / "pulse_client"

requires_repo = pytest.mark.skipif(
    not CLIENT_ROOT.exists(),
    reason="repository layout not available (package installed outside the monorepo)",
)

# Values a committed template is allowed to carry.
PLACEHOLDER_VALUES = frozenset(
    {
        "",
        "replace-me",
        "injected-by-platform",
        "development",
        "staging",
        "production",
        "DEBUG",
        "INFO",
        "true",
        "false",
        "claude",
        "openai",
        "elevenlabs",
        "tavily",
        "text-embedding-3-small",
        "eleven_flash_v2_5",
        "scribe_v2_realtime",
        "1536",
        "1",
        "10",
        "600",
        "30",
        "authenticated",
        "1024",
        "5",
        "your-production-project-ref",
    }
)

# Credential shapes that must never appear in a committed file.
CREDENTIAL_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"sk_live_[A-Za-z0-9]{16,}"),
    re.compile(r"eyJhbGciOi[A-Za-z0-9_-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def _git_ignored(path: Path) -> bool:
    """True when git ignores ``path``.

    A git-ignored file never ships, so a credential in it is a local matter,
    not a repository one. Fail-closed: when git is unavailable or errors, the
    file counts as tracked and is scanned.
    """
    git = shutil.which("git")
    if git is None:
        return False
    try:
        # Fixed argv, resolved executable, no shell: nothing here is untrusted input.
        result = subprocess.run(  # noqa: S603
            [git, "-C", str(REPO_ROOT), "check-ignore", "-q", "--", str(path)],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _client_source_files() -> list[Path]:
    files = list((CLIENT_ROOT / "lib").rglob("*.dart"))
    files += list((CLIENT_ROOT / "test").rglob("*.dart"))
    config_dir = CLIENT_ROOT / "config"
    if config_dir.exists():
        # local.json and friends are git-ignored by design: they hold the
        # developer's own Supabase values and never reach the repository.
        files += [p for p in config_dir.iterdir() if not _git_ignored(p)]
    pubspec = CLIENT_ROOT / "pubspec.yaml"
    if pubspec.exists():
        files.append(pubspec)
    return [f for f in files if f.is_file()]


def _template_files() -> list[Path]:
    return [
        *REPO_ROOT.glob("**/.env.example"),
        *(REPO_ROOT / "infrastructure" / "environments").glob("*.env.example"),
    ]


# ---------------------------------------------------------------------------
# Server-only configuration must not reach the client
# ---------------------------------------------------------------------------
@requires_repo
def test_no_server_only_variable_appears_in_client() -> None:
    forbidden = server_only_names()
    offences: list[str] = []

    for path in _client_source_files():
        content = path.read_text(encoding="utf-8", errors="ignore")
        for name in forbidden:
            if name in content:
                offences.append(f"{path.relative_to(REPO_ROOT)} references {name}")

    assert not offences, "server-only configuration leaked into the client: " + "; ".join(
        offences
    )


@requires_repo
def test_service_role_key_is_absent_from_the_entire_client() -> None:
    """The single most damaging leak gets its own explicit test."""
    for path in CLIENT_ROOT.rglob("*"):
        if not path.is_file() or ".dart_tool" in path.parts or "build" in path.parts:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        assert "SERVICE_ROLE" not in content, f"{path.relative_to(REPO_ROOT)}"


@requires_repo
def test_client_build_config_uses_only_client_safe_variables() -> None:
    allowed = set(client_safe_names())
    config_dir = CLIENT_ROOT / "config"

    for path in config_dir.glob("*.json*"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        unexpected = set(payload) - allowed
        assert not unexpected, f"{path.name} defines non-client-safe keys: {unexpected}"


@requires_repo
def test_development_client_config_targets_a_local_api() -> None:
    payload = json.loads((CLIENT_ROOT / "config" / "development.json").read_text("utf-8"))

    assert payload["PULSE_ENV"] == "development"
    assert "://10.0.2.2" in payload["PULSE_API_BASE_URL"] or (
        "://localhost" in payload["PULSE_API_BASE_URL"]
    )


# ---------------------------------------------------------------------------
# Templates carry no real values
# ---------------------------------------------------------------------------
@requires_repo
def test_templates_contain_placeholders_only() -> None:
    offences: list[str] = []

    for path in _template_files():
        for lineno, line in enumerate(path.read_text("utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            name, _, value = stripped.partition("=")
            value = value.strip()
            if value in PLACEHOLDER_VALUES:
                continue
            # URLs and DSNs are allowed while they clearly point at a placeholder host.
            if "your-" in value or "replace-me" in value or "injected-by-platform" in value:
                continue
            offences.append(f"{path.relative_to(REPO_ROOT)}:{lineno} {name.strip()}")

    assert not offences, "template values must be placeholders: " + "; ".join(offences)


@requires_repo
def test_no_credential_shaped_string_in_templates_or_client() -> None:
    for path in [*_template_files(), *_client_source_files()]:
        content = path.read_text(encoding="utf-8", errors="ignore")
        for pattern in CREDENTIAL_PATTERNS:
            assert not pattern.search(content), (
                f"credential-shaped string in {path.relative_to(REPO_ROOT)}"
            )


# ---------------------------------------------------------------------------
# Templates and registry stay in step
# ---------------------------------------------------------------------------
@requires_repo
def test_every_variable_in_the_backend_template_is_registered() -> None:
    template = REPO_ROOT / "services" / "pulse_api" / ".env.example"
    known = {var.name for var in REGISTRY}

    for line in template.read_text("utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name = stripped.partition("=")[0].strip()
        assert name in known, f"{name} is in .env.example but not in the registry"


@requires_repo
def test_backend_template_declares_no_client_build_variables() -> None:
    """The server template must not carry values the server never reads.

    Previously asserted on ``CLIENT_SAFE`` scope, which is the wrong question.
    Scope says who may *hold* a value; ``SUPABASE_URL`` and
    ``SUPABASE_ANON_KEY`` are client-safe **and** read by the API, so they
    belong in this template and are required at startup.

    What must not appear is a ``--dart-define`` build value the server never
    reads -- exactly the set the startup guard excludes.
    """
    template = REPO_ROOT / "services" / "pulse_api" / ".env.example"
    content = template.read_text("utf-8")

    for name in CLIENT_BUILD_ONLY:
        assert f"\n{name}=" not in content, (
            f"{name} is a client build value; the server never reads it"
        )


def test_the_backend_template_keeps_server_read_supabase_variables() -> None:
    """Guards the fix above from over-correcting.

    Removing these to satisfy a scope-based rule would leave staging and
    production unable to start.
    """
    template = (REPO_ROOT / "services" / "pulse_api" / ".env.example").read_text("utf-8")

    for name in ("SUPABASE_URL", "SUPABASE_ANON_KEY"):
        assert f"{name}=" in template
