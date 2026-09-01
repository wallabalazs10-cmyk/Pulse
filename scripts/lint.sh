#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Use the project virtualenv if one exists, so a single command works after
# ./scripts/bootstrap.sh without the caller having to activate it first.
VENV="$ROOT/services/pulse_api/.venv"
if [ -f "$VENV/bin/activate" ]; then
  # shellcheck disable=SC1091
  . "$VENV/bin/activate"
elif [ -f "$VENV/Scripts/activate" ]; then
  # shellcheck disable=SC1091
  . "$VENV/Scripts/activate"
fi

echo "==> ruff check"
cd "$ROOT/services/pulse_api" && ruff check .
echo "==> ruff format --check"
ruff format --check .

echo "==> flutter analyze"
cd "$ROOT/apps/pulse_client" && flutter analyze
echo "==> dart format --set-exit-if-changed"
dart format --output=none --set-exit-if-changed .
