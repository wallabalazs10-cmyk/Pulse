# Pulse Environments

How Pulse is configured across development, staging and production, which
variables exist, and which of them are server-only.

> **The single rule everything else follows:** the Flutter client holds no
> provider API keys and no database credentials. It talks only to the Pulse API.
> Every credential lives in the backend process, injected by the platform.

---

## 1. The three environments

| | Development | Staging | Production |
|---|---|---|---|
| Runs on | Your machine | Railway | Railway |
| `APP_ENV` | `development` | `staging` | `production` |
| Supabase project | Dedicated dev project | Dedicated staging project | Production project |
| Secrets from | Local `.env` (git-ignored) | Railway variables | Railway variables |
| API docs (`/docs`) | Enabled | Disabled | Disabled |
| `LOG_LEVEL=DEBUG` | Allowed | Allowed | **Rejected at startup** |
| Client API endpoint | Local only | https required | https required |
| Purpose | Rapid iteration, local mocks | Production-like integrations, automated tests, security checks | Restricted credentials, monitoring, backups, rate limits, incident response |

Each environment has its **own** Supabase project. They are never shared, and a
migration is applied to development, then staging, then production — never
directly to production.

---

## 2. Configuration is validated at startup

The API resolves and validates configuration when the application is created,
so a misconfigured deployment fails immediately and visibly instead of failing
on the first request.

Three classes of failure:

**Missing required variables.** Each environment declares what it needs. The
error lists the variable names.

```
ConfigurationError: Missing required configuration for APP_ENV=production.
Variables: DATABASE_URL, SUPABASE_SERVICE_ROLE_KEY, SUPABASE_URL.
```

**Invalid values.** An unknown `APP_ENV`, an unknown `LOG_LEVEL`, `DEBUG`
logging in production, or a non-https endpoint in production.

**Wrong environment targeted.** See §5.

Errors name the **variable**, never the value. Secrets are held as
`SecretStr`, so they cannot be printed by `repr()`, by logging, or by
`model_dump()`. `Settings.safe_summary()` reports secrets as presence
booleans and is what gets logged at startup.

---

## 3. Variable reference

Every variable is declared in `services/pulse_api/app/common/env_registry.py`,
which records its scope, whether it is secret, and which environments require
it. Names follow Repository & Implementation Blueprint §20.

### Server-only — backend process, never the client

| Variable | Secret | Required in | Owner |
|---|---|---|---|
| `APP_ENV` | | all | TASK 02 |
| `LOG_LEVEL` | | — | TASK 02 |
| `PRODUCTION_PROJECT_REFS` | | — | TASK 02 |
| `SUPABASE_URL` | | production | TASK 03 |
| `SUPABASE_ANON_KEY` | ✔ | production | TASK 03 |
| `SUPABASE_SERVICE_ROLE_KEY` | ✔ | production | TASK 03 |
| `SUPABASE_JWT_JWKS_URL` | | — | TASK 04 |
| `DATABASE_URL` | ✔ | production | TASK 03 |
| `MODEL_PROVIDER_PRIMARY` | | — | TASK 07-A |
| `MODEL_PROVIDER_SECONDARY` | | — | TASK 07-A |
| `ANTHROPIC_API_KEY` | ✔ | — | TASK 07-A |
| `EMBEDDING_PROVIDER` | | — | TASK 07-B |
| `EMBEDDING_MODEL` | | — | TASK 07-B |
| `EMBEDDING_DIMENSIONS` | | — | TASK 07-B |
| `OPENAI_API_KEY` | ✔ | — | TASK 07-B |
| `VOICE_STT_PROVIDER` | | — | TASK 10 |
| `VOICE_STT_MODEL` | | — | TASK 10 |
| `VOICE_STT_API_KEY` | ✔ | — | TASK 10 |
| `VOICE_TTS_PROVIDER` | | — | TASK 10 |
| `VOICE_TTS_MODEL` | | — | TASK 10 |
| `VOICE_TTS_API_KEY` | ✔ | — | TASK 10 |
| `KNOWLEDGE_PROVIDER` | | — | TASK 16 |
| `KNOWLEDGE_API_KEY` | ✔ | — | TASK 16 |
| `OTEL_ENDPOINT` | | — | TASK 23 |
| `FEATURE_VISION` | | — | TASK 02 |
| `FEATURE_ACTIONS` | | — | TASK 02 |
| `FEATURE_AUTO_MEMORY` | | — | TASK 02 |
| `BETA_PAUSED` | | — | BETA |
| `USAGE_DAILY_TURNS` | | — | BETA |
| `USAGE_DAILY_DOCUMENTS` | | — | BETA |

