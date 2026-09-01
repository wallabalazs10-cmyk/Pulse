#!/usr/bin/env bash
# Prepare a local development environment from a clean checkout.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> Python environment"
cd "$ROOT/services/pulse_api"
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e ".[dev]"
[ -f .env ] || cp .env.example .env
deactivate

echo "==> Flutter client"
"$ROOT/scripts/bootstrap_client.sh"

echo
echo "Done. Next:"
echo "  scripts/dev_api.sh     # start the API on :8000"
echo "  scripts/verify.sh      # run every check"
