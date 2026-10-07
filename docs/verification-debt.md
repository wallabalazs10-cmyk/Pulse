# Verification Debt

Work that is implemented but **not yet proven** against a real toolchain,
database or CI run. Nothing on this list may be described as passing.

Status legend: **PENDING VERIFICATION** — written, statically checked, never
executed.

---

## TASK 01 — Repository Initialization

| Item | Status |
| --- | --- |
| `ruff format --check`, `ruff check` | PENDING VERIFICATION |
| `mypy --strict` | PENDING VERIFICATION |
| `pytest` (5 health tests) | PENDING VERIFICATION |
| `dart format --set-exit-if-changed` | PENDING VERIFICATION — expected to require a `format.sh` run first |
| `flutter analyze`, `flutter test` (5 client tests) | PENDING VERIFICATION |
| `flutter build apk`, `flutter build windows` | PENDING VERIFICATION |
| CI pipeline executes at all | PENDING VERIFICATION |

Known risk: Riverpod `Ref` parameter typing is contravariantly sound by
inspection but unconfirmed by `flutter analyze`.

## TASK 02 — Development Environments

| Item | Status |
| --- | --- |
| 25 configuration tests | PENDING VERIFICATION |
| 13 client config tests | PENDING VERIFICATION |
| `RUF012` on `model_config` may fire | PENDING VERIFICATION |
| `monkeypatch.setitem` cast satisfies mypy strict | PENDING VERIFICATION |

## TASK 03 — Database Foundation

| Item | Status |
| --- | --- |
| All 5 migrations apply to a clean database | PENDING VERIFICATION |
| RLS enabled **and forced** in the live catalog | PENDING VERIFICATION |
| 13-test RLS matrix + 7 supporting guarantees | PENDING VERIFICATION |
| 12 session-boundary tests | PENDING VERIFICATION |
| `SET LOCAL ROLE authenticated` works with the deployed DB user | PENDING VERIFICATION |
| `privileged_session` bypasses RLS in the deployed role setup | PENDING VERIFICATION |
| Deferred `content_ref` constraint permits profile deletion | PENDING VERIFICATION |

Environment-dependent risk: if the backend connects as a role that is not a
member of `authenticated`, `SET LOCAL ROLE` fails. If it connects as one with
`BYPASSRLS`, policies are silently skipped and tests could pass for the wrong
reason. `AuthenticatedSession.verify_identity()` exists to make this visible.

## TASK 04 — Authentication

| Item | Status |
| --- | --- |
| 19 token verification tests | PENDING VERIFICATION |
| 12 route separation tests | PENDING VERIFICATION |
| 9 database-backed device/profile tests | PENDING VERIFICATION |
| Real Supabase token verifies end to end | PENDING VERIFICATION |
| JWKS endpoint shape matches PyJWT's `PyJWK` parser | PENDING VERIFICATION |
| `pyjwt[crypto]` and `httpx` install cleanly | PENDING VERIFICATION |

## TASK 05 — Permission Center

| Item | Status |
| --- | --- |
| 14 decision-rule tests (50-combination matrix) | PENDING VERIFICATION |
| 18 route and guard tests | PENDING VERIFICATION |
| 15 database-backed permission tests | PENDING VERIFICATION |
| Guard returns 403 before a route body executes | PENDING VERIFICATION |
| `expire_session_grants` runs on session establishment | PENDING VERIFICATION |

## TASK 06 — Brain Skeleton

| Item | Status |
| --- | --- |
| 14 state machine tests | PENDING VERIFICATION |
| 20 intent and routing tests | PENDING VERIFICATION |
| 20 orchestrator tests | PENDING VERIFICATION |
| 7 event contract tests | PENDING VERIFICATION |
| Parallel gathering behaves under a real event loop | PENDING VERIFICATION |
| `asyncio.gather` with `strict=True` zip on Python 3.11 | PENDING VERIFICATION |

## TASK 07 — Model Gateway

| Item | Status |
| --- | --- |
| 26 gateway tests | PENDING VERIFICATION |
| 25 Claude adapter tests | PENDING VERIFICATION |
| 7 provider isolation tests | PENDING VERIFICATION |
| A real Claude API call succeeds end to end | PENDING VERIFICATION |
| The provider's SSE frame shape matches the parser | PENDING VERIFICATION |
| `httpx.MockTransport` streaming works as assumed | PENDING VERIFICATION |
| `structured_output` via forced tool choice returns usable JSON | PENDING VERIFICATION |

The adapter was written against the documented Messages API without being run.
The request shape, the `anthropic-version` header and the streaming event names
are all unverified against the live service.

## TASK 08 — Conversation / Turn Pipeline

| Item | Status |
| --- | --- |
| 10 pipeline tests | PENDING VERIFICATION |
| 14 SSE and stream registry tests | PENDING VERIFICATION |
| 14 route tests | PENDING VERIFICATION |
| 14 database-backed conversation tests | PENDING VERIFICATION |
| SSE reaches a real browser `EventSource` uninterrupted | PENDING VERIFICATION |
| Client disconnect cancels the generator under a real ASGI server | PENDING VERIFICATION |
| `StreamingResponse` flushes per frame rather than buffering | PENDING VERIFICATION |
| A multi-turn conversation works end to end | PENDING VERIFICATION |

## TASK 09 — Voice / Audio Input Foundation

| Item | Status |
| --- | --- |
| 27 session lifecycle tests | PENDING VERIFICATION |
| 17 language registry tests | PENDING VERIFICATION |
| 11 WebSocket route tests | PENDING VERIFICATION |
| **Live ElevenLabs Scribe v2 Realtime behaviour** | PENDING — TASK 10 |
| Real provider partial/final transcript boundaries | PENDING — TASK 10 |
| Real auto language detection and mid-stream switching | PENDING — TASK 10 |
| Real text conditioning on reconnect | PENDING — TASK 10 |
| Real provider audio format and sample-rate acceptance | PENDING — TASK 10 |
| WebSocket duplex under a real ASGI server | PENDING VERIFICATION |
| `TestClient.websocket_connect` close-code behaviour | PENDING VERIFICATION |
| Hungarian accuracy end to end | PENDING — TASK 10 |