`—` in *Required in* means the owning task has not landed yet. That task flips
`required_in` in the registry when it does. Marking a variable as required
before its feature exists would block deploys for no benefit.

**`SUPABASE_ANON_KEY` is server-only in Pulse.** Supabase treats it as a
publishable key, but our architecture gives the client no direct database
access, so there is no reason for it to leave the backend.

### Client-safe — compiled into the app

| Variable | Purpose |
|---|---|
| `PULSE_ENV` | `development` / `staging` / `production` |
| `PULSE_API_BASE_URL` | Base URL of the Pulse API |

Anything compiled into the app is readable by anyone holding the app. Only
non-sensitive values may go here — which is why this list has exactly two
entries and no keys.

### Canonical values

```
MODEL_PROVIDER_PRIMARY=claude
EMBEDDING_PROVIDER=openai
EMBEDDING_MODEL=text-embedding-3-small
EMBEDDING_DIMENSIONS=1536
VOICE_STT_PROVIDER=elevenlabs
VOICE_STT_MODEL=scribe_v2_realtime
VOICE_TTS_PROVIDER=elevenlabs
VOICE_TTS_MODEL=eleven_flash_v2_5
KNOWLEDGE_PROVIDER=tavily
```

`eleven_flash_v2_5`, not `eleven_multilingual_v2`: the latter covers 29
languages and does **not** include Hungarian, which is a canonical MVP language.

`EMBEDDING_DIMENSIONS` is a schema-level commitment. Changing it means
re-embedding every memory and rebuilding the HNSW index.

---

## 4. Local development setup

```bash
./scripts/bootstrap.sh
```

which is equivalent to:

```bash
cd services/pulse_api
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # placeholders only; edit locally as needed

cd ../../apps/pulse_client
flutter create --platforms=android,windows --project-name=pulse_client .
rm -f test/widget_test.dart   # generated boilerplate references MyApp()
flutter pub get
```

Run:

```bash
./scripts/dev_api.sh                                             # API on :8000
cd apps/pulse_client
flutter run --dart-define-from-file=config/development.json      # Android emulator
```

**No credentials are needed to run the project today.** `APP_ENV=development`
requires nothing else. Provider keys become necessary as their tasks land —
TASK 07 for Claude and OpenAI, TASK 10 for ElevenLabs, TASK 16 for Tavily.

Recommended even locally: set `PRODUCTION_PROJECT_REFS` to your production
project ref. That activates the guard in §5 on your own machine, which is where
this class of mistake actually happens.

### Client build configuration

`apps/pulse_client/config/` holds `--dart-define-from-file` inputs:

| File | Committed | Use |
|---|---|---|
| `development.json` | ✔ | Local API, no secrets, safe to commit |
| `staging.json` | git-ignored | Copy from `staging.json.example` |
| `production.json` | git-ignored | Copy from `production.json.example` |

```bash
flutter build apk --dart-define-from-file=config/staging.json
```

**Release identity and signing.** The generated `android/` folder is recreated by
`scripts/bootstrap_client.sh`, so what a store build needs is applied by
`scripts/android_release_identity.sh` (called from the bootstrap, idempotent):
the application id `hu.pulseapp.pulse`, the app name `Pulse`, and release signing
with the upload key. The key is **never** in the repository: `android/key.properties`
(git-ignored) names the `.jks` file and holds its passwords.

