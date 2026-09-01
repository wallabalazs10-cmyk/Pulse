"""Provider isolation tests (TASK 07).

The architectural invariant under test: **no provider-specific type, name or
payload shape may leak out of the adapter package**. This is checked
structurally by scanning source, so a future task cannot quietly import a
vendor SDK into the Brain and have it pass review.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1] / "app"
ADAPTER_PACKAGE = "app.model_gateway.providers"

#: Provider names and vendor SDK modules that must not appear outside adapters.
PROVIDER_TOKENS = ("anthropic", "openai", "elevenlabs", "tavily")

#: Modules permitted to mention a provider.
ALLOWED = {
    "app/model_gateway/providers/claude.py",
    "app/model_gateway/providers/__init__.py",
    "app/model_gateway/gateway.py",  # the factory, which chooses by name
    "app/common/config.py",  # settings field names
    "app/common/env_registry.py",  # variable declarations
}


def python_files() -> list[Path]:
    return sorted(API_ROOT.rglob("*.py"))


def relative(path: Path) -> str:
    return str(path.relative_to(API_ROOT.parent))


def test_no_provider_name_leaks_outside_the_adapter_boundary() -> None:
    offences: list[str] = []

    for path in python_files():
        name = relative(path)
        if name in ALLOWED:
            continue
        content = path.read_text(encoding="utf-8").lower()
        for token in PROVIDER_TOKENS:
            if token in content:
                offences.append(f"{name} mentions {token}")

    assert not offences, "provider leaked past the adapter: " + "; ".join(offences)


def test_the_brain_does_not_import_the_model_gateway_providers() -> None:
    """The Brain depends on ports, not on a provider package."""
    offences: list[str] = []

    for path in (API_ROOT / "brain").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            module = getattr(node, "module", None)
            if isinstance(node, ast.ImportFrom) and module and ADAPTER_PACKAGE in module:
                offences.append(f"{relative(path)} imports {module}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if ADAPTER_PACKAGE in alias.name:
                        offences.append(f"{relative(path)} imports {alias.name}")

    assert offences == []


def test_the_brain_contains_no_http_client_usage() -> None:
    """Network access belongs behind an adapter, never in the orchestrator."""
    offences: list[str] = []

    for path in (API_ROOT / "brain").rglob("*.py"):
        content = path.read_text(encoding="utf-8")
        for token in ("httpx", "aiohttp", "requests.", "urllib.request"):
            if token in content:
                offences.append(f"{relative(path)} uses {token}")

    assert offences == []


def test_only_the_adapter_package_knows_the_provider_endpoint() -> None:
    offences = [
        relative(path)
        for path in python_files()
        if "api.anthropic.com" in path.read_text(encoding="utf-8")
        and relative(path) != "app/model_gateway/providers/claude.py"
    ]

    assert offences == []


def test_contracts_import_no_provider_module() -> None:
    """The domain model must be constructible without any provider present."""
    content = (API_ROOT / "model_gateway" / "contracts.py").read_text(encoding="utf-8")

    assert "httpx" not in content
    assert "providers" not in content


@pytest.mark.parametrize(
    "module",
    ["contracts.py", "adapter.py", "router.py", "health.py", "errors.py"],
)
def test_gateway_core_modules_are_provider_free(module: str) -> None:
    content = (API_ROOT / "model_gateway" / module).read_text(encoding="utf-8").lower()

    for token in PROVIDER_TOKENS:
        assert token not in content, f"{module} mentions {token}"


def test_no_credential_shaped_literal_in_source() -> None:
    """Guards against a key pasted in during debugging and forgotten."""
    pattern = re.compile(r"sk-[A-Za-z0-9]{20,}")
    offences = [
        relative(path)
        for path in python_files()
        if pattern.search(path.read_text(encoding="utf-8"))
    ]

    assert offences == []