Everything provider-facing in TASK 09 is an interface plus a scriptable mock.
No credential was used and no live call was made.

---

## SCHEMA REQUIREMENT RAISED BY TASK 08

**`conversation_turns` cannot represent a truncated turn.**

There is no status, finish-reason or truncation column, so a partial reply
stored as a normal turn would be indistinguishable from a complete one — the
false-COMPLETE state TASK 08 must not create.

Current behaviour: partial replies are **not persisted**. The pipeline is
correct, just lossier — a cut-off answer leaves no record, so "continue that"
has nothing to continue from.

Reported rather than silently added to TASK 03, per instruction. Needed before:

- **TASK 25** (Failure & Fallback) — the natural owner
- **TASK 26** (Synchronization) — a partial turn must not converge as complete

## TASK 10 — ElevenLabs Voice Providers

| Item | Status |
| --- | --- |
| 24 STT adapter tests | PENDING VERIFICATION |
| 18 TTS adapter tests | PENDING VERIFICATION |
| 8 provider isolation tests | PENDING VERIFICATION |
| **Live Scribe v2 Realtime protocol compatibility** | **PENDING VERIFICATION** |
| **Live Flash v2.5 protocol compatibility** | **PENDING VERIFICATION** |
| Real handshake, query parameters and headers accepted | PENDING VERIFICATION |
| `previous_text` accepted on the first frame only | PENDING VERIFICATION |
| Automatic language detection returns a language field | PENDING VERIFICATION |
| Hungarian synthesis actually produced by Flash v2.5 | PENDING VERIFICATION |
| Interruption releases the provider socket promptly | PENDING VERIFICATION |
| Backpressure under a real audio rate | PENDING VERIFICATION |
| End-to-end latency | PENDING VERIFICATION |

Adapters were written against the official documented protocol without a
credential. **No socket has ever been opened.** The message shapes, field names
and status handling are as documented; whether the live service matches the
documentation is entirely unverified.

**One documentation conflict to resolve live:** a third-party integration
(Pipecat) states that setting a language with `eleven_flash_v2_5` "has no
effect" and recommends a multilingual model. ElevenLabs' own model page lists
Flash v2.5 as supporting 32 languages including Hungarian, and the Stream speech
reference says `language_code` is unsupported *for multilingual_v2*, implying it
is supported for Flash. The third-party note is likely stale, but **Hungarian
output must be confirmed live** before this is treated as settled.

## TASK 11-A / TASK 11 — Embedding Gateway and Memory Schema

| Item | Status |
| --- | --- |
| 20 embedding gateway tests | PENDING VERIFICATION |
| 6 embedding isolation tests | PENDING VERIFICATION |
| 29 database-backed memory tests | PENDING VERIFICATION |
| **Live OpenAI embeddings API compatibility** | **PENDING VERIFICATION** |
| `dimensions` parameter accepted and honoured | PENDING VERIFICATION |
| Returned vectors are actually 1536 wide | PENDING VERIFICATION |
| `create extension vector` succeeds on the Supabase project | PENDING VERIFICATION |
| The CI image provides pgvector | PENDING VERIFICATION |

The OpenAI adapter was written against the documented API without a credential.
No request has been made.

**CI change to watch:** the database job image moved from `postgres:16` to
`pgvector/pgvector:pg16`, because the TASK 11 migration now requires the
extension. If that image is unavailable the whole database job fails rather than
just the memory tests.

## TASK 12 — Memory CRUD

| Item | Status |
| --- | --- |
| 28 database-backed service tests | PENDING VERIFICATION |
| 17 route tests | PENDING VERIFICATION |
| Permission gating closes reads as well as writes | PENDING VERIFICATION |
| `delete_all` is atomic in the caller's transaction | PENDING VERIFICATION |

## TASK 13 — Semantic / Structured Retrieval

| Item | Status |
| --- | --- |
| 24 ranking tests (16 assertions executed offline) | **PARTIALLY EXECUTED** |
| 14 database-backed retrieval tests | PENDING VERIFICATION |
| **Measured recall@k against exact ground truth** | PENDING VERIFICATION |
| HNSW index builds on a real pgvector instance | PENDING VERIFICATION |
| `hnsw.iterative_scan` accepted (needs pgvector ≥ 0.8) | PENDING VERIFICATION |
| `set local enable_indexscan = off` forces the exact path | PENDING VERIFICATION |
| Vector literal binding through asyncpg | PENDING VERIFICATION |
| Retrieval latency at realistic corpus sizes | PENDING VERIFICATION |

**`hnsw.iterative_scan` requires pgvector 0.8 or later.** On an older version
the `SET LOCAL` fails and the indexed path loses its main mitigation. The
`pgvector/pgvector:pg16` CI image must be confirmed to ship ≥ 0.8.

**Recall above the exact-scan threshold is unmeasured in production.** The
under-delivery fallback triggers on result *count*, not recall; the simulation
shows the iterative path returning a full result set while still losing 20% of
true neighbours. Periodic sampling against exact ground truth belongs with
TASK 23.

## TASK 14 — Memory Candidate Detection

| Item | Status |
| --- | --- |
| 24 detection tests (47 assertions executed offline) | **EXECUTED** |
| 20 database-backed candidate tests | PENDING VERIFICATION |
| Detection recall/precision on real conversation | **PENDING — never measured** |

**The detector is English-only.** Pulse ships 15 canonical languages; every
recognition pattern is an English phrase. A Hungarian, Slovak or Czech speaker
gets **no candidates at all**. This is a functional gap, not a tuning issue, and
it must be resolved before automatic memory is enabled for non-English users.

**Detection quality is unmeasured.** The patterns were exercised against a dozen
hand-written utterances, not a corpus. False-positive and false-negative rates
are unknown.

---

## SCHEMA CONFLICTS RAISED BY TASK 14

Reported, not added.

**1. No candidate / review-queue table.** v0.7 §37 requires a review queue of
recently detected memories. The schema can only represent a *stored* memory, and
placing proposals in `memories` would make them listable and searchable — i.e.
saving them. Detection is therefore synchronous only. A durable queue needs a
table.

