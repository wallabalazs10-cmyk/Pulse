"""Embedding provider isolation (TASK 11-A).

Same invariant as the Model and Voice gateways: no provider name, endpoint or
wire shape outside the adapter package.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1] / "app"
GATEWAY = API_ROOT / "embedding_gateway"

ALLOWED = {
    "app/embedding_gateway/providers/openai_embeddings.py",
    "app/embedding_gateway/providers/__init__.py",
    "app/embedding_gateway/gateway.py",
    "app/common/config.py",
    "app/common/env_registry.py",
    "app/model_gateway/gateway.py",
    "app/model_gateway/contracts.py",
}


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
    """Strip docstrings and comments so prose is not counted as a dependency."""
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
    return "\n".join(
        line.split("#")[0] for line in ast.unparse(tree).split("\n")
    )


def test_the_provider_endpoint_stays_in_the_adapter() -> None:
    offences = [
        relative(path)
        for path in API_ROOT.rglob("*.py")
        if "api.openai.com" in path.read_text("utf-8")
        and relative(path) != "app/embedding_gateway/providers/openai_embeddings.py"
    ]

    assert offences == []


def test_memory_knows_nothing_about_an_embedding_provider() -> None:
    offences = [
        path.name
        for path in (API_ROOT / "memory").rglob("*.py")
        if "openai" in code_only(path.read_text("utf-8")).lower()
    ]

    assert offences == []


def test_memory_has_no_http_client() -> None:
    offences = [
        path.name
        for path in (API_ROOT / "memory").rglob("*.py")
        for token in ("httpx", "aiohttp", "requests.")
        if token in path.read_text("utf-8")
    ]

    assert offences == []


def test_gateway_core_modules_are_provider_free() -> None:
    for module in ("contracts.py", "adapter.py", "errors.py"):
        content = code_only((GATEWAY / module).read_text("utf-8")).lower()
        assert "openai" not in content
        assert "httpx" not in content


def test_no_credential_shaped_literal_in_the_gateway() -> None:
    pattern = re.compile(r"sk-[A-Za-z0-9]{20,}")
    offences = [
        relative(path)
        for path in GATEWAY.rglob("*.py")
        if pattern.search(path.read_text("utf-8"))
    ]

    assert offences == []


def test_task_11_does_not_write_embeddings() -> None:
    """The repository must not populate the column -- that is TASK 13.

    ``embedding = null`` in the delete path is a purge, not a write, so an
    assignment of a value is what this looks for. CML.1's edit path uses the
    same purge made conditional -- ``embedding = case when $n then null else
    embedding end`` clears or keeps the vector and never assigns a value -- so
    that exact form is allowed too. Anything else after ``=`` still fails.
    """
    source = code_only((API_ROOT / "memory" / "repository.py").read_text("utf-8"))
    writes = re.findall(
        r"embedding\s*=\s*(?!null\b|case\s+when\s+\$\d+\s+then\s+null\s+else\s+embedding\s+end)\S+",
        source,
    )

    assert writes == []