```
storePassword=...
keyPassword=...
keyAlias=upload
storeFile=C:/path/outside/the/repo/pulse-upload.jks
```

Without `key.properties` the release build is signed with the debug key, which is
enough for a phone and refused by the Play Store. The Play Store build is an app
bundle:

```bash
flutter build appbundle --dart-define-from-file=config/production.json
```

---

## 5. Development cannot accidentally point at production

Two independent guards, one per side.

**Backend.** Set `PRODUCTION_PROJECT_REFS` to the Supabase project ref(s) that
belong to production. When `APP_ENV` is not `production` and `SUPABASE_URL` or
`DATABASE_URL` resolves to one of them, the service refuses to start:

```
ConfigurationError: APP_ENV=development is pointing at a production project.
Refusing to start. Variables: SUPABASE_URL.
```

The guard is inert until `PRODUCTION_PROJECT_REFS` is set, because without it
the check cannot know which project is production. Set it in development and
staging; leave it empty in production.

**Client.** A `development` build may only target a local or private-network
host (`localhost`, `127.0.0.1`, `10.0.2.2`, `192.168.x.x`, `10.x.x.x`,
`172.16–31.x.x`). Pointing a development build at a public host fails at
startup. To target a deployed environment, set `PULSE_ENV` to what you actually
mean — at which point https becomes mandatory.

---

## 6. Staging setup

Staging exists to be production-like: same shapes, same integrations, separate
data and separate credentials.

1. Create a **dedicated** Supabase staging project. Never point staging at the
   production project.
2. In Railway, create the staging service and set the variables from
   `infrastructure/environments/staging.env.example`. Values are entered in
   Railway, never committed.
3. Set `APP_ENV=staging` and `PRODUCTION_PROJECT_REFS=<production ref>`.
4. Build the client with `config/staging.json` (https endpoint required).

Differences from development: real managed provider integrations rather than
mocks, an https API endpoint, no `/docs`, and CI security checks run against it.

---

## 7. Production configuration requirements

Production adds constraints rather than variables.

**Required before the service will start:** `APP_ENV`, `SUPABASE_URL`,
`SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `DATABASE_URL`.

**Enforced by validation:**

- `LOG_LEVEL` must not be `DEBUG`.
- `SUPABASE_URL` must use https.
- `/docs` and `/openapi.json` are disabled.

**Operational requirements** (MVP Technical Master Specification §25):
restricted credentials with least privilege, monitoring, backups, rate limits,
an incident-response path, reversible deploys, and versioned migrations applied
in a controlled order.

**Credential handling:** production credentials exist only in Railway's
variable store. They are never written to a template, never committed, never
shared with a development machine, and are rotated on any suspected exposure.
`SUPABASE_SERVICE_ROLE_KEY` bypasses Row Level Security — it is restricted to
explicitly privileged server-side operations, and every call site that uses it
must be individually justified.

---

## 8. CI

CI never receives production or staging credentials. The pipeline runs with
`APP_ENV=development` and no provider keys, which is possible because
development requires none.

Enforced on every pull request:

- `scripts/check_secrets.sh` — committed `.env` files, credential-shaped
  strings, provider keys or `SERVICE_ROLE` references in the client.
- `tests/test_environment_separation.py` — no server-only variable appears in
  Flutter source or client build config; templates hold placeholders only; every
  template variable is registered.
- `tests/test_config.py` — required-variable validation, invalid values,
  environment separation, secret masking.

---

## 9. Adding a variable

1. Add an `EnvVar` entry to `app/common/env_registry.py` with its scope,
   secrecy, `required_in` and owning task.
2. Add it to `services/pulse_api/.env.example` and the relevant templates in
   `infrastructure/environments/`, with a placeholder value.
3. If the code reads it, add a field to `Settings` — `SecretStr` when secret.
4. Add it to the table in §3.
5. Run `./scripts/verify.sh`. The separation tests fail if a template variable
   is unregistered or a server-only name reaches the client.