**2. No save-mode setting.** v0.1 §4 requires manual-only / ask / automatic per
user. Derived from `FEATURE_AUTO_MEMORY` instead, which is process-wide.

**3. No per-category enablement.** v0.3 §14 requires automatic detection to
respect user-selected categories. No column exists; every category is currently
enabled.

## TASK 15 — Context Engine

| Item | Status |
| --- | --- |
| 20 budget tests (20 assertions executed offline) | **EXECUTED** |
| 29 database-backed engine tests | PENDING VERIFICATION |
| All 12 required verifications mapped to named tests | **MAPPING EXECUTED** |
| Token estimate accuracy against a real tokenizer | **PENDING — never measured** |
| Context quality on real conversations | PENDING |

**The token estimate is a character heuristic, not a tokenizer.**
`CHARS_PER_TOKEN = 3.2` errs high by design, but the actual ratio has never been
measured against a real tokenizer in any of the 15 canonical languages. If it
under-counts for a language, requests overflow the model window and are
rejected; if it badly over-counts, context is truncated that would have fitted.

**Context switching is not implemented.** Context v0.2 §9 requires detecting a
topic transition, starting a new active context and preserving the previous one
for continuation, plus explicit "switch topic" / "continue the previous
conversation" commands. TASK 15 treats the conversation as one continuous
window. Recorded as functional debt.

**Short-term context across sessions is not implemented.** v0.1 §2 distinguishes
the active conversation from *recent sessions*; the engine currently reads only
the current conversation. Cross-conversation recency needs a query the schema
supports but nothing yet issues.

## TASK 16 — Knowledge Adapter

| Item | Status |
| --- | --- |
| 28 knowledge tests (as pytest) | PENDING VERIFICATION |
| 33 assertions executed against the real modules via an httpx stub | **EXECUTED** |
| **Live Tavily API compatibility** | **PENDING VERIFICATION** |
| Request shape, `days`/`topic` parameters, response fields | PENDING |
| `published_date` present and parseable in real responses | PENDING |

The adapter is written against the documented Tavily API; **no request has been
made**. If `published_date` is absent in practice, freshness falls back to fetch
time and `LIVE` filtering becomes ineffective — the highest-value thing to check
first against the live service.

**Only `GENERAL_WEB` has a source.** Sports, weather, schedules and prices are
refused. Dedicated sources are future work.

**`fetch()` is unimplemented** for this provider; Blueprint §16.1 lists it in the
interface and it raises explicitly.

## TASK 17 — Multilingual Foundation

| Item | Status |
| --- | --- |
| 30 detection assertions executed against the real module | **EXECUTED** |
| 13 routing assertions executed (real service, stubbed session) | **EXECUTED** |
| 17 database-backed tests (incl. the acceptance criterion) | PENDING VERIFICATION |
| Detection accuracy on real user text | **PENDING — never measured** |

**Detection is measured on hand-written samples, not a corpus.** Fifteen
sentences, one per language, chosen to contain the signals the detector looks
for. Real accuracy — especially for short, code-mixed or diacritic-stripped text,
which is common in chat — is unknown. Hungarian typed without accents (`ido`
rather than `idő`) loses its strongest marker and will often fall back to
`None`, which is the safe direction but still a miss.

## TASK 18 — Tool Gateway

| Item | Status |
| --- | --- |
| 38 assertions executed against the real modules | **EXECUTED** |
| 37 tests as pytest | PENDING VERIFICATION |
| End-to-end tool execution with a real tool | PENDING — TASK 19 |

**No durable operation audit log.** There is no `tool_operations` table, so
operation IDs correlate a single request rather than forming a persisted
history. Actions v0.1 §7 lists execution history as future work; TASK 19 or
TASK 23 should decide whether a table is needed before the first tool with side
effects ships.

**MEDIUM risk does not consult user settings.** Actions v0.1 §3 says confirmation
for MEDIUM depends on user settings, and no per-user confirmation setting column
exists. Current behaviour: MEDIUM does not force confirmation unless the side
effect is irreversible. Recorded alongside the other missing per-user settings.

## TASK 19 — First Safe Tool

| Item | Status |
| --- | --- |
| 33 assertions executed against the real tool and gateway | **EXECUTED** |
| 20 database-backed tests | PENDING VERIFICATION |
| Real RLS ownership of a tool-created memory | PENDING — asserted only against an in-memory store |

The executed run used a faithful in-memory stand-in for `MemoryService`, so the
tool, gateway, registry, validation and verification logic are real but the
**row level security guarantee is not** — that is what the database-backed suite
covers.

**No reminder tool.** Blueprint §17.1 also lists "create reminder", which would
need a `reminders` table. Deferred rather than adding a migration outside the
task's scope.

## TASK 20 — Orb and Core UI

| Item | Status |
| --- | --- |
| 41 structural/security checks executed on the Dart source | **EXECUTED** |
| 8 orb state tests | **PENDING — no Dart toolchain** |
| 8 conversation controller tests | **PENDING — no Dart toolchain** |
| `flutter analyze`, `dart format`, widget rendering | **PENDING — no Dart toolchain** |

**No Dart or Flutter SDK exists in this environment**, so no Dart test has been
run and the client has never been compiled. The structural checks that *were*
executed cover the security-relevant properties (single transport path, no
credentials, exhaustive state handling, accessibility attributes present), but
they are source analysis, not compilation. Type errors, missing imports and
widget-tree mistakes would not have been caught.

`MockClient.streaming` and `withValues(alpha:)` both assume recent package
versions; if either is unavailable the tests or the Orb painter will not
compile.

## TASK 21 — Memory Center UI

| Item | Status |
| --- | --- |
| 36 structural/behavioural checks on the Dart source | **EXECUTED** |
| 8 memory controller tests | **PENDING — no Dart toolchain** |
| `flutter analyze`, widget rendering, compilation | **PENDING — no Dart toolchain** |

