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
# `flutter create` declares INTERNET only in the debug and profile manifests
# (it is what lets a debug build talk to the Flutter tool), so a release build
# has no network access until the main manifest declares it. The folder the
# manifest lives in is not committed -- a permission added by hand there
# survives exactly until the next bootstrap. The committed source of truth is
# scripts/android_manifest_permissions.xml, and this step applies it.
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

# Digital assistant role (M12.1)
#
# The Kotlin services, the MainActivity that reports an assistant launch to
# Dart, and the <voice-interaction-service> resource live as templates under
# scripts/android/ because the generated android/ tree is not committed. They
# are copied on every bootstrap (the templates are the source of truth), and
# the <service> declarations are inserted into the manifest once.
apply_android_assistant() {
  local manifest="android/app/src/main/AndroidManifest.xml"
  local fragment="$ROOT/scripts/android_manifest_services.xml"
  local templates="$ROOT/scripts/android"
  local kotlin="android/app/src/main/kotlin/com/example/pulse_client"

  if [ ! -f "$manifest" ]; then
    echo "Expected $manifest after flutter create; not found." >&2
    return 1
  fi
  if [ ! -d "$templates/assist" ] || [ ! -f "$fragment" ]; then
    echo "Missing assistant templates under $templates or $fragment." >&2
    return 1
  fi

  mkdir -p "$kotlin/assist" "android/app/src/main/res/xml"
  cp "$templates/assist/"*.kt "$kotlin/assist/"
  cp "$templates/MainActivity.kt" "$kotlin/MainActivity.kt"
  cp "$templates/res/xml/voice_interaction_service.xml" "android/app/src/main/res/xml/"
  echo "    copied: assistant services, MainActivity, voice_interaction_service.xml"

  if grep -q 'PulseVoiceInteractionService' "$manifest"; then
    echo "    already declared: assistant services"
    return 0
  fi
  # XML comments and blank lines of the fragment are dropped; the elements go
  # in verbatim, before </application>. Through a temporary file for the same
  # reason as apply_android_permissions.
  awk -v fragment="$fragment" '
    /<\/application>/ && !inserted {
      while ((getline line < fragment) > 0) {
        if (incomment) { if (line ~ /-->/) incomment = 0; continue }
        if (line ~ /<!--/) { if (line !~ /-->/) incomment = 1; continue }
        if (line ~ /^[[:space:]]*$/) continue
        print line
      }
      close(fragment)
      inserted = 1
    }
    { print }
  ' "$manifest" > "$manifest.tmp"
  mv "$manifest.tmp" "$manifest"
  echo "    added: assistant services"
}

echo "==> Applying Android permissions"
apply_android_permissions

