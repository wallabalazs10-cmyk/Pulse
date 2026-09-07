"""Voice provider isolation (TASK 10).

The invariant: **no provider name, endpoint or wire shape may leak out of
`app/voice/providers`**. Checked by scanning source, so a later task cannot
quietly import an adapter into the session layer and have it pass review.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1] / "app"
VOICE = API_ROOT / "voice"
ADAPTER_PACKAGE = "app.voice.providers"

#: Modules permitted to mention the provider.
ALLOWED = {
    "app/voice/providers/elevenlabs_stt.py",
    "app/voice/providers/elevenlabs_tts.py",
    "app/voice/providers/__init__.py",
    "app/voice/factory.py",  # chooses by name
    "app/common/config.py",
    "app/common/env_registry.py",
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
    """Strip docstrings and comments.

    Prose explaining *why* a model was chosen is not a dependency on it. The
    language registry legitimately documents that Multilingual v2 lacks
    Hungarian; that must not count as a provider leak, while an import or a
    type reference must.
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
    unparsed = ast.unparse(tree)
    return "\n".join(line.split("#")[0] for line in unparsed.split("\n"))


def test_no_provider_endpoint_leaks_outside_the_adapters() -> None:
    offences = [
        relative(path)
        for path in API_ROOT.rglob("*.py")
        if "api.elevenlabs.io" in path.read_text(encoding="utf-8")
        and relative(path) not in ALLOWED
    ]

    assert offences == []


def test_no_provider_name_leaks_outside_the_allowed_modules() -> None:
    offences: list[str] = []
    for path in API_ROOT.rglob("*.py"):
        name = relative(path)
        if name in ALLOWED:
            continue
        if "elevenlabs" in code_only(path.read_text(encoding="utf-8")).lower():
            offences.append(name)

    assert offences == [], f"provider leaked: {offences}"


def test_the_session_layer_does_not_import_an_adapter() -> None:
    """The session holds an interface and cannot tell which provider it is."""
    offences: list[str] = []
    for path in (VOICE / "session.py", VOICE / "stt.py", VOICE / "tts.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if ADAPTER_PACKAGE in node.module:
                    offences.append(f"{relative(path)} -> {node.module}")

    assert offences == []


def test_the_brain_knows_nothing_about_voice_providers() -> None:
    offences = [
        str(path.name)
        for path in (API_ROOT / "brain").rglob("*.py")
        if "elevenlabs" in path.read_text(encoding="utf-8").lower()
    ]

    assert offences == []


def test_no_websocket_client_outside_the_adapters() -> None:
    """Provider transport belongs behind the adapter boundary."""
    offences = [
        relative(path)
        for path in API_ROOT.rglob("*.py")
        if re.search(r"^import websockets|^from websockets", path.read_text("utf-8"), re.M)
        and relative(path) not in ALLOWED
    ]

    assert offences == []


@pytest.mark.parametrize(
    "module", ["contracts.py", "session.py", "stt.py", "tts.py", "languages.py"]
)
def test_voice_core_modules_are_provider_free(module: str) -> None:
    content = code_only((VOICE / module).read_text(encoding="utf-8")).lower()

    assert "elevenlabs" not in content
    assert "api.elevenlabs.io" not in content


def test_no_credential_shaped_literal_in_voice_source() -> None:
    pattern = re.compile(r"(sk-|xi-)[A-Za-z0-9]{20,}")
    offences = [
        relative(path)
        for path in VOICE.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    ]

    assert offences == []


def test_adapters_never_persist_audio() -> None:
    """No file handles, no writes, no inserts anywhere in the voice package.

    The pattern excludes a dotted or prefixed ``open`` so the adapters' own
    ``_open`` socket helper is not mistaken for file I/O -- a crude substring
    match reports every adapter as a persistence violation.
    """
    forbidden = re.compile(r"(?<![\w.])open\(|aiofiles|insert into|\.write\(")
    offences = [
        relative(path)
        for path in VOICE.rglob("*.py")
        if forbidden.search(code_only(path.read_text(encoding="utf-8")))
    ]

    assert offences == []
