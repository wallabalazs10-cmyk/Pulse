# Pulse Authentication

How a request proves who it is, and how that identity reaches the database.

> **Pulse never handles credentials.** Supabase Auth issues tokens directly to
> the client. The backend's only job is to verify them. There is no sign-in or
> sign-up endpoint here, and that is a design decision rather than a gap.

---

## 1. The chain

```
Authorization: Bearer <supabase access token>
    │
    ├─ get_verified_identity     signature · expiry · issuer · audience · subject
    │      └─ AccessTokenVerifier ─ JwksCache ─ provider JWKS
    │
    ├─ get_current_user_id       the ownership identity (UUID)
    │
    └─ get_authenticated_session transaction + JWT claim + authenticated role
           └─ row level security  user_id = pulse_auth.current_user_id()
```

`get_registered_device` is separate and opt-in. Routes that must honour device
revocation before the access token expires depend on it as well, and require the
`X-Pulse-Device-Id` header.

Everything lives in `app/api/dependencies.py`, so the rules are enforced in one
reviewable place rather than repeated per route.

---

## 2. What is checked on every token

| Check | Why it matters |
|---|---|
| Signature against a JWKS key | Without it, every other claim is attacker-supplied |
| Algorithm allow-list (`RS256`, `ES256`, `RS512`, `ES512`) | Blocks the `alg: none` forgery and the HMAC-signed-with-the-public-key confusion |
| Expiry, with clock-skew leeway | |
| Issuer, when configured | Stops a validly-signed token from **another Supabase project** being accepted |
| Audience, when configured | |
| Subject parses as a UUID | It becomes the ownership identity in every RLS policy |

### Failures say as little as possible

Expiry, bad signature, wrong issuer and wrong audience all produce the **same**
401. A verifier that distinguishes them is an oracle: it tells an attacker which
knob to turn next. Detail goes to the server log, never to the caller.

**One exception, and it is deliberate:** when the signing keys cannot be
retrieved, the answer is **503**, not 401. The credential may be perfectly
valid and the fault is ours. Reporting a provider outage as 401 would send every
user to a login screen that cannot help them, and would disguise an incident as
a wave of password problems.

---

## 3. JWKS caching

Supabase rotates signing keys, so the key set is fetched and cached with a TTL
(`JWKS_CACHE_TTL_SECONDS`, default 600s).

Two failure modes shaped the implementation:

**Stale keys.** A cache that never refreshes eventually rejects valid tokens,
and the symptom — everyone logged out at once — looks nothing like its cause.
An unknown `kid` therefore triggers a refetch, because that is what a rotation
looks like from here.

**Refresh storms.** Refetching on *every* unknown `kid` hands an attacker a
cheap amplifier: tokens with random key ids each become an outbound request.
Refreshes are rate limited to one per 60-second cooldown.

A single lock means a burst of requests arriving after expiry produces one fetch
rather than one per request.

---

## 4. Devices

Each device gets its own record (Blueprint §9.1), created by
`POST /v1/auth/session`. Registration and revocation both run through
`AuthenticatedSession`, so row level security is the boundary here as
everywhere else — **no service-role credential is involved in any normal path**.

### Revocation is deletion

The TASK 03 schema has no `revoked_at` column, and rather than reach back into
an approved schema, revoking deletes the row. "Unknown device" and "revoked
device" become the same state, which is the right answer for the caller anyway:
both mean *not registered*, and neither should be distinguishable from outside.

**The honest consequence:** there is no revocation history. Pulse cannot tell a
user *when* they revoked a device. For a trust-centred product that will
plausibly become a requirement, and when it does it needs a column — not a
workaround. Recorded in the verification-debt list.

### What revocation actually stops

Deleting the record stops this backend accepting the device on any subsequent
request. It does **not** invalidate the Supabase access token, which is a bearer
credential and stays cryptographically valid until it expires.

Binding a request to a registered device is what closes that window. Routes that
depend on `get_registered_device` refuse a revoked device on the very next
request; routes that do not remain reachable until the token expires. From TASK
08 onward, protected routes should depend on both.

### Guessing another user's device id gains nothing

Passing a `device_id` you do not own matches no row under RLS, so registration
falls through to creating a *new* device rather than adopting the victim's.
`test_registering_with_another_users_device_id_creates_a_new_device` covers it.

---

## 5. Profiles

A profile is created on first authenticated contact rather than by a database
trigger, so it goes through the same RLS policies as everything else and needs
no elevated privilege. The insert uses `on conflict do nothing`, so two
simultaneous first requests cannot race into a duplicate-key error.

The RLS `WITH CHECK` requires `profiles.id` to equal the authenticated identity,
so this path cannot create a profile for anyone else.

