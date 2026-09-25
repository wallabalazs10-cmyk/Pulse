#!/usr/bin/env bash
# Tunnel the emulator's localhost:8000 to the host's localhost:8000 over adb.
#
# Why this exists
# ---------------
# A development build talks to the Pulse API over cleartext on the host. The
# usual way to reach the host from an Android emulator is the alias 10.0.2.2,
# which is routed by the emulator's user-mode network stack. That stack can
# come up degraded after a quick-boot snapshot is restored: 10.0.2.2 (and DNS)
# stop routing even though the same AVD worked before the snapshot was saved,
# and the only visible symptom is that *every* connection to the host fails --
# in the app and in the emulator's own browser alike.
#
# `adb reverse` sidesteps that entirely. It forwards a guest port to a host
# port over the adb channel (which is already up -- the app installed and ran),
# so guest 127.0.0.1:8000 reaches host 127.0.0.1:8000 without touching the
# emulator's NAT. config/local.json points the build at 127.0.0.1:8000 to use
# it. This is the robust local-dev path; 10.0.2.2 remains valid when the NAT is
# healthy (see config/development.json).
#
# adb reverse bindings are per-device and cleared on emulator restart, so run
# this once after each emulator boot, before (or alongside) `flutter run`.
set -euo pipefail

PORT="${PULSE_API_PORT:-8000}"

# Find adb: PATH first, then ANDROID_HOME / the default Windows SDK location.
if command -v adb >/dev/null 2>&1; then
  ADB="adb"
elif [ -n "${ANDROID_HOME:-}" ] && [ -x "$ANDROID_HOME/platform-tools/adb" ]; then
  ADB="$ANDROID_HOME/platform-tools/adb"
elif [ -x "$HOME/AppData/Local/Android/Sdk/platform-tools/adb.exe" ]; then
  ADB="$HOME/AppData/Local/Android/Sdk/platform-tools/adb.exe"
else
  echo "adb not found. Add platform-tools to PATH or set ANDROID_HOME." >&2
  exit 1
fi

# Require exactly one running device/emulator, so the reverse lands where meant.
devices="$("$ADB" devices | awk 'NR>1 && $2=="device" {print $1}')"
count="$(printf '%s\n' "$devices" | grep -c . || true)"
if [ "$count" -eq 0 ]; then
  echo "No running emulator/device. Start Pulse_Android_API34 first." >&2
  exit 1
fi
if [ "$count" -gt 1 ]; then
  echo "More than one device attached; refusing to guess:" >&2
  printf '  %s\n' $devices >&2
  echo "Set ANDROID_SERIAL to the emulator and re-run." >&2
  exit 1
fi

"$ADB" reverse "tcp:$PORT" "tcp:$PORT"
echo "==> adb reverse tcp:$PORT -> host tcp:$PORT  (device: $devices)"
echo "    The app can now reach the backend at http://127.0.0.1:$PORT"
echo "    Re-run this after every emulator restart."
