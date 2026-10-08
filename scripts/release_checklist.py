#!/usr/bin/env python3
"""Private beta release checklist (TASK 29).

Executable rather than prose. A checklist nobody runs is a document; this one
exits non-zero, so it can gate a release.

Every gate here runs with the standard library alone, because the checklist has
to work in the environment that builds the release — not only on a developer
machine with the full toolchain. Gates that genuinely need absent tooling are
reported as SKIP, never as PASS: a checklist that quietly passes what it could
not check is worse than no checklist.

    python3 scripts/release_checklist.py [--env staging]
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import re
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "services" / "pulse_api"
CLIENT = ROOT / "apps" / "pulse_client"

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
results: list[tuple[str, str, str]] = []


def record(name: str, status: str, detail: str = "") -> None:
    results.append((name, status, detail))


def gate(name: str):
    def wrap(fn):
        try:
            status, detail = fn()
        except Exception as exc:  # a broken gate is a failed gate
            status, detail = FAIL, f"{type(exc).__name__}: {exc}"
        record(name, status, detail)
        return fn

    return wrap


def load_registry():
    for name in ("app", "app.common"):
        module = types.ModuleType(name)
        module.__path__ = []
        sys.modules[name] = module
    spec = importlib.util.spec_from_file_location(
        "app.common.env_registry", API / "app" / "common" / "env_registry.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["app.common.env_registry"] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------
def check_compile() -> tuple[str, str]:
    files = list(API.rglob("*.py"))
    bad = []
    for path in files:
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as exc:
            bad.append(f"{path.name}:{exc.lineno}")
    return (PASS, f"{len(files)} files") if not bad else (FAIL, ", ".join(bad))


def check_imports() -> tuple[str, str]:
    # Built from path parts, not a "/"-replace, so the same names come out on
    # Windows (where the separator is a backslash) as on the CI runner.
    modules = {
        ".".join(p.relative_to(API).with_suffix("").parts) for p in API.rglob("*.py")
    }
    missing = []
    for path in API.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith(("app.", "tests.")):
                    if (
                        node.module not in modules
                        and f"{node.module}.__init__" not in modules
                    ):
                        missing.append(f"{path.name} -> {node.module}")
    return (PASS, "all resolve") if not missing else (FAIL, "; ".join(missing[:3]))


def check_config(environment: str) -> tuple[str, str]:
    """Every variable the target environment requires is declared and templated."""
    registry = load_registry()
    required = sorted(v.name for v in registry.required_for(environment))
    if not required:
        return FAIL, f"nothing required in {environment} — registry looks wrong"

    by_name = {v.name: v for v in registry.REGISTRY}
    template = (API / ".env.example").read_text(encoding="utf-8")
    client_config = (
        CLIENT / "lib" / "core" / "config" / "app_config.dart"
    ).read_text(encoding="utf-8")

    absent = []
    for name in required:
        # Server vars belong in the API template; client-safe vars are supplied
        # via --dart-define and live in the client config instead. Checking both
        # against one file reports a false failure for whichever it is not.
        source = (
            template if by_name[name].scope.value == "server-only" else client_config
        )
        if name not in source:
            absent.append(name)
    if absent:
        return FAIL, f"undeclared: {', '.join(absent)}"
    return PASS, f"{len(required)} required vars declared"


def check_deployment_template(environment: str) -> tuple[str, str]:
    """The template a deploy is actually made from must survive startup.

    The configuration gate above validates `services/pulse_api/.env.example`,
    which is the developer template — not the file a staging deploy is built
    from. Both staging and production shipped `ANTHROPIC_MODEL` and
    `VOICE_TTS_VOICE_ID` blank, and the startup guard treats blank as missing,
    so a deploy from either would have failed before serving a request while the
    checklist reported green.

    Blank is checked as well as absent, because an unfilled placeholder is the
    failure mode a template actually has.
    """
    registry = load_registry()
    by_name = {v.name: v for v in registry.REGISTRY}
    path = ROOT / "infrastructure" / "environments" / f"{environment}.env.example"
    if not path.exists():
        return FAIL, f"no {environment} template"
    template = path.read_text(encoding="utf-8")

    required = [v.name for v in registry.required_for(environment)]
    server = [n for n in required if by_name[n].scope.value == "server-only"]
    client = [n for n in required if by_name[n].scope.value == "client-safe"]

    absent = [n for n in server if not re.search(rf"^{n}=", template, re.M)]
    if absent:
        return FAIL, f"absent: {', '.join(absent)}"

    blank = [n for n in server if re.search(rf"^{n}=\s*$", template, re.M)]
    if blank:
        return FAIL, f"blank (startup treats as missing): {', '.join(blank)}"

    # Client-safe vars are --dart-define, not server environment, so they are
    # not expected as KEY=VALUE lines -- but the template must still document
    # them or a deployer has no way to know the build needs them.
    undocumented = [n for n in client if n not in template]
    if undocumented:
        return FAIL, f"client build vars undocumented: {', '.join(undocumented)}"

    return PASS, f"{len(server)} server vars set, {len(client)} client vars documented"


def check_secrets_scope() -> tuple[str, str]:
    """No server-only secret may appear in client source."""
    registry = load_registry()
    server_only = {
        v.name for v in registry.REGISTRY if v.scope.value == "server-only" and v.secret
    }
    leaked = []
    for path in CLIENT.rglob("*.dart"):
        text = path.read_text(encoding="utf-8")
        for name in server_only:
            if name in text:
                leaked.append(f"{path.name}:{name}")
    return (PASS, f"{len(server_only)} secrets checked") if not leaked else (
        FAIL,
        ", ".join(leaked),
    )


def check_secret_scan() -> tuple[str, str]:
    script = ROOT / "scripts" / "check_secrets.sh"
    if not script.exists():
        return SKIP, "check_secrets.sh absent"
    result = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=ROOT,
    )
    return (PASS, "clean") if result.returncode == 0 else (FAIL, result.stdout[-200:])


def check_migrations() -> tuple[str, str]:
    """Ordered, uniquely timestamped, no forward foreign-key references."""
    files = sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
    if not files:
        return FAIL, "no migrations found"

    stamps = [f.name.split("_")[0] for f in files]
    if stamps != sorted(stamps) or len(set(stamps)) != len(stamps):
        return FAIL, "timestamps not unique and increasing"

    external = {"auth"}
    created: set[str] = set()
    for path in files:
        sql = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8").lower())
        sql = re.sub(r"'[^']*'", "''", sql)
        makes = set(
            re.findall(r"create table (?:if not exists )?(?:public\.)?(\w+)", sql)
        )
        for match in re.finditer(r"references\s+(?:(\w+)\.)?(\w+)", sql):
            schema, table = match.group(1), match.group(2)
            if schema in external:
                continue
            if table not in created and table not in makes:
                return FAIL, f"{path.name} references {table} before creation"
        created |= makes
    return PASS, f"{len(files)} migrations ordered"


def check_migrations_are_append_only() -> tuple[str, str]:
    """Released migrations must never be edited in place.

    Rewriting one that has already run leaves deployed databases silently
    diverged from the repository, and no later migration can detect it.
    """
    result = subprocess.run(
        ["git", "log", "--diff-filter=M", "--name-only", "--pretty=format:",
         "--", "supabase/migrations/*.sql"],
        capture_output=True, text=True, cwd=ROOT,
    )
    if result.returncode != 0:
        return SKIP, "git unavailable"
    edited = {
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip().endswith(".sql")   # a README is not a migration
    }
    return (PASS, "none edited after creation") if not edited else (
        FAIL,
        f"edited: {', '.join(sorted(edited)[:3])}",
    )


def check_client_auth() -> tuple[str, str]:
    """The client must be able to obtain a real token, not merely send one.

    The first version of this gate checked only that a Bearer header was
    plumbed through. It passed for months while ``NoAuthTokenProvider`` was the
    wired default and no sign-in existed anywhere, so the application could not
    make a single authenticated call. A gate that passes on plumbing is worse
    than no gate, because it reports confidence about the seam it is least able
    to see.
    """
    client_source = (
        CLIENT / "lib" / "core" / "network" / "pulse_api_client.dart"
    ).read_text(encoding="utf-8")
    if "'authorization': 'Bearer $token'" not in client_source:
        return FAIL, "no Authorization header"
    if "_jsonHeaders" in client_source:
        return FAIL, "unauthenticated header helper still present"

    # A real token source must be wired, not the no-op placeholder.
    providers = (
        CLIENT / "lib" / "core" / "network" / "providers.dart"
    ).read_text(encoding="utf-8")
    if "SupabaseAuthTokenProvider" not in providers:
        return FAIL, "no real token provider wired (NoAuthTokenProvider only)"

    # An implementation must exist for it to return.
    token_impl = CLIENT / "lib" / "core" / "auth" / "supabase_auth_token_provider.dart"
    if not token_impl.exists():
        return FAIL, "token provider referenced but not implemented"

    # A user must be able to sign in.
    sign_in = list((CLIENT / "lib" / "features").rglob("sign_in_screen.dart"))
    if not sign_in:
        return FAIL, "no sign-in screen"

    # The session endpoint must actually be called, or the user authenticates
    # without a profile row and every RLS-scoped write fails.
    if "/v1/auth/session" not in client_source:
        return FAIL, "session is never established via /v1/auth/session"

    # The auth SDK must be declared.
    pubspec = (CLIENT / "pubspec.yaml").read_text(encoding="utf-8")
    if "supabase_flutter" not in pubspec:
        return FAIL, "auth SDK missing from pubspec"

    return PASS, "token source, sign-in and session establishment present"


def check_vision_inert() -> tuple[str, str]:
    """Vision capabilities must remain denied for the beta."""
    source = (API / "app" / "permissions" / "capabilities.py").read_text(
        encoding="utf-8"
    )
    if "CAMERA" not in source or "SCREEN_VISION" not in source:
        return FAIL, "vision capabilities missing from the registry"
    inert = "UNAVAILABLE_CAPABILITIES" in source or "available" in source
    return (PASS, "declared and inert") if inert else (
        FAIL,
        "no inertness marker found",
    )


def check_tool_registry_scope() -> tuple[str, str]:
    """Exactly one tool ships in the beta; anything else is unfrozen scope."""
    source = (API / "app" / "tools" / "registry.py").read_text(encoding="utf-8")
    body = source[source.index("def build_registry") :]
    count = body.count(".register(")
    return (PASS, f"{count} tool registered") if count == 1 else (
        FAIL,
        f"{count} tools registered; MVP scope is 1",
    )


def check_toolchain(name: str, command: list[str]) -> tuple[str, str]:
    # A tool installed next to the interpreter running this checklist (the
    # project venv) counts as installed even when the venv is not on PATH --
    # the usual case on Windows, where nothing activates it.
    beside = Path(sys.executable).with_name(command[0])
    for candidate in (beside, beside.with_suffix(".exe")):
        if candidate.exists():
            command = [str(candidate), *command[1:]]
            break
    try:
        # Tool output is UTF-8 whatever the console code page is; decoding it
        # with the locale default (cp1250 on a Hungarian Windows) kills the
        # reader thread and leaves stdout None.
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
    except FileNotFoundError:
        return SKIP, f"{name} not installed"
    except subprocess.TimeoutExpired:
        return FAIL, f"{name} timed out"
    return (PASS, "") if result.returncode == 0 else (FAIL, result.stdout[-300:])


# ---------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", default="staging", choices=["staging", "production"])
    args = parser.parse_args()

    gate("python compiles")(check_compile)
    gate("internal imports resolve")(check_imports)
    gate(f"configuration complete for {args.env}")(lambda: check_config(args.env))
    gate(f"{args.env} deployment template deployable")(
        lambda: check_deployment_template(args.env)
    )
    gate("production template deployable")(
        lambda: check_deployment_template("production")
    )
    gate("no server secret in client source")(check_secrets_scope)
    gate("secret scan")(check_secret_scan)
    gate("migrations ordered")(check_migrations)
    gate("migrations append-only")(check_migrations_are_append_only)
    gate("client authenticates")(check_client_auth)
    gate("vision inert")(check_vision_inert)
    gate("tool scope frozen")(check_tool_registry_scope)
    gate("pytest")(lambda: check_toolchain("pytest", ["pytest", "-q", str(API)]))
    gate("ruff")(lambda: check_toolchain("ruff", ["ruff", "check", str(API)]))
    gate("mypy")(lambda: check_toolchain("mypy", ["mypy", str(API / "app")]))
    gate("flutter analyze")(
        lambda: check_toolchain("flutter", ["flutter", "analyze", str(CLIENT)])
    )

    width = max(len(name) for name, _, _ in results)
    print(f"\nPulse private beta release checklist — target: {args.env}\n")
    for name, status, detail in results:
        print(f"  [{status}] {name.ljust(width)}  {detail}")

    failed = [name for name, status, _ in results if status == FAIL]
    skipped = [name for name, status, _ in results if status == SKIP]
    print(
        f"\n  {sum(1 for _, s, _ in results if s == PASS)} passed, "
        f"{len(failed)} failed, {len(skipped)} skipped"
    )
    if skipped:
        print(f"  skipped (tooling absent): {', '.join(skipped)}")
    if failed:
        print(f"  FAILED: {', '.join(failed)}")
        return 1
    print("\n  Checklist passes. Skipped gates are unverified, not satisfied.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
