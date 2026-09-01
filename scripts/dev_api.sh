#!/usr/bin/env bash
# Run the Pulse API locally with reload.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/services/pulse_api"
# shellcheck disable=SC1091
[ -d .venv ] && source .venv/bin/activate
exec uvicorn app.main:app --reload --host 0.0.0.0 --port "${PORT:-8000}"
