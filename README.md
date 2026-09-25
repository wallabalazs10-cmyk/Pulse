# Pulse

Voice-first AI companion. Pulse competes on **continuity and trust**, not raw
model capability: it remembers what you allowed it to remember, keeps context
across sessions and languages, and never accesses anything without a visible,
revocable grant.

> **Status: TASK 30 — MVP Validation.** All 30 MVP tasks implemented.
> Sign-in is now wired (Supabase Auth). End-to-end authentication is **not yet
> verified against a real project**.
> **Cross-device synchronization — the canonical TASK 26 — is NOT implemented.**
> See `docs/verification-debt.md`.
> Repository structure, toolchain, health endpoint, environment strategy, the
> relational schema with row level security, token verification with device
> sessions, Pulse-level authorization, the Brain orchestration skeleton, and
> provider-agnostic model access with the Claude adapter, the conversation turn
> pipeline with SSE streaming, the voice session foundation and the ElevenLabs
> speech adapters, the Embedding Gateway, the memory schema and explicit memory
> operations with semantic retrieval, candidate detection and the context
> engine, live information with freshness enforcement, and the multilingual
> foundation, the tool gateway with its first safe tool, and the Orb and
> conversation UI, the Memory Center, the Permission Center, structured observability, security hardening, failure handling, turn convergence, integration verification, a measured performance pass, a passing release checklist, and MVP validation instrumentation.
>
> Tasks 01–30 are implemented but **not yet verified against a real toolchain,
> database or provider**. See `docs/verification-debt.md`.

---

## Repository layout

```
apps/
  pulse_client/        Flutter client — Android (primary), Windows (secondary)
  pulse_admin/         Reserved, not part of the MVP
services/
  pulse_api/           Python + FastAPI modular monolith
packages/
  contracts/           API + streaming event contracts shared by client & service
  schemas/             Intent, memory, knowledge and tool schemas
  docs/                Cross-package developer documentation
supabase/
  migrations/          SQL migrations — single source of truth for schema
  seed/                Reference data (languages registry)
  config/              Per-environment Supabase configuration
infrastructure/
  environments/        development / staging / production configuration
  deployment/          Railway deployment
  monitoring/          Observability configuration
scripts/               Bootstrap, format, lint, typecheck, test, verify
tests/
  integration/         Cross-module flows          (TASK 27)
  e2e/                 Full user journeys          (TASK 27)
  security/            RLS, permissions, injection (TASK 24)
docs/
  decisions/           ADRs — 0001 is the canonical baseline
```

---

## Prerequisites

| Tool | Version | Needed for |
| --- | --- | --- |
| Python | 3.11+ | Backend |
| Flutter SDK | 3.24+ | Client |
| JDK | 17 | Android build |
| Visual Studio + "Desktop development with C++" | 2022 | Windows build (optional) |

Verify with `python3 --version` and `flutter doctor`.

---

## Quick start

```bash
git clone <repository-url> pulse && cd pulse
./scripts/bootstrap.sh          # Python venv + deps, Flutter platform scaffolding
./scripts/dev_api.sh            # API on http://localhost:8000
```

In a second terminal:

```bash
curl http://localhost:8000/health
# {"status":"ok","service":"pulse-api","version":"0.1.0","environment":"development"}

cd apps/pulse_client
flutter run --dart-define-from-file=config/development.json   # Android emulator
```

The app shows **"Connected to pulse-api"** when it reaches the backend.

> `10.0.2.2` is the Android emulator's alias for your host machine. On a
> physical device use your machine's LAN IP; on Windows desktop use
> `http://localhost:8000`.

> **Emulator can't reach the backend?** If the app (or the emulator's own
> browser) cannot load `http://10.0.2.2:8000/health`, the emulator's user-mode
> network is degraded -- most often after a quick-boot snapshot was restored.
> Use the adb-reverse path instead, which does not depend on that stack:
>
> ```
> scripts/android_dev_forward.sh            # adb reverse tcp:8000 -> host:8000
> flutter run --dart-define-from-file=config/local.json
> ```
>
> `config/local.json` targets `127.0.0.1:8000` for this reason. Re-run the
> script after each emulator restart. Alternatively, cold-boot the AVD
> (`emulator -avd Pulse_Android_API34 -no-snapshot-load`) to rebuild the
> network stack and use `10.0.2.2` again.

**No credentials are required to build or run the project at TASK 01.**

---

## Manual setup

<details>
<summary>Backend</summary>

```bash
cd services/pulse_api
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

API docs at `http://localhost:8000/docs` (development only — disabled in
staging and production).
</details>

<details>
<summary>Client</summary>

```bash
cd apps/pulse_client
flutter create --platforms=android,windows --project-name=pulse_client .
flutter pub get
cp .env.example .env
flutter run
```

Platform folders (`android/`, `windows/`) are **generated, not committed** —
they are large, toolchain-version-specific and fully regenerable. Everything
hand-written (`lib/`, `test/`, `pubspec.yaml`, `analysis_options.yaml`) is in
version control.
</details>