Same limitation as TASK 20: no Dart or Flutter SDK exists in this environment,
so nothing has been compiled and no Dart test has run. The executed checks are
source analysis.

`MockClient` (non-streaming) is used by these tests where TASK 20 used
`MockClient.streaming`; both assume the `http` package's testing library is
available.

## TASK 22 — Permission Center UI

| Item | Status |
| --- | --- |
| 32 structural/behavioural checks on the Dart source | **EXECUTED** |
| 7 permission controller tests | **PENDING — no Dart toolchain** |
| `flutter analyze`, widget rendering, compilation | **PENDING — no Dart toolchain** |

Same limitation as TASK 20–21: no Dart or Flutter SDK exists here, so nothing
has been compiled and no Dart test has run.

**Propagation is currently hardcoded to one capability.** Revoking
`LONG_TERM_MEMORY` reloads the Memory Center; no other capability has a
dependent surface yet. When voice, calendar or files gain screens, each needs
adding to `_propagate` — a registry would be better than a growing `if`, but
building one for a single entry would be speculative.

**The three client feature controllers now total ~500 lines with a shared
shape** (phase enum, `_run` error funnel, distinct disabled/failed states).
If a fourth appears, extracting the pattern is worth doing; at three it is not
yet clearly the right abstraction.

## TASK 23 — Observability

| Item | Status |
| --- | --- |
| 31 telemetry assertions executed against the real modules | **EXECUTED** |
| 23 tests as pytest | PENDING VERIFICATION |
| Middleware behaviour under a real ASGI server | PENDING |
| Log output inspected from a running service | PENDING |

**Redaction is proven at the formatter, not end to end.** Every assertion runs
against `StructuredFormatter` and `safe_fields` directly. No log line produced
by a *running* Pulse has been inspected, so a module logging through a different
logger — one without the structured handler — would bypass redaction and these
tests would not notice. `configure_logging` replaces handlers on the
`pulse-api` logger only.

**Retrieval recall evaluation is still outstanding.** The TASK 13 review
assigned periodic exact-ground-truth recall@k measurement to TASK 23. It is
**not implemented**: it needs a populated database and a corpus, neither of
which exists here, and the metrics surface added by this task is where it would
report. Carried forward.

**No metrics or log export.** Everything is in-process; `OTEL_ENDPOINT` is
registered but unused. A real backend is deployment work.

## TASK 24 — Security Hardening

| Item | Status |
| --- | --- |
| 33 security assertions executed against the real modules | **EXECUTED** |
| 21 tests as pytest | PENDING VERIFICATION |
| Rate limiting under a real ASGI server | PENDING |
| RLS regression suite | **PENDING — needs a database** |

**Injection defence is unproven against a real model.** Fencing and
neutralisation are verified structurally: content cannot close its block, and it
cannot reach permissions or the registry. Whether a given model *obeys* a fenced
instruction anyway has never been measured, and cannot be here — that needs live
provider calls and an adversarial corpus. The structural layer is what makes a
persuaded model harmless; the first two layers reduce likelihood only.

**Rate limiting is per process.** With replicas the effective limit multiplies by
the replica count. A shared limiter is deployment work.

**The RLS and authorization suites already exist** (`test_rls_policies.py`,
`test_permissions_db.py`, `test_memory_*_db.py`) and remain unexecuted for want
of a database — unchanged by this task, not newly introduced by it.

## TASK 25 — Failure & Fallback

| Item | Status |
| --- | --- |
| 22 reliability assertions executed against the real module | **EXECUTED** |
| 20 tests as pytest | PENDING VERIFICATION |
| Retry behaviour against a real failing provider | PENDING |
| Breaker behaviour under real concurrent load | PENDING |

**Retry is wired into two gateways, not five.** Model `generate` and Knowledge
`search` retry; Embedding does not, and Voice cannot in the same way — a
WebSocket session that drops mid-utterance needs reconnection with text
conditioning, which is session logic rather than a retry wrapper. Voice
reconnect remains as recorded in TASK 09/10.

**Three circuit breaker implementations now exist.** The shared one in
`app/common/reliability.py` is used by Knowledge; Model and Embedding keep their
own. Migrating them is now clearly justified but was left out to avoid churn in
this task.

**The TASK 08 schema gap is unchanged.** `conversation_turns` still cannot mark a
turn as truncated, so partial replies are still not persisted. TASK 25 was named
a candidate owner; it needs a migration and a decision about whether a partial
turn should be stored at all, which belongs with TASK 26's convergence rules.

## TASK 26 — Turn Convergence & Partial Response Safety

| Item | Status |
| --- | --- |
| 27 convergence assertions executed against the real modules | **EXECUTED** |
| 25 tests as pytest | PENDING VERIFICATION |
| Assistant-turn idempotency against a real primary key | **PENDING — needs a database** |
| Cancellation under a real ASGI disconnect | PENDING |

**Scope mismatch — see "UNIMPLEMENTED CANONICAL SCOPE" below.** What was built
here is turn convergence, not the canonical TASK 26.

**The idempotency guarantee is only half-executed.** The deterministic id is
verified; that a second write is *refused by the primary key* is not, because it
needs a database. The runtime is fail-safe regardless: `find_turn` is checked
before writing, so a duplicate is caught even without the constraint firing.

---

## UNIMPLEMENTED CANONICAL SCOPE — CROSS-DEVICE SYNCHRONIZATION

**Cross-device synchronization has not been built. It must not be treated as
done.**

| | |
| --- | --- |
| **Canonical TASK 26** | Synchronization — *"approved cross-device state synchronization and conflict handling. Acceptance: edits converge and deletion propagates correctly."* |
| **What was implemented under that number** | Turn convergence and partial-response safety — a single-device guarantee that a turn never becomes COMPLETE unless the response genuinely completed. |
| **Overlap between the two** | None. They share a word, not a problem. |
| **Current status** | **Unimplemented and unassigned.** |

The two are easy to confuse because both are called convergence. They are not
related: one decides whether *this* device may finalise a turn, the other decides
what happens when *two* devices disagree about the same record. Nothing in
TASK 26 as delivered addresses the second.

### What is therefore still missing