# Package visibility (M12.2): the <queries> block goes before <application>
# when the manifest has none. Comments of the fragment are dropped.
#
# When the manifest already has a <queries> block -- current Flutter templates
# declare PROCESS_TEXT in one -- the fragment is merged into it instead: each
# <intent> is added before </queries> unless the block already names that
# intent's first action. Skipping the fragment whenever a block exists would
# silently drop the intents Pulse needs, and on Android 11+ that hides every
# other app. Idempotent: a second run adds nothing.
merge_android_queries() {
  local manifest="$1" fragment="$2" line key block current=""

  # One <intent> element per record, closed by a line holding only "@@".
  while IFS= read -r line || [ -n "$line" ]; do
    if [ "$line" = "@@" ]; then
      # sed quits after the first action; no pipe is closed early, which under
      # `set -o pipefail` would turn a match into a failure.
      key="$(sed -n '/<action android:name=/{s/.*<action android:name="\([^"]*\)".*/\1/p;q;}' <<<"$current")"
      block="$(awk '/<queries>/ { f = 1 } f { print } /<\/queries>/ { f = 0 }' "$manifest")"
      if [ -n "$key" ] && grep -q "android:name=\"$key\"" <<<"$block"; then
        echo "    already present in <queries>: $key"
      else
        # ENVIRON, not awk -v: a multi-line -v value is an error in BSD awk.
        ENTRY="$current" awk '
          /<\/queries>/ && !inserted { printf "%s", ENVIRON["ENTRY"]; inserted = 1 }
          { print }
        ' "$manifest" > "$manifest.tmp"
        mv "$manifest.tmp" "$manifest"
        echo "    added to <queries>: ${key:-intent}"
      fi
      current=""
    else
      current="$current$line"$'\n'
    fi
  done < <(
    awk '
      incomment { if ($0 ~ /-->/) incomment = 0; next }
      /<!--/ { if ($0 !~ /-->/) incomment = 1; next }
      /<intent>/ { initem = 1 }
      initem { buf = buf $0 "\n" }
      /<\/intent>/ && initem { printf "%s@@\n", buf; buf = ""; initem = 0 }
    ' "$fragment"
  )
}

apply_android_queries() {
  local manifest="android/app/src/main/AndroidManifest.xml"
  local fragment="$ROOT/scripts/android_manifest_queries.xml"

  if [ ! -f "$manifest" ]; then
    echo "Expected $manifest after flutter create; not found." >&2
    return 1
  fi
  if [ ! -f "$fragment" ]; then
    echo "Missing $fragment." >&2
    return 1
  fi
  if grep -q '<queries>' "$manifest"; then
    merge_android_queries "$manifest" "$fragment"
    return $?
  fi
  awk -v fragment="$fragment" '
    /<application/ && !inserted {
      while ((getline line < fragment) > 0) {
        if (incomment) { if (line ~ /-->/) incomment = 0; continue }
        if (line ~ /<!--/) { if (line !~ /-->/) incomment = 1; continue }
        if (line ~ /^[[:space:]]*$/) continue
        print line
      }
      close(fragment)
      inserted = 1
    }
    { print }
  ' "$manifest" > "$manifest.tmp"
  mv "$manifest.tmp" "$manifest"
  echo "    added: <queries>"
}

echo "==> Applying Android assistant role"
apply_android_assistant

echo "==> Applying Android package visibility"
apply_android_queries

# Pulse's own reminders (Step 3): the Kotlin scheduler and its two receivers
# live as templates under scripts/android/reminders/. They are copied on every
# bootstrap, and the <receiver> declarations are inserted into the manifest
# once. This is a step of its own rather than part of apply_android_assistant,
# which returns early when the assistant services are already declared.
apply_android_reminders() {
  local manifest="android/app/src/main/AndroidManifest.xml"
  local fragment="$ROOT/scripts/android_manifest_reminders.xml"
  local templates="$ROOT/scripts/android/reminders"
  local kotlin="android/app/src/main/kotlin/com/example/pulse_client"

  if [ ! -f "$manifest" ]; then
    echo "Expected $manifest after flutter create; not found." >&2
    return 1
  fi
  if [ ! -d "$templates" ] || [ ! -f "$fragment" ]; then
    echo "Missing reminder templates under $templates or $fragment." >&2
    return 1
  fi

  mkdir -p "$kotlin/reminders"
  cp "$templates/"*.kt "$kotlin/reminders/"
  echo "    copied: reminder scheduler and receivers"

  if grep -q 'reminders.ReminderReceiver' "$manifest"; then
    echo "    already declared: reminder receivers"
    return 0
  fi
  # Same insertion as apply_android_assistant: comments and blank lines of the
  # fragment are dropped, the elements go in verbatim before </application>.
  awk -v fragment="$fragment" '
    /<\/application>/ && !inserted {
      while ((getline line < fragment) > 0) {
        if (incomment) { if (line ~ /-->/) incomment = 0; continue }
        if (line ~ /<!--/) { if (line !~ /-->/) incomment = 1; continue }
        if (line ~ /^[[:space:]]*$/) continue
        print line
      }
      close(fragment)
      inserted = 1
    }
    { print }
  ' "$manifest" > "$manifest.tmp"
  mv "$manifest.tmp" "$manifest"
  echo "    added: reminder receivers"
}

echo "==> Applying Android reminders"
apply_android_reminders

# Deep link for the e-mail confirmation link (sign-up). The intent-filter and
# the Flutter deep-link switch go inside MainActivity's <activity>, once.
apply_android_deeplink() {
  local manifest="android/app/src/main/AndroidManifest.xml"
  local fragment="$ROOT/scripts/android_manifest_deeplink.xml"

  if [ ! -f "$manifest" ]; then
    echo "Expected $manifest after flutter create; not found." >&2
    return 1
  fi
  if [ ! -f "$fragment" ]; then
    echo "Missing $fragment." >&2
    return 1
  fi
  if grep -q 'android:scheme="pulseapp"' "$manifest"; then
    echo "    already declared: auth deep link"
    return 0
  fi
  awk -v fragment="$fragment" '
    /<\/activity>/ && !inserted {
      while ((getline line < fragment) > 0) {
        if (incomment) { if (line ~ /-->/) incomment = 0; continue }
        if (line ~ /<!--/) { if (line !~ /-->/) incomment = 1; continue }
        if (line ~ /^[[:space:]]*$/) continue
        print line
      }
      close(fragment)
      inserted = 1
    }
    { print }
  ' "$manifest" > "$manifest.tmp"
  mv "$manifest.tmp" "$manifest"
  echo "    added: auth deep link"
}

echo "==> Applying Android auth deep link"
apply_android_deeplink

# Gradle: a compileSdk floor for plugin modules. `flutter create` generates
# android/build.gradle.kts and may write it again on a later bootstrap, so the
# block is re-applied here rather than kept by hand. Inserted before the
# `subprojects { project.evaluationDependsOn(":app") }` block (the override must
# be registered first), once, and recognised by the marker on its first line.
apply_android_gradle() {
  local gradle="android/build.gradle.kts"
  local fragment="$ROOT/scripts/android_gradle_compile_sdk.kts"

  if [ ! -f "$gradle" ]; then
    echo "Expected $gradle after flutter create; not found." >&2
    return 1
  fi
  if [ ! -f "$fragment" ]; then
    echo "Missing $fragment." >&2
    return 1
  fi
  if grep -q '// pulse: raise every Android library module' "$gradle"; then
    echo "    already present: compileSdk floor"
    return 0
  fi
  if ! grep -q 'evaluationDependsOn' "$gradle"; then
    echo "No evaluationDependsOn block in $gradle; cannot place the compileSdk floor." >&2
    return 1
  fi
  # A line holding "subprojects {" is kept back until the next line shows
  # whether it opens the evaluationDependsOn block; only then is the fragment
  # printed ahead of it.
  awk -v fragment="$fragment" '
    held != "" {
      if ($0 ~ /evaluationDependsOn/ && !inserted) {
        while ((getline line < fragment) > 0) print line
        close(fragment)
        inserted = 1
      }
      print held
      held = ""
    }
    /^subprojects[[:space:]]*\{[[:space:]]*$/ { held = $0; next }
    { print }
    END { if (held != "") print held }
  ' "$gradle" > "$gradle.tmp"
  if ! grep -q '// pulse: raise every Android library module' "$gradle.tmp"; then
    echo "Could not place the compileSdk floor in $gradle." >&2
    return 1
  fi
  mv "$gradle.tmp" "$gradle"
  echo "    added: compileSdk floor"
}

echo "==> Applying Android Gradle compileSdk floor"
apply_android_gradle

# Insecure HTTP is disabled by default on Android, which blocks a
# development build from reaching the local API and the voice socket.
# Kept in its own script so it can be re-applied to an existing android/
# folder without regenerating the platform scaffolding.
echo "==> Applying debug network policy"
bash "$ROOT/scripts/android_debug_network_policy.sh"

# Release identity: the Play Store application id, the app's name and signing
# with the upload key from android/key.properties (kept outside the repository).
# Its own script so it can be re-applied to an existing android/ folder.
echo "==> Applying Android release identity"
bash "$ROOT/scripts/android_release_identity.sh"

echo "==> Fetching packages"
flutter pub get

[ -f .env ] || cp .env.example .env
echo "Client ready."