---

## Development commands

| Command | Does |
| --- | --- |
| `./scripts/bootstrap.sh` | Full environment setup from a clean checkout |
| `./scripts/dev_api.sh` | Run the API with reload |
| `./scripts/format.sh` | `ruff format` + `dart format` |
| `./scripts/lint.sh` | `ruff check` + `flutter analyze` + format checks |
| `./scripts/typecheck.sh` | `mypy --strict` |
| `./scripts/test.sh` | `pytest` + `flutter test` |
| `./scripts/check_secrets.sh` | Offline secret scan |
| `./scripts/verify.sh` | Everything CI runs |

Run `./scripts/verify.sh` before opening a pull request.

---

## Configuration

Configuration is separated from code and validated at startup. A missing or
invalid variable stops the service with an error naming the **variable**, never
its value.

- **Backend** — `services/pulse_api/.env.example` → copy to `.env` (git-ignored).
- **Client** — `apps/pulse_client/config/development.json`, passed with
  `--dart-define-from-file`.

**No credentials are required to run the project today.** `APP_ENV=development`
requires nothing else; provider keys become necessary as their tasks land.

**The client holds no provider API keys and no database credentials.** It talks
only to the Pulse API. Exactly two variables are client-safe — `PULSE_ENV` and
`PULSE_API_BASE_URL`. Everything else, including `SUPABASE_SERVICE_ROLE_KEY`
and every provider credential, is server-only and enforced by a test that scans
the client source tree.

Two guards prevent a development build reaching production: the backend refuses
to start when a non-production `APP_ENV` targets a project listed in
`PRODUCTION_PROJECT_REFS`, and a `development` client build may only target a
local or private-network host.

| Environment | `APP_ENV` | Runs on | Secrets from |
| --- | --- | --- | --- |
| Development | `development` | Your machine | Local `.env` (git-ignored) |
| Staging | `staging` | Railway | Railway variables |
| Production | `production` | Railway | Railway variables |

Full reference — every variable, its scope, required-by-environment rules, and
local/staging/production setup: **[`docs/environments.md`](docs/environments.md)**.

## Architecture

```
Flutter client  ──SSE (text)──────▶  FastAPI modular monolith  ──▶  Supabase
                └─WebSocket (voice)─▶   api · auth · permissions        Postgres
                                        brain ┬ context · memory        + pgvector
                                              ├ knowledge · tools
                                              ├ voice
                                              ├ model_gateway
                                              └ embedding_gateway
                                        telemetry
```

Every external provider sits behind a Pulse-owned interface — `ModelAdapter`,
`EmbeddingAdapter`, `STTProvider`, `TTSProvider`, `KnowledgeSource`. No module
references a vendor SDK type outside its own adapter, and the client knows no
provider protocol at all.

See `docs/decisions/0001-canonical-baseline.md` for the full stack, the
documentation hierarchy and the architectural invariants. **Read it before
starting any task.**

---

## Database

Schema lives in `supabase/migrations/`, applied in filename order and immutable
once applied to a shared environment.

```bash
supabase db push      # apply to the development project
supabase db reset     # drop, recreate, re-apply everything
```

Ownership is enforced by PostgreSQL, not by FastAPI. Row level security is
enabled **and forced** on all six user-owned tables, and every policy resolves
the caller through `pulse_auth.current_user_id()`. Knowing another user's row id
is worthless.

User data is reachable only through an authenticated session, which sets the
identity claim and assumes the `authenticated` role for the duration of one
transaction:

```python
async with database.authenticated_session(user_id) as session:
    rows = await session.fetch("select ... from conversations")
```

Normal user operations never require a service-role credential.

Run the 13-test row level security matrix against a real database:

```bash
createdb pulse_test
cd services/pulse_api
TEST_DATABASE_URL=postgresql://postgres@localhost:5432/pulse_test pytest tests/test_rls_policies.py -v
```

It skips without `TEST_DATABASE_URL`, and CI runs it against `postgres:16` on
every pull request. Full reference — schema, ON DELETE rationale, RLS design,
session safety: **[`docs/database.md`](docs/database.md)**.

---

## Authentication

Supabase Auth issues tokens to the client; the backend verifies them. There is
no sign-in or sign-up endpoint — Pulse never handles credentials.

```
Authorization: Bearer <token>
  → verify signature · expiry · issuer · audience · UUID subject
  → authenticated session (transaction + JWT claim + authenticated role)
  → row level security
```

Every rejection reason returns the same 401 so the response cannot be used to
probe. Unreachable signing keys return **503** instead — the credential may be
fine and the fault is ours.

| Method | Path |
| --- | --- |
| `POST` | `/v1/auth/session` |
| `GET` | `/v1/auth/session` |
| `GET` | `/v1/auth/devices` |
| `DELETE` | `/v1/auth/devices/{id}` |

Full reference: **[`docs/authentication.md`](docs/authentication.md)**.

---

## Permissions

Pulse-level authorization is stored and enforced separately from any
operating-system permission. An OS grant is never a Pulse grant.

