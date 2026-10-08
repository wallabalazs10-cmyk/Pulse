"""One-shot diagnostic: list the Anthropic model ids this key may use.

Why: the voice turn fails because Anthropic returns HTTP 400 for the configured
ANTHROPIC_MODEL. This prints the model ids the account can actually use, so the
correct value can be set in services/pulse_api/.env. The API key is read from
that .env and is NEVER printed.

Run with the project venv, from the repo root:

    services\\pulse_api\\.venv\\Scripts\\python.exe scripts\\list_models.py
"""

from __future__ import annotations

import pathlib
import sys

import httpx

API_BASE = "https://api.anthropic.com"
API_VERSION = "2023-06-01"


def _read_env_value(env_path: pathlib.Path, key: str) -> str:
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        if name.strip() == key:
            return value.strip().strip('"').strip("'")
    return ""


def main() -> int:
    env_path = pathlib.Path(__file__).resolve().parents[1] / "services" / "pulse_api" / ".env"
    if not env_path.is_file():
        print(f"Could not find {env_path}", file=sys.stderr)
        return 1

    api_key = _read_env_value(env_path, "ANTHROPIC_API_KEY")
    configured = _read_env_value(env_path, "ANTHROPIC_MODEL")
    if not api_key:
        print("ANTHROPIC_API_KEY is empty in .env", file=sys.stderr)
        return 1

    headers = {"x-api-key": api_key, "anthropic-version": API_VERSION}
    ids: list[str] = []
    params: dict[str, str] = {"limit": "100"}
    with httpx.Client(timeout=20.0) as client:
        while True:
            resp = client.get(f"{API_BASE}/v1/models", headers=headers, params=params)
            if resp.status_code != 200:
                # Print status + provider error type/message only; never the key.
                try:
                    err = resp.json().get("error", {})
                    detail = f"{err.get('type')}: {err.get('message')}"
                except ValueError:
                    detail = resp.text[:300]
                print(f"GET /v1/models -> HTTP {resp.status_code}: {detail}", file=sys.stderr)
                return 2
            body = resp.json()
            for item in body.get("data", []):
                ids.append(str(item.get("id")))
            if body.get("has_more") and body.get("last_id"):
                params["after_id"] = str(body["last_id"])
                continue
            break

    print(f"Configured ANTHROPIC_MODEL = {configured!r}")
    print(f"Valid: {'YES' if configured in ids else 'NO -- this is the 400 cause'}")
    print(f"\n{len(ids)} model id(s) this key may use:")
    for mid in ids:
        print(f"  {mid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
