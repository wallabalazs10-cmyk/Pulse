#!/usr/bin/env bash
# Offline secret scan. CI additionally runs gitleaks.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

status=0

echo "==> Checking for committed .env files"
if find . -name ".env" -not -path "./.git/*" -not -name ".env.example" | grep -q .; then
  echo "FAIL: a real .env file is present in the tree" >&2
  status=1
fi

echo "==> Checking for credential-shaped strings"
# Known provider key prefixes and private key headers.
patterns='sk-[A-Za-z0-9]\{20,\}|sk_live_[A-Za-z0-9]\{16,\}|xoxb-[A-Za-z0-9-]\{20,\}|eyJhbGciOi[A-Za-z0-9_-]\{20,\}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]\{16\}'
if grep -rInE --exclude-dir=.git --exclude-dir=.venv --exclude-dir=build \
     --exclude-dir=.dart_tool --exclude=check_secrets.sh "$patterns" . ; then
  echo "FAIL: credential-shaped string found" >&2
  status=1
fi

echo "==> Checking client for provider keys"
if grep -rInE --exclude-dir=build --exclude-dir=.dart_tool \
     'ANTHROPIC_API_KEY|OPENAI_API_KEY|ELEVENLABS_API_KEY|TAVILY_API_KEY|SERVICE_ROLE' \
     apps/ 2>/dev/null | grep -v '\.env\.example' | grep -q .; then
  echo "FAIL: provider key reference found in client code" >&2
  status=1
fi

echo "==> Checking committed templates for non-placeholder values"
for template in services/pulse_api/.env.example \
                apps/pulse_client/.env.example \
                infrastructure/environments/*.env.example; do
  [ -f "$template" ] || continue
  # Any value that is not empty, a known placeholder, or an obvious
  # your-*/replace-me/injected-by-platform marker is treated as suspicious.
  if grep -vE '^\s*(#|$)' "$template" \
     | grep -E '=.+' \
     | grep -vE '=(|replace-me|injected-by-platform|development|staging|production|DEBUG|INFO|true|false|claude|openai|elevenlabs|tavily|text-embedding-3-small|eleven_flash_v2_5|scribe_v2_realtime|1536|1|10|600|30|authenticated|1024|5|1|10)$' \
     | grep -vE 'your-|replace-me|injected-by-platform|localhost|127\.0\.0\.1|10\.0\.2\.2' ; then
    echo "FAIL: non-placeholder value in $template" >&2
    status=1
  fi
done

echo "==> Checking client build configuration"
for cfg in apps/pulse_client/config/*.json; do
  [ -f "$cfg" ] || continue
  if grep -qE '"(SUPABASE|ANTHROPIC|OPENAI|VOICE|KNOWLEDGE|DATABASE|MODEL|EMBEDDING|OTEL|APP_ENV)' "$cfg"; then
    echo "FAIL: server-only configuration in $cfg" >&2
    status=1
  fi
done

if [ "$status" -eq 0 ]; then
  echo "Secret scan clean."
fi
exit "$status"
