#!/usr/bin/env bash
# Run every check the CI pipeline runs.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

"$ROOT/scripts/lint.sh"
"$ROOT/scripts/typecheck.sh"
"$ROOT/scripts/test.sh"
"$ROOT/scripts/check_secrets.sh"

echo
echo "All checks passed."
