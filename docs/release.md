# Pulse Private Beta Release (TASK 29)

Acceptance: **the release checklist passes.**

    python3 scripts/release_checklist.py --env staging

The checklist is executable and exits non-zero. A checklist nobody runs is a
document. Gates that need absent tooling report **SKIP, never PASS** — one that
quietly passes what it could not check is worse than none.

Current result: **10 passed, 0 failed, 4 skipped** (pytest, ruff, mypy, flutter
analyze — not installed here).

---

## 1. MVP scope freeze

**In the beta**

Text and voice conversation · long-term memory (save, search, edit, delete,
explain) · candidate detection (proposal only) · Context Engine · permissions
with pause/resume · one tool (`memory.save`) · 15 languages · Orb, Memory Center
and Permission Center.

**Frozen out — deliberately, not accidentally**

| Excluded | Enforced by |
|---|---|
| Vision (camera, screen) | Capabilities exist and are **always denied**; checklist gate |
| Additional tools | Registry ships exactly one; checklist gate fails at two |
| Automatic memory saving | `FEATURE_AUTO_MEMORY` ships false |
| Cross-device sync | **Unimplemented** — see verification debt |
| Knowledge search as a tool | Gateway exists; no tool exposes it |

Scope freeze is enforced by gates, not by intent. Adding a second tool fails the
checklist.

---

## 2. Migration checklist

7 migrations, timestamps unique and increasing, no forward foreign-key
references. Two gates run automatically:

- **ordered** — every FK references a table created earlier or in the same file.
- **append-only** — `git log --diff-filter=M` proves no released migration was
  edited. Rewriting one that already ran leaves deployed databases silently
  diverged from the repository, and no later migration can detect it.

**Before deploying:** apply to staging first, confirm `pgvector >= 0.8` (the
HNSW iterative-scan path needs it — recorded as verification debt), and check
the extension version rather than the image tag.

---

## 3. Rollback plan

**Application:** redeploy the previous image. The service is stateless apart
from the database; in-process rate-limit buckets and metrics are rebuilt.

**Database:** the migrations are additive — new tables, new columns, new
indexes. Nothing drops or rewrites existing data, so **the previous application
version runs unchanged against the newer schema.** Roll the app back without
touching the database.

That property is why the append-only gate matters: it is what makes rollback
safe, and one edited migration removes it.

**Not rollback-safe:** any future migration that drops or renames. Ship those as
expand-then-contract across two releases.

---

## 4. Privacy and security review

| Control | Status |
|---|---|
| Authenticated API, server-side authorization | Enforced; client bearer token verified by gate |
| RLS on every user table | Written; **unexecuted** — needs PostgreSQL |
| Provider credentials server-only | Gate scans client source for every server-only secret |
| Prompt injection | Untrusted content fenced; structurally powerless |
| Log redaction | Field allow-list; user content unloggable |
| Rate limiting | Per identity; auth tightest |
| Deletion | Purges content and revision history |
| Vision | Inert and always denied |

**Known and accepted for a private beta:** RLS is unverified against a real
database; rate limiting is per process; cross-device deletion propagation does
not exist, so beta users should be told memory is single-device.

---

## 5. Beta telemetry

Collected: `time_to_first_token_ms`, `turn_duration_ms` (labelled by outcome),
`model_routing_ms`, `http_request_ms`, `http_requests`, `http_errors`,
`provider_health`, `tool_invocations`.

**Not collected:** message text, memory content, transcripts, prompts, model
output. The logging field allow-list makes this structural rather than a
promise — an unlisted field is dropped before it is written.

`user_id` is recorded as an opaque identifier so a support question has an
answer; it says *which* account, never anything about them.

---

## 6. What the checklist cannot tell you

pytest, ruff, mypy and Flutter analyze are skipped here. **Run the checklist on
a machine with the full toolchain before shipping** — a green result with four
skips is not the same as a green result with none.