The decision rule fails closed three ways: **no row means denied**, `PAUSED`
means denied, and a capability with no implementation is denied regardless of
what the stored row says — so a stray `ALWAYS` on Vision cannot activate it.

```python
@router.post("/v1/voice/session")
async def open_voice_session(
    _: PermissionDecision = Depends(requires(Capability.MICROPHONE)),
) -> ...:
```

The guard raises 403 **before** the route body runs, so a protected capability
fails closed even if the handler forgets to check.

| Method | Path |
| --- | --- |
| `GET` | `/v1/permissions` |
| `PATCH` | `/v1/permissions/{capability}` |
| `POST` | `/v1/permissions/pause` |
| `POST` | `/v1/permissions/resume` |

Full reference: **[`docs/permissions.md`](docs/permissions.md)**.

---

## Brain

The orchestration boundary. Nothing calls Pulse's modules around it, and no
module transitions state.

```
RECEIVED → UNDERSTANDING → CONTEXT_RESOLUTION → PERMISSION_CHECK
  → CAPABILITY_SELECTION → INFORMATION_GATHERING → CONFIDENCE_EVALUATION
  → [ACTION_CONFIRMATION] → [EXECUTION] → [VERIFICATION]
  → RESPONSE_GENERATION → COMPLETE
```

Four guarantees are enforced by construction rather than by review:

- **`EXECUTION` is unreachable without `PERMISSION_CHECK`** — the transition
  table has no other route.
- **Model output is never authorization** — requirements are recomputed from a
  server-side routing table; a proposal can only widen them.
- **`COMPLETE` is reachable only from `RESPONSE_GENERATION`** — a failed run
  cannot report success.
- **Unimplemented capabilities stop the run before anything is gathered.**

TASK 06 is the skeleton: no model calls, no routes. Full reference:
**[`docs/brain.md`](docs/brain.md)**.

---

## Model Gateway

The Brain speaks provider-neutral contracts; one adapter knows the provider.

**The unavailability rule:** an unreachable provider is never representable as a
successful, empty response. `ModelResponse` has no failure variant — if you hold
one, the call succeeded. Failures raise `ModelUnavailableError` carrying a
reason and whether retrying could help.

A circuit breaker refuses fast after repeated failures, because a user told
immediately that something is wrong is better served than one waiting out a
timeout. Streams normalize into the Brain's event contract, so SSE (TASK 08) and
WebSocket (TASK 09) encode one event set rather than inventing two.

Provider isolation is enforced by tests that scan source: no provider name
outside the adapter package, no HTTP client in the Brain, no credential-shaped
literal anywhere.

Full reference: **[`docs/model-gateway.md`](docs/model-gateway.md)**.

---

## Conversations

```
persist user turn → run the Brain → stream the reply → persist assistant turn
```

The user turn is written **before** generation, in its own transaction, so a
model outage cannot erase the user's own message. No database transaction is
held across the stream.

The assistant turn is persisted **only** on `response_completed`. A stream that
errors, is cancelled, or stops mid-sentence writes nothing — history contains no
turn that misrepresents itself as a finished answer.

Idempotency uses no new table: the client supplies the turn UUID, so the primary
key *is* the idempotency key, durable across replicas and restarts.

| Method | Path |
| --- | --- |
| `POST` | `/v1/conversations` |
| `GET` | `/v1/conversations` · `/v1/conversations/{id}` · `/v1/conversations/{id}/turns` |
| `POST` | `/v1/conversations/{id}/turns` |
| `POST` | `/v1/conversations/{id}/turns/stream` (SSE) |
| `POST` | `/v1/streams/{request_id}/cancel` |

Full reference: **[`docs/conversation.md`](docs/conversation.md)**.

---

## Voice

Realtime speech over WebSocket. The client streams audio frames to Pulse; Pulse
holds the provider connection, so **no provider credential ever reaches the
client**.

Authentication and the `MICROPHONE` permission are resolved **before** the
socket is accepted — an accepted socket is one the user believes is listening.

**Audio is never persisted.** Frames are forwarded to the transcriber and
dropped; a test scans the package for persistence primitives. `AudioChunk`
renders as `bytes=400`, never as the bytes.

**Partial transcripts never reach the Brain.** Acting on a guess that is about
to be revised is how an assistant answers the wrong question.

Fifteen canonical languages with **per-capability** flags, so Pulse cannot
transcribe a language it is unable to answer in. A locked language governs
output while detection keeps running, and any substitution is disclosed.

TASK 09 is the abstraction and a scriptable mock; the ElevenLabs adapter is
TASK 10. Full reference: **[`docs/voice.md`](docs/voice.md)**.

---

## Contributing rules

1. Implement **one task at a time**. Stop when it is done.
2. Do not expand scope silently and do not replace the approved architecture.
3. Do not add dependencies that a task does not require.
4. Never commit secrets. `.env.example` holds placeholders only.
5. If a specification and ADR 0001 conflict, **stop and report** — do not choose
   silently.
6. Every change runs `./scripts/verify.sh` before review.