- Cross-device state synchronization.
- Conflict handling when the same memory or conversation is edited on two
  devices.
- Convergence of edits, so both devices end at the same value.
- **Deletion propagation** — the TASK 11 tombstone design exists precisely to
  support this and currently has no consumer. A deleted memory leaves a
  tombstone that nothing reads, so a second device is never told to forget.

### Dependencies already in place

The schema work was done in anticipation and is unused:

- `memories.deleted_at` tombstones (TASK 11) — content purged, row retained so
  peers can converge.
- `memories.revision` and the append-only `memory_revisions` history (TASK 11).
- `devices` registration (TASK 04).

### Where it must be assigned

Not TASK 27 (Full Integration Suite), which tests what exists rather than adding
capability. It needs its own task — a follow-up **TASK 26-S — Cross-Device
Synchronization** — sequenced before any release that supports a second device,
because a memory deleted on a phone silently reappearing on a tablet is a trust
failure, not a sync bug.

It should be planned together with the truncated-turn schema gap below: both
turn on the same question of what a partial or deleted record means to a peer.

---

## SCHEMA GAP — unchanged and still unowned

`conversation_turns` **cannot represent a truncated turn.** No status,
finish-reason or truncation column exists.

TASK 26 did **not** work around this. Partial replies are still not persisted,
which keeps the runtime fail-safe: a truncated answer leaves no turn rather than
a turn that misrepresents itself as complete.

The natural owner is a **new TASK 26-B migration** adding
`conversation_turns.finish_reason` (`COMPLETED` / `TRUNCATED` / `FAILED` /
`CANCELLED`), plus a decision on whether partial content should be stored at
all. That decision belongs with cross-device synchronization, because a partial
turn must not converge as a complete one on another device — which is precisely
the canonical TASK 26 that has not been done.

**Do not add this to an existing migration.**

## TASK 27 — Full Integration Suite

| Item | Status |
| --- | --- |
| 11 integration journey assertions against the real modules | **EXECUTED** |
| Client↔server field contract (28 keys / 33 models) | **EXECUTED** |
| Client↔server route contract (14 URLs / 35 routes) | **EXECUTED** |
| Migration ordering and FK validity | **EXECUTED** |
| Config completeness (41 fields) | **EXECUTED** |
| Provider isolation and secret scan | **EXECUTED** |
| Python compile + import graph (165 files) | **EXECUTED** |
| **pytest** | **PENDING — not installed, index unreachable** |
| **ruff / mypy** | **PENDING — not installed** |
| **Flutter analyze / Dart tests** | **PENDING — no SDK** |
| **PostgreSQL / RLS suites** | **PENDING — no database** |
| **Build checks (Android/Windows)** | **PENDING — no toolchain** |

`pip install` fails with *no matching distribution* even with
`--break-system-packages`, so the package index is unreachable rather than
merely restricted. Nothing above was simulated: every executed line ran against
real modules using the standard library only.

**The accumulated unexecuted test count is now substantial**: roughly 300 Python
tests and 31 Dart tests have been written and never run by their own runners.
The integration harness exercises the critical paths directly, but it is not a
substitute for the suites.

## TASK 28 — Performance Pass

| Item | Status |
| --- | --- |
| 12 performance regression assertions | **EXECUTED** |
| CPU benchmarks across 9 operations | **EXECUTED (real timings)** |
| Rate limiter eviction under 3,000 identities | **EXECUTED** |
| History-window defect, arithmetic proof | **EXECUTED** |
| Compile + import graph (166 files) | **EXECUTED** |
| TASK 27 integration suite re-run | **EXECUTED** |
| **Agreed beta latency targets met** | **NOT CLAIMED — no targets agreed, nothing to measure against** |
| Time-to-first-token in production | **PENDING — needs live providers** |
| Voice latency | **PENDING — needs a device and live STT/TTS** |
| Database query timings | **PENDING — needs PostgreSQL** |
| `EXPLAIN ANALYZE` on the retrieval path | **PENDING — needs a populated database** |
| pytest / ruff / mypy / Flutter / Dart | **PENDING — not installed, index unreachable** |

**The acceptance criterion is half-satisfiable here.** Targets are documented
with measured limitations; whether they are *met* cannot be established without
a deployment. The proposed budgets in `docs/performance.md` are proposals, not
agreements.

**Voice latency was not measured or optimised.** It is named in the TASK 28
scope, but the pipeline is a WebSocket path to two live providers; there is no
offline proxy for it. No claim is made about it either way.

**The Context Engine's `allocate()` at 137 µs is the largest single cost
measured** — still negligible, but it is the one that would grow first if the
context budget or item count rose substantially.

## TASK 29 — Private Beta Build

| Item | Status |
| --- | --- |
| Release checklist (10 gates) | **EXECUTED — passes** |
| 8 release-readiness assertions | **EXECUTED** |
| pytest / ruff / mypy / flutter analyze gates | **SKIPPED — tooling absent** |
| Staging deploy and smoke test | **PENDING — no environment** |
| Migration application to a real database | **PENDING** |

**The checklist passing here is weaker than it looks.** Four gates skipped for
absent tooling; a skip is unverified, not satisfied. It must be re-run where
pytest, ruff, mypy and Flutter exist before anything ships.

**Two checklist gates were wrong on first run and the checks were corrected, not
the code**: client-safe variables were being sought in the API `.env.example`,
and `README.md` was being treated as an edited migration.

**Rollback safety depends on migrations staying additive.** Today they are, and
the append-only gate protects it. The first destructive migration must be shipped
expand-then-contract or rollback breaks.

## TASK 30 — MVP Validation

| Item | Status |
| --- | --- |
| 8 validation-signal assertions | **EXECUTED** |
| Signals carry no user content (275-byte payload) | **EXECUTED** |
| Record-after-write ordering | **EXECUTED** |
| Release checklist re-run | **EXECUTED — still passes** |
| **Real-user beta evaluation** | **NOT RUN — no users, no deployment, no data** |
| Cohort retention aggregation | **PENDING — needs the analytics backend** |

