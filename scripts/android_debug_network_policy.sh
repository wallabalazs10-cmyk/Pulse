#!/usr/bin/env bash
# Apply the debug-only Android network policy to the generated android/ folder.
#
# Flutter disables insecure HTTP on Android by default, so a development build
# cannot reach http://10.0.2.2:8000 -- neither the REST API nor the voice
# WebSocket. This installs a network security config into the DEBUG source set
# only, which is what lets a development build talk to a local backend.
#
# Split out of bootstrap_client.sh so it can be run on its own. The android/
# folder is generated and not committed, but regenerating it is not free: it
# also regenerates windows/ and resets android/gradle.properties, which on this
# machine carries tuned Gradle heap settings. A config change of this size
# should not cost a full regeneration, so this script patches in place and
# never calls `flutter create`.
#
# Idempotent: a manifest that already names a network security config is left
# alone, so bootstrapping twice does not produce two <application> elements.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/apps/pulse_client"

readonly MANIFEST="android/app/src/debug/AndroidManifest.xml"
readonly CONFIG_DIR="android/app/src/debug/res/xml"
readonly CONFIG="$CONFIG_DIR/network_security_config.xml"
readonly SOURCE="$ROOT/scripts/android_debug_network_security_config.xml"

if [ ! -f "$MANIFEST" ]; then
  echo "Expected $MANIFEST. Run scripts/bootstrap_client.sh first." >&2
  exit 1
fi
if [ ! -f "$SOURCE" ]; then
  echo "Missing $SOURCE." >&2
  exit 1
fi

mkdir -p "$CONFIG_DIR"
cp "$SOURCE" "$CONFIG"
echo "    wrote: $CONFIG"

if grep -q 'networkSecurityConfig' "$MANIFEST"; then
  echo "    already referenced: networkSecurityConfig"
  exit 0
fi

# Inserted before </manifest>. The debug manifest has no <application> element
# of its own; the merger folds these attributes into the main one for debug
# builds, leaving release and profile untouched. Written through a temporary
# file rather than `sed -i`, whose in-place flag differs between GNU sed and
# the BSD sed on macOS.
awk '
  /<\/manifest>/ && !inserted {
    print "    <application"
    print "        android:networkSecurityConfig=\"@xml/network_security_config\" />"
    inserted = 1
  }
  { print }
' "$MANIFEST" > "$MANIFEST.tmp"
mv "$MANIFEST.tmp" "$MANIFEST"
echo "    added: android:networkSecurityConfig to the debug manifest"
