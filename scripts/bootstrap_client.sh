#!/usr/bin/env bash
# Generate the Flutter platform scaffolding for Android and Windows.
#
# Platform folders (android/, windows/) are generated rather than committed:
# they are large, toolchain-version-specific and regenerable. Everything
# hand-written -- lib/, test/, pubspec.yaml, analysis_options.yaml -- is in git.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/apps/pulse_client"

if ! command -v flutter >/dev/null 2>&1; then
  echo "flutter not found on PATH. Install the Flutter SDK first." >&2
  exit 1
fi

echo "==> Generating platform scaffolding (android, windows)"
flutter create --platforms=android,windows --project-name=pulse_client .

# flutter create generates test/widget_test.dart when absent. It references
# MyApp(), which this project does not define, and would fail analysis and
# tests. This project never authors that file, so removing it is always safe.
rm -f test/widget_test.dart

echo "==> Fetching packages"
flutter pub get

[ -f .env ] || cp .env.example .env
echo "Client ready."