**The acceptance criterion is not satisfied by this task and cannot be.**
"Decisions based on measured user behaviour" requires users. What is delivered
is the instrumentation that makes the five named dimensions measurable and the
framework for deciding on them. The evaluation is the beta itself.

**No thresholds were invented.** Proposing a bar before seeing a real number
would be the opposite of measuring.

**`record_turn` and `record_voice_session` are defined but not yet wired** —
turn recording belongs on the conversation path and voice outcomes on the
WebSocket session, both of which need a live deployment to produce anything.
Wiring them without a backend to receive the data would be motion without
information.

## POST-MVP — AUTHENTICATION BLOCKER RESOLVED

The audit found the client could not authenticate: `NoAuthTokenProvider` was
wired, no sign-in existed, no auth SDK was declared, and nothing called
`POST /v1/auth/session`.

| Item | Status |
| --- | --- |
| 13 auth wiring assertions | **EXECUTED** |
| Tightened auth gate, incl. negative control | **EXECUTED** |
| Release checklist re-run | **EXECUTED — 10 pass, 0 fail, 4 skip** |
| 6 Dart auth tests | **PENDING — no Flutter SDK** |
| **Real Supabase sign-in end to end** | EXECUTED 2026-10-05 — real sign-in, `POST`/`GET /v1/auth/session`, forged-token refusal and device revocation passed (5 passed) against the dedicated development project; G3 closed |
| Token refresh against a real expiring session | PENDING |
| `POST /v1/auth/session` against a live server | EXECUTED 2026-10-05 — real sign-in, `POST`/`GET /v1/auth/session`, forged-token refusal and device revocation passed (5 passed) against the dedicated development project; G3 closed |
| `supabase_flutter` resolves and builds | **PENDING — no pub network** |

**End-to-end authentication is NOT verified.** No Supabase project was
contacted, no token was issued and no authenticated request was made. What is
verified is that the wiring exists and that the checklist now fails when it does
not.

**`SUPABASE_URL` and `SUPABASE_ANON_KEY` were reclassified** from server-only to
client-safe. The TASK 03 note said the client never talks to Supabase, which
stopped being true the moment it had to obtain a token. The anon key identifies
the project and grants nothing on its own; authorization comes from the user
token every route re-verifies, plus RLS. **`SUPABASE_SERVICE_ROLE_KEY` remains
server-only and secret** — that is the one that bypasses RLS.

**The auth gate previously passed on plumbing alone.** It checked only that a
Bearer header was constructed, which was true throughout the period when no
token could ever be obtained. It now requires a real provider, an
implementation, a sign-in screen, a session call and the SDK — and was proven to
fail on the old wiring before being restored.

**Still not beta-ready.** Provider, database and client verification remain
outstanding.

## PRE-STAGING — DEPLOYMENT TEMPLATE GATE

| Item | Status |
| --- | --- |
| 8 template regression assertions | **EXECUTED** |
| New gate, 3 negative controls (blank / absent / restored) | **EXECUTED** |
| Release checklist, now 12 gates | **EXECUTED — 12 pass, 0 fail, 4 skip** |
| Secret scan, TASK 27 and TASK 28 suites re-run | **EXECUTED** |

**`ANTHROPIC_MODEL` and `VOICE_TTS_VOICE_ID` shipped blank in staging *and*
production.** The startup guard treats blank as missing, so a deploy from either
template would have failed before serving a request while the checklist reported
green. The checklist validated the developer template
(`services/pulse_api/.env.example`), never the file a deploy is actually made
from.

**Two correct rules were in direct conflict.** The secret scanner requires
template values to be empty or a recognised placeholder; the startup guard treats
blank as missing. Nobody had noticed because no template had ever been filled in.
Resolved by using the `your-` placeholder form, which satisfies both — neither
rule was weakened.

**The audit's "PULSE_ENV / PULSE_API_BASE_URL absent" finding was wrong.** Those
are `--dart-define` client build variables and are correctly not server
environment entries. The audit check was scope-blind. The templates now
*document* them so the deployment contract is complete, and the gate enforces
that documentation rather than pretending they are server vars.

Still no staging, Supabase, provider, Flutter or PostgreSQL verification.

## M7.2 — Explicit memory write path

M7.2 is a development milestone, not a product version. Decisions:
`docs/decisions/0003-explicit-memory-write-path.md`. Path and guarantees:
`docs/brain.md` §11.

Counts below are from one Windows run on 2026-09-26. The database tests ran
against a **local, disposable** PostgreSQL 17 with pgvector (`TEST_DATABASE_URL`),
never the Supabase project.

| Item | Status |
| --- | --- |
| Real extractor → Brain → session-scoped port → gateway → `memory.save` → PostgreSQL (`test_memory_write_pipeline_db.py`) | **EXECUTED — 8 passed** |
| Extraction, orchestrator write path, tool gateway and wiring, first-tool DB tests | **EXECUTED — 172 passed** |
| Memory database suites | **EXECUTED — 98 passed** |
| Conversation and Brain suites | **EXECUTED — 424 passed** |
| Full backend suite | **EXECUTED — 1762 passed, 2 failed (both known, below)** |
| `ruff check` with `src=["."]`, `ruff format --check`, `py_compile` on the M7.2 test module | **EXECUTED — clean** |
| Real model classification of explicit memory requests (HU/EN/DE/FR/ES) | **PENDING — only a scripted model gateway was used** |
| Live Supabase project | **PENDING — not exercised** |
| Client handling of `tool_status` / the save reply on a device | **PENDING — no client change; unknown events are ignored by design** |
| Cancellation or disconnect during `EXECUTION` | **PENDING — not tested** |

What the database tests prove:

- one memory per request, owned by the caller and labelled `EXPLICIT`;
- the `Saved: <title>` reply, with no second model call;
- the assistant turn is stored through `stream_turn`;
- permission denial at the Brain and at the gateway, with no row written;
- RLS isolation between two users;
- **full rollback** of a write that fails after its insert, and of a write that
  is inserted but not verified.

**Known gaps, by decision (ADR 0003):**

- no retry idempotency — a retried request can save twice, because `turn_id`
  covers the turn only and the client does not send one;
