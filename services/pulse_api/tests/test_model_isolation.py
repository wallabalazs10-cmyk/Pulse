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
#: Files permitted to name a provider.
#:
#: The scan covers the whole ``app`` package and every vendor token, so each
#: vendor's own adapter and factory must be listed here or it is reported in its
#: legitimate home. The list previously covered only the model gateway and went
#: stale as the embedding, voice and knowledge adapters were added -- the
#: boundary those suites enforce is unchanged, this one simply has to agree with
#: them about where each vendor is allowed to live.
ALLOWED = {
    # Model
    "app/model_gateway/providers/claude.py",
    "app/model_gateway/providers/__init__.py",
    "app/model_gateway/gateway.py",  # the factory, which chooses by name
    # Embedding
    "app/embedding_gateway/providers/openai_embeddings.py",
    "app/embedding_gateway/providers/__init__.py",
    "app/embedding_gateway/gateway.py",
    # Voice
    "app/voice/providers/elevenlabs_stt.py",
    "app/voice/providers/elevenlabs_tts.py",
    "app/voice/providers/__init__.py",
    "app/voice/factory.py",
    # Knowledge
    "app/knowledge/sources/tavily.py",
    "app/knowledge/sources/__init__.py",
    "app/knowledge/gateway.py",
    # Shared declaration surfaces
    "app/common/config.py",  # settings field names
    "app/common/env_registry.py",  # variable declarations
}


def python_files() -> list[Path]:
    return sorted(API_ROOT.rglob("*.py"))


def relative(path: Path) -> str:
    """Repository-relative POSIX path, e.g. ``app/voice/providers/x.py``.

    ``as_posix()`` rather than ``str()``: on Windows ``str()`` yields
    backslashes, which never match the forward-slash allow-list, so every
    permitted adapter was reported as a boundary leak. These checks passed on
    Linux and failed on Windows for that reason alone.

    Rooted at ``API_ROOT.parent`` so all three isolation suites key on the same
    shape; they previously disagreed, two omitting the ``app/`` prefix.
    """
    return path.relative_to(API_ROOT.parent).as_posix()


def code_only(source: str) -> str:
    """Strip docstrings and comments before scanning for provider names.

    The sibling embedding and voice suites already do this; the model suite
    read raw text and so reported prose. A docstring explaining *why* a provider
    is isolated, or a comment naming the env var an operator must set, is not a
    dependency -- it names no module and imports nothing. Flagging it pushes
    toward deleting the explanations that make the boundary legible.

    Real references are still caught: identifiers, strings and imports all
    survive ``ast.unparse``.
    """
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                first.value.value = ""
    return "\n".join(line.split("#")[0] for line in ast.unparse(tree).split("\n"))


def test_no_provider_name_leaks_outside_the_adapter_boundary() -> None:
    offences: list[str] = []

    for path in python_files():
        name = relative(path)
        if name in ALLOWED:
            continue
        content = code_only(path.read_text(encoding="utf-8")).lower()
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
    """The domain model must be constructible without any provider present.

    Checked against code rather than raw text. The word "providers" occurs in a
    docstring explaining that a field is shared *across providers* -- prose that
    imports nothing. Asserting on raw text made the sentence a violation and
    pushed toward deleting the explanation instead of the dependency.

    The import check below is the guarantee that actually matters; the token
    check remains as a backstop against a string reference the AST would miss.
    """
    source = (API_ROOT / "model_gateway" / "contracts.py").read_text(encoding="utf-8")
    content = code_only(source)

    assert "httpx" not in content
    assert "providers" not in content

    # Structural, not textual: nothing may import a provider package.
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert "providers" not in node.module, f"contracts imports {node.module}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert "providers" not in alias.name, (
                    f"contracts imports {alias.name}"
                )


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
