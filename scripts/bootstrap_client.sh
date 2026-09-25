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

# --------------------------------------------------------------------------
# Android permissions
#
# `flutter create` writes a manifest with INTERNET and nothing else, and the
# folder it writes it into is not committed -- so a permission added by hand
# there survives exactly until the next bootstrap. The committed source of
# truth is scripts/android_manifest_permissions.xml, and this step applies it.
#
# Idempotent by construction: a permission already present in the manifest is
# skipped, so running the bootstrap twice inserts it once. That matters because
# a duplicated <uses-permission> is not a build error -- it is a file that
# quietly grows every time someone regenerates the project.
# --------------------------------------------------------------------------
apply_android_permissions() {
  local manifest="android/app/src/main/AndroidManifest.xml"
  local fragment="$ROOT/scripts/android_manifest_permissions.xml"

  if [ ! -f "$manifest" ]; then
    echo "Expected $manifest after flutter create; not found." >&2
    return 1
  fi
  if [ ! -f "$fragment" ]; then
    echo "Missing $fragment." >&2
    return 1
  fi

  local line name
  while IFS= read -r line || [ -n "$line" ]; do
    name="$(printf '%s' "$line" | sed -n 's/.*android:name="\([^"]*\)".*/\1/p')"
    # Comments, blank lines and anything without a name attribute are skipped.
    [ -n "$name" ] || continue

    if grep -q "$name" "$manifest"; then
      echo "    already present: $name"
      continue
    fi

    # Inserted before <application, which is where a manifest's permissions
    # belong and where the generated file always has one. Written through a
    # temporary file rather than `sed -i`, whose in-place flag differs between
    # GNU sed and the BSD sed on macOS.
    awk -v entry="$line" '
      /<application/ && !inserted { print "    " entry; inserted = 1 }
      { print }
    ' "$manifest" > "$manifest.tmp"
    mv "$manifest.tmp" "$manifest"
    echo "    added: $name"
  done < "$fragment"
}

echo "==> Applying Android permissions"
apply_android_permissions

# Insecure HTTP is disabled by default on Android, which blocks a
# development build from reaching the local API and the voice socket.
# Kept in its own script so it can be re-applied to an existing android/
# folder without regenerating the platform scaffolding.
echo "==> Applying debug network policy"
bash "$ROOT/scripts/android_debug_network_policy.sh"

echo "==> Fetching packages"
flutter pub get

[ -f .env ] || cp .env.example .env
echo "Client ready."