- no sensitive-content screening on the explicit path;
- no duplicate-title suppression;
- the `Saved:` prefix is not localised;
- ~~a LOW-confidence `MEMORY_UPDATE` is refused with `INTERNAL_ERROR` rather than
  `INSUFFICIENT_CONFIDENCE`~~ (closed by M8.3: `InsufficientConfidence`, covered
  by `test_brain_orchestrator.py` for `handle()` and `stream()`);
- `FEATURE_ACTIONS` does not gate the path;
- the reading of ADR 0001 invariant 5 is open for product-owner sign-off.

**Known baseline, not caused by M7.2** — reported, not fixed:

- full suite: `test_no_credential_shaped_string_in_templates_or_client` fails
  because the local, gitignored `apps/pulse_client/config/local.json` holds a
  JWT-shaped Supabase key;
- full suite: `test_every_variable_in_the_backend_template_is_registered` fails
  because `ANTHROPIC_WORKSPACE_ID` is in `.env.example` but not in
  `app/common/env_registry.py`;
- ruff with the repository config reports `I001` on test modules — an artifact
  of `pyproject.toml` `src = ["app", "tests"]` (clean with `src = ["."]`);
- `UP041` at `app/brain/orchestrator.py` (`asyncio.TimeoutError`);
- pre-existing formatting drift (88-column wrapping against a 100-column limit);
- the repository-wide mypy baseline.

## CLOSED MEMORY LOOP — Save → Index → Recall

A development milestone, not a product version. Decisions: ADR 0004. Behaviour:
`docs/memory.md` §7 ("Indexing is never on the save path") and `docs/brain.md`
§11.

| Item | Status |
| --- | --- |
| Post-commit indexing primitives, follow-up ordering, route background task (`test_memory_indexing.py`) | VERIFIED 2026-09-27 — 13 passed (verifier `cml_verify`, HEAD d25bc63, uncommitted working tree) |
| OpenAI adapter against a fake transport incl. both 429 meanings (`test_openai_embedding_adapter.py`) | VERIFIED 2026-09-27 — 10 passed |
| Save → index → recall on PostgreSQL with a keyword embedder, isolation, outage + drain (`test_memory_loop_db.py`) | VERIFIED 2026-09-27 — 9 passed on a local disposable PostgreSQL |
| The same loop against the real provider (`test_memory_loop_live.py`, opt-in `PULSE_LIVE_EMBEDDING_TEST=1`) | NOT RUN — skipped by default; run once before release with the opt-in flag |

Counts are from the first executed run (targeted suite 100 passed; full suite 1794 passed,
2 known baseline failures, 1 skipped = the opt-in live test).

**Known gaps, by decision (ADR 0004):** no implicit recall on ordinary turns;
~~an edit does not re-index~~ (closed by CML.1 below); no failed-attempt
bookkeeping — a memory whose indexing keeps failing is retried by every drain;
no retry idempotency or duplicate suppression (unchanged); a background indexing
task cancelled at shutdown after the ten-second grace leaves its memory pending.

## CML.1 — Edit consistency: re-index after a memory edit

A development milestone, not a product version. Decisions: ADR 0004 addendum
(D4, D5). Behaviour: `docs/memory.md` §7.

| Item | Status |
| --- | --- |
| Route: text edit clears the vector, truthful `is_indexed`, one re-index after the response under the caller; non-text edits and identical text schedule nothing; refusal and unusable gateway paths (`test_memory_edit_reindex.py`) | PENDING VERIFICATION |
| PostgreSQL: atomic invalidation + revision, absence from semantic search until re-indexed, recall follows the new text (direct and Brain), importance-only and identical-title edits keep the vector, isolation, outage + drain, rollback (`test_memory_edit_reindex_db.py`) | PENDING VERIFICATION |
| Existing loop (9) and M7.2 pipeline (8) database tests still pass | PENDING VERIFICATION |

**Known gaps, by decision:** a text edit leaves the memory unsearchable by
meaning until the background re-index lands (or the drain runs); an identical
text re-sent for a still-pending memory triggers a catch-up indexing attempt
(intended); no failed-attempt bookkeeping (unchanged).

## CML.2 — Backlog catch-up: pending memories become recallable without an operator

A development milestone, not a product version. Decisions: ADR 0004 addendum
(D6, D7). Behaviour: `docs/memory.md` §7, `docs/brain.md` §11.

| Item | Status |
| --- | --- |
| Unit: a successful index drains the owner's backlog in a second session, bounded by the batch size; no drain after FAILED/SKIPPED; a drain failure leaves INDEXED; `catch_up_pending` alone (`test_memory_indexing.py`) | PENDING VERIFICATION |
| Unit: a memory question catches up first with the cap of 8, in its own session, only when usable and enabled; failures swallowed; blank goal does nothing (`test_memory_brain_port.py`) | PENDING VERIFICATION |
| PostgreSQL: outage leftover drained by the next successful index, other user untouched, recall finds both; no catch-up after FAILED/SKIPPED; failing catch-up keeps INDEXED and the backlog; a memory question drains then recalls; cap of 8 oldest first; failed catch-up does not break recall (`test_memory_catch_up_db.py`) | PENDING VERIFICATION |
| Existing loop (9), edit (6) and M7.2 pipeline (8) database tests still pass (one loop test now asserts the still-down provider case) | PENDING VERIFICATION |

**Known gaps, by decision:** unindexable rows are retried by every catch-up
(bounded to one batch); a person who never saves or asks again keeps a pending
memory until the manual drain; no failed-attempt bookkeeping, no scheduler.

## M8.1 — Turn-scoped idempotent memory writes (server side)

A development milestone, not a product version. Decisions: ADR 0003 addendum
(F–I). Behaviour: `docs/brain.md` §11, `docs/conversation.md` §3.