---

## 6. Endpoints

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/auth/session` | Verify token, ensure profile, register/refresh device |
| `GET` | `/v1/auth/session` | Report the verified identity |
| `GET` | `/v1/auth/devices` | List the caller's devices |
| `DELETE` | `/v1/auth/devices/{id}` | Revoke a device |

`SessionRequest` has **no `user_id` field**, and a structural test asserts it
never gains one. Ownership comes from the verified token; accepting it from the
body would turn it into a client claim.

`DELETE` returns 404 whether the device never existed or belongs to another
user — otherwise the endpoint becomes a way to probe for other people's device
ids.

---

## 7. Configuration

| Variable | Required | Purpose |
|---|---|---|
| `SUPABASE_JWT_JWKS_URL` | production | Where signing keys are published |
| `SUPABASE_JWT_ISSUER` | production | Expected `iss` |
| `SUPABASE_JWT_AUDIENCE` | — | Expected `aud`, default `authenticated` |
| `JWKS_CACHE_TTL_SECONDS` | — | Default 600 |
| `JWT_LEEWAY_SECONDS` | — | Clock-skew tolerance, default 30 |

Without `SUPABASE_JWT_JWKS_URL` the service still starts and serves `/health`;
authenticated routes return 503. That keeps a fresh checkout runnable with no
credentials, which is a TASK 01 guarantee.

**Asymmetric keys only.** The verifier accepts RSA and ECDSA algorithms and has
no HS256 path, matching the canonical decision to verify via JWKS. A project
still using the legacy shared-secret JWT signing will not work until it is
migrated to asymmetric keys.

---

## 8. Tests

| File | Needs a database | Covers |
|---|---|---|
| `test_auth_tokens.py` | No | 19 tests: real RSA signatures, `alg: none`, algorithm confusion, wrong issuer/audience, expiry, non-UUID subject, JWKS caching and cooldown |
| `test_auth_routes.py` | No | 12 tests: authenticated/unauthenticated separation, 401 vs 503, no-oracle rejections, ownership never from the body |
| `test_auth_devices_db.py` | Yes | 9 tests: profile creation, registration, revocation, cross-user isolation |
| `test_supabase_auth_e2e.py` | Real project, opt-in | 5 tests: real sign-in, real token, `POST`/`GET /v1/auth/session` against a running Pulse API, a forged-token control, cleanup — see §9 |

The database-backed suite skips without `TEST_DATABASE_URL` and runs against
`postgres:16` in CI.

## 9. Real-project verification (G3)

> **Verified** 2026-10-05 — the opt-in test ran against the dedicated development Supabase project with `PRODUCTION_PROJECT_REFS` active: 5 passed, 0 skipped. G3 is closed; `docs/verification-debt.md` carries the record.

Everything above is proven with locally generated keys and stubbed
dependencies. One test proves the chain with nothing faked —
`tests/test_supabase_auth_e2e.py`: Supabase Auth issues a real access token
for a real user, and the running Pulse API verifies it through the real JWKS,
establishes the session and reports the same `user_id` back.

**What it proves.** `signInWithPassword` (the REST call the Flutter SDK makes)
→ real JWT → `POST /v1/auth/session` with the client's payload shape → `200`
with the verified `user_id` → `GET /v1/auth/session` → the same `user_id`; a
forged token gets `401` from the same verifier; the device the test registered
is revoked again.

**It never runs by itself.** Skipped unless all of these are set, in the
environment only — no file, no fixture, no default:

| Variable | Meaning |
|---|---|
| `SUPABASE_E2E_TEST=1` | the explicit opt-in; never set in CI |
| `SUPABASE_E2E_TEST_EMAIL`, `SUPABASE_E2E_TEST_PASSWORD` | a throwaway user in the configured project |
| `PULSE_E2E_API_BASE_URL` (optional) | the running API, default `http://127.0.0.1:8000` |

Credentials, the anon key and the token never appear in output: assertion
messages carry status codes and the server's `detail` only.

**Safety boundary.** The test loads `Settings` from `.env` exactly as the app
does, so the existing `_reject_production_target` guard applies (`SUPABASE_URL`
naming a project in `PRODUCTION_PROJECT_REFS` refuses to load). It additionally
requires that guard to be *active* — `PRODUCTION_PROJECT_REFS` non-empty — and
`APP_ENV != production`, and skips before any request otherwise. No second
production-detection mechanism exists.

**How to run.** Start the API from the same `.env` (`scripts\run_api.cmd`),
set the three variables in that shell, then:

```
cd services\pulse_api
.venv\Scripts\python.exe -m pytest tests\test_supabase_auth_e2e.py -q --tb=short
```
