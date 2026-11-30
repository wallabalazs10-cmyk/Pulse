#!/usr/bin/env bash
# Give the generated android/ folder its release identity: the Play Store
# application id, the name the phone shows, and signing with the upload key.
#
# `flutter create` generates com.example.pulse_client, the label "pulse_client"
# and a release build signed with the debug key. None of that can go to the
# Play Store, and the android/ folder is generated rather than committed, so a
# change made by hand there lasts only until the next bootstrap. This script is
# the reviewable source of truth for all three.
#
#   * applicationId     hu.pulseapp.pulse. It differs from `namespace` on
#                       purpose: the namespace is the Kotlin package of the
#                       source tree (the templates under scripts/android/ live in
#                       com.example.pulse_client), the applicationId is the
#                       identity the store and the phone see.
#   * app label         "Pulse" instead of "pulse_client".
#   * release signing   with the upload key named in android/key.properties
#                       (storePassword, keyPassword, keyAlias, storeFile). That
#                       file and the .jks it points to stay OUTSIDE the
#                       repository. Without key.properties the release build
#                       falls back to the debug key, which is fine on a phone
#                       and useless for the store, so a phone build keeps
#                       working on a machine that has no upload key.
#
# Patches in place and never calls `flutter create`. Idempotent: each of the
# three is recognised once applied and then left alone.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/apps/pulse_client"

readonly GRADLE="android/app/build.gradle.kts"
readonly MANIFEST="android/app/src/main/AndroidManifest.xml"
readonly APPLICATION_ID="hu.pulseapp.pulse"
readonly APP_LABEL="Pulse"
readonly SIGNING_MARKER="// pulse: upload key"

for file in "$GRADLE" "$MANIFEST"; do
  if [ ! -f "$file" ]; then
    echo "Expected $file. Run scripts/bootstrap_client.sh first." >&2
    exit 1
  fi
done

# -- 1. application id ------------------------------------------------------
if grep -q "^[[:space:]]*applicationId = \"$APPLICATION_ID\"" "$GRADLE"; then
  echo "    already set: applicationId"
else
  if ! grep -q '^[[:space:]]*applicationId[[:space:]]*=' "$GRADLE"; then
    echo "No applicationId in $GRADLE; cannot set it." >&2
    exit 1
  fi
  # The generated TODO above the line asks for exactly this, so it goes.
  awk -v id="$APPLICATION_ID" '
    /TODO: Specify your own unique Application ID/ { next }
    /^[[:space:]]*applicationId[[:space:]]*=/ { sub(/=.*/, "= \"" id "\"") }
    { print }
  ' "$GRADLE" > "$GRADLE.tmp"
  mv "$GRADLE.tmp" "$GRADLE"
  echo "    set: applicationId = $APPLICATION_ID"
fi

# -- 2. app label -----------------------------------------------------------
# Only the generated value is replaced; a label somebody chose is left alone.
if grep -q 'android:label="pulse_client"' "$MANIFEST"; then
  awk -v label="$APP_LABEL" '
    { gsub(/android:label="pulse_client"/, "android:label=\"" label "\"") }
    { print }
  ' "$MANIFEST" > "$MANIFEST.tmp"
  mv "$MANIFEST.tmp" "$MANIFEST"
  echo "    set: app label = $APP_LABEL"
else
  echo "    already set: app label"
fi

# -- 3. release signing -----------------------------------------------------
if grep -q "$SIGNING_MARKER" "$GRADLE"; then
  echo "    already present: release signing"
  exit 0
fi

KEYSTORE_BLOCK="$(cat <<'EOF'
// pulse: upload key for Google Play. It lives OUTSIDE the repository:
// android/key.properties (git-ignored) names the .jks file and holds its
// passwords. Without it the release build falls back to the debug key, which is
// fine on a phone and useless for the store. Written by
// scripts/android_release_identity.sh.
val keystoreProperties = Properties()
val keystorePropertiesFile = rootProject.file("key.properties")
if (keystorePropertiesFile.exists()) {
    FileInputStream(keystorePropertiesFile).use { keystoreProperties.load(it) }
}
EOF
)"

SIGNING_BLOCK="$(cat <<'EOF'
    signingConfigs {
        create("release") {
            if (keystorePropertiesFile.exists()) {
                keyAlias = keystoreProperties["keyAlias"] as String
                keyPassword = keystoreProperties["keyPassword"] as String
                storeFile = file(keystoreProperties["storeFile"] as String)
                storePassword = keystoreProperties["storePassword"] as String
            }
        }
    }

EOF
)"

RELEASE_SIGNING="$(cat <<'EOF'
            // The upload key when key.properties exists, the debug key otherwise.
            signingConfig = if (keystorePropertiesFile.exists()) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
EOF
)"

with_imports=1
if grep -q '^import java.util.Properties' "$GRADLE"; then with_imports=0; fi

# One pass: imports first, the key-properties block right after plugins { },
# the signingConfigs block ahead of buildTypes, and the generated debug-key line
# (with its two TODO comments) replaced. Blocks travel through ENVIRON, not
# awk -v: a multi-line -v value is an error in BSD awk.
if ! KEYSTORE_BLOCK="$KEYSTORE_BLOCK" SIGNING_BLOCK="$SIGNING_BLOCK" \
  RELEASE_SIGNING="$RELEASE_SIGNING" awk -v with_imports="$with_imports" '
    BEGIN {
      if (with_imports == 1) {
        print "import java.io.FileInputStream"
        print "import java.util.Properties"
        print ""
      }
    }
    /^plugins[[:space:]]*\{/ { in_plugins = 1 }
    in_plugins && /^\}/ {
      print
      print ""
      print ENVIRON["KEYSTORE_BLOCK"]
      in_plugins = 0
      keystore_done = 1
      next
    }
    /^[[:space:]]*buildTypes[[:space:]]*\{/ && !signing_done {
      print ENVIRON["SIGNING_BLOCK"]
      signing_done = 1
    }
    /TODO: Add your own signing config/ { next }
    /Signing with the debug keys for now/ { next }
    /signingConfig = signingConfigs\.getByName\("debug"\)/ && !release_done {
      print ENVIRON["RELEASE_SIGNING"]
      release_done = 1
      next
    }
    { print }
    END { if (!(keystore_done && signing_done && release_done)) exit 3 }
  ' "$GRADLE" > "$GRADLE.tmp"; then
  rm -f "$GRADLE.tmp"
  echo "Could not place the release signing in $GRADLE (the generated layout" >&2
  echo "changed?). The signing was not applied; the file was left as it was." >&2
  exit 1
fi
mv "$GRADLE.tmp" "$GRADLE"
echo "    added: release signing from android/key.properties"