| Item | Status |
| --- | --- |
| Unit: `ExecutionContext.turn_id` optional; fixed `TURN_MEMORY_NAMESPACE`; deterministic id per turn, distinct from the assistant id; the tool passes the derived id / none without a turn; conflict → tool failure; no door for the model; assistant id anchored to the user turn; reconstructed reply matches the orchestrator's wording (`test_turn_memory_identity.py`, `test_turn_convergence.py`) | PENDING VERIFICATION |
| PostgreSQL, service: same id + same content → same row, no revision; different title/summary/category → `MemoryConflictError`; another user cannot take or touch the id; concurrent identical saves → one memory (`test_memory_service_db.py`) | PENDING VERIFICATION |
| PostgreSQL, pipeline: same turn twice → one memory, `Saved:` both times; different content on the same turn → `TOOL_FAILED`, first save stands; D1 replay streams the stored reply, no model call, stable assistant id; D2′ completes a cut-off turn from its memory, no model call, one reply; fallback re-runs with a turn-idempotent write; two turns → two memories; two users → isolated; direct tool route unchanged; reply/foreign ids refused (`test_turn_idempotency_db.py`) | PENDING VERIFICATION |
| Existing pipeline (8), loop (9), edit (6), catch-up (6) database tests still pass | PENDING VERIFICATION |

**Known gaps, by decision:** the client sends no `turn_id` (M8.2); the
get-then-create race leaves the losing concurrent caller with a primary-key
error; a fallback replay makes a second model call.

---

## Open decisions, not defects

| Item | Notes |
| --- | --- |
| Device revocation has no history | Revocation deletes the row; the schema has no `revoked_at`. If "revoked on <date>" becomes a requirement it needs a column. |
| Asymmetric JWT keys only | No HS256 path. A Supabase project on legacy shared-secret signing must migrate first. |
| `languages` registry | Deliberately out of TASK 03. Must land before TASK 17; TASK 10 reads it. |
| Device binding is opt-in | `get_registered_device` exists but no route requires it yet. From TASK 08, protected routes should depend on it. |
| Permissions have no `last_used_at` | Master §14 asks for last-use information. Needs a column. |
| No permission audit history | Permission Center Spec v0.1 §5 wants grant/use/requester history. Needs a `permission_events` table. |
| Resume-all cannot restore the pre-pause state | Restores the weaker `SESSION` deliberately. Faithful restore needs a column. |
| `SESSION` grants are not bound to a session id | Cleared at next session establishment. Binding to a specific session needs a column. |
| Permission Center UI | TASK 05 delivers the backend only; the task specification also mentions client UI, but the canonical 30-task order gives it to TASK 22. |
| Confidence is a band, not a number | Brain v0.5 §42 asks for calibration from evaluation data. Numeric thresholds arrive with TASK 13/14. |
| Writes terminate in CLARIFICATION | **Partly resolved in M7.2.** `MEMORY_UPDATE` is executed through `memory.save` (ADR 0003). A write with no tool behind it (`ACTION`, `AUTOMATION`) still stops and asks. There is still no confirmation UI. |
| No model router scoring | Brain v0.3/v0.5 specify weighted scoring. With one provider it is vacuous; the interface lands in TASK 07 and scoring when a second provider does. |
| `MEMORY_WRITE` has no gathering path | Writes are executed, not gathered. **Execution path resolved in M7.2** (`docs/brain.md` §11). |
| Embedding Gateway | **Resolved.** Built as TASK 11-A. Provider OpenAI, model `text-embedding-3-small`, 1536 dimensions. |
| Canonical memory task order | **TASK 11-A** Embedding Gateway · **TASK 11** schema + pgvector · **TASK 12** CRUD · **TASK 13** semantic retrieval + HNSW. |
| HNSW recall under RLS | Deferred to TASK 13, which must include measured recall and mitigation (iterative index scans, exact fallback). Not solved in TASK 11. |
| Memory search | **Resolved in TASK 13.** `GET /v1/memories/search`, semantic and structured. |
| Ranking weights uncalibrated | 0.60 relevance / 0.20 importance / 0.20 freshness, and a 60-day freshness half-life, are starting points. Brain v0.5 §42 asks for coefficients from evaluation data. |
| Ranking signals the schema cannot supply | Smart Memory v0.2 §9 also lists explicit pinning, frequency of reference and user favourites. There are no `pinned`, `reference_count` or `last_referenced_at` columns, so those signals are **not implemented**. Importance carries pinning implicitly. Reported, not silently added. |
| `is_indexed` means embedding-present | Per the TASK 12 terminology note, it does **not** assert index availability. |
| `delete_all` caps at 500 | It deletes the most recent 500 memories per call. A user with more must call it again. TASK 13 or a maintenance path should make this a single statement. |
| Two circuit breaker implementations | Model and Embedding gateways each have their own, to avoid coupling their contracts. Worth extracting to a shared helper when a third needs one. |
| `ANTHROPIC_MODEL` has no default | Deliberate: an invented model id fails at the provider with a confusing error. Must be set before any model call works. |
| No model scoring | Brain v0.5 §42 asks for calibrated weights. Vacuous with one candidate; arrives with a second provider. |
| No vendor SDK | Implemented directly on the HTTP API so no vendor type exists in the process. Trade-off: Pulse owns the API-compatibility burden. |
| Stream registry is per process | An explicit cancel arriving at another replica cannot find the stream. Acceptable at single-instance beta scale; needs a shared channel if replicas are added. |
| History window is a fixed 20 turns | A placeholder until the Context Engine (TASK 15) decides relevance. |
| `ResponseGenerator` port added to TASK 06 | Additive. Without it the Brain could decide but not answer, and the conversation layer would have had to call the model directly — breaking the orchestration invariant. |
| `languages` registry lives in code, not the database | TASK 03 did not create the table. `app/voice/languages.py` is the source of truth and the seed source via `seed_rows()`. Must reach the database before TASK 17. |
| Client audio capture and interruption not implemented | TASK 09's acceptance mentions client interruption, but no Flutter audio exists. Belongs with the client shell (TASK 20-A). The server contract is ready. |
| WebSocket token in a query parameter | Browsers cannot set headers on a handshake. Query strings reach access logs; native clients should use the `Authorization` header, which is checked first. |
| Voice sessions are per process | Same limit as the stream registry: an interrupt must reach the instance holding the socket. |
