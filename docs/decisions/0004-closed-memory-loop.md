# ADR 0004 — Closed Memory Loop: Save → Index → Recall

- **Status:** Accepted
- **Date:** 2026-09-27
- **Applies from:** the Closed Memory Loop milestone (a development milestone, not a product version)

## Context

After M7.2 (ADR 0003) an explicit request to remember something produced a
real `memories` row, but nothing ever gave that row a vector: indexing existed
(`MemoryIndexer`, `POST /v1/memories/index`) and nothing called it, and
semantic recall (`MemoryRetrieval`, `BrainMemoryPort`) was wired into every turn
but only searches indexed rows. Saved memories were write-only.

The pieces were all present. This milestone connects them and decides three
things that the connection forces.

## Decisions

### D1. Recall stays on memory questions only

Semantic recall runs only when the extractor classifies a turn as
`MEMORY_RETRIEVAL` (routing → `memory.read`), after the permission gate — the
behaviour TASK 13 wired. Ordinary conversation turns do **not** consult memory.

Why not yet: implicit recall puts a person's stored facts into the prompt of
every turn, which is a privacy exposure and a latency cost that should be
decided on evidence, not assumed. The switch is a routing-table change when
the evidence is there.

### D2. Index after the commit, in the background, never on the save path

A memory is stored in the save's own transaction and reported to the person
at once. Indexing runs afterwards, in a second short-lived session under the
same row level security, through one function: `index_after_commit`.

Two callers, two existing scheduling primitives, no new infrastructure:

| Path | Commit point | Scheduling |
|---|---|---|
| `memory.save` from a conversation turn | `_SessionScopedToolPort.execute` leaving its `authenticated_session` block | `schedule_index_after_commit` — an `asyncio` task, tracked so it cannot be collected; the reply is not delayed by a provider round trip |
| `POST /v1/memories` | the session dependency's exit, after the handler returns | Starlette `BackgroundTasks`, which runs after the response |

The reply and the HTTP response therefore never wait on the embedding
provider, and the response's `is_indexed: false` is true at the moment it is
sent.

**Failure leaves the memory exactly as the save left it.** A provider outage,
a quota refusal or a crash in the indexing task logs a structured
`memory.index_failed` event (memory id, reason code, retryable — never content,
never a credential, never a provider body) and the row stays stored with
`embedding is null`. That state is the backlog: `POST /v1/memories/index`
drains it with `MemoryIndexer.index_pending`, oldest first. No column was added
— "pending" is already expressible, and a `failed_attempts` counter can be
added when a real backlog policy needs one.

Shutdown waits up to ten seconds for in-flight indexing; a task cancelled
after that leaves its memory pending, which is the same recoverable state.

### D3. A 429 is two different things

The provider answers 429 both for "slow down" and for "no credit". The adapter
now reads the one safe fragment of the error body — `error.code` (or
`error.type`), only when it is a short snake_case token — and maps a quota or
billing code to a new reason, `QUOTA_EXHAUSTED`, **not retryable**. Every other
429 stays `RATE_LIMITED`, retryable. The message, the request id and anything
else in the body never leave the adapter.

## Consequences

- The tool port gained an optional `after_commit` follow-up. It runs only after
  the tool's transaction committed and never after a refusal. One follow-up
  exists (`memory.save` → indexing); a second tool with a follow-up turns it
  into a table.
- `index_after_commit` never raises; its outcome (`INDEXED` / `SKIPPED` /
  `FAILED`) is logged and counted (`memory_indexing`, `memory_indexing_ms`).
- Without an embedding gateway (no `OPENAI_API_KEY`) nothing is scheduled;
  memories are stored and pending, as before.
- ~~Editing a memory's title or summary does **not** re-index it: the vector
  goes stale until the row is re-indexed by hand.~~ Superseded by the CML.1
  addendum below.
- No retry idempotency, no duplicate suppression, no automatic memory, no
  reranking — unchanged from ADR 0003 and out of scope here.

## Verification

`docs/verification-debt.md` (Closed Memory Loop). In short: unit tests on the
indexing primitives, the follow-up and the route; database-backed tests of the
whole loop with a keyword embedder, including isolation and the outage path;
and an opt-in test against the real provider
(`PULSE_LIVE_EMBEDDING_TEST=1`), never run by default.

## Addendum CML.1 — Edits clear the vector and re-index the same way

- **Status:** Accepted
- **Date:** 2026-09-27
- **Applies from:** CML.1 (a development milestone, not a product version)

The vector is computed from the title and the summary. After the loop closed,
an edit to either left the old vector in place with `is_indexed: true`, so a
memory question could rank a memory by words the user had replaced — the same
kind of trust failure this ADR's D2 exists to avoid.

### D4. A text edit invalidates in the edit's own transaction

`MemoryRepository.update` compares the supplied title and summary with the
current row and, when either actually changes, sets `embedding = null` **in the
same `UPDATE` that bumps the revision** — atomic with the revision append, so
no state exists in which the content and the vector disagree. The returned row
therefore reports `is_indexed: false` truthfully, and the client already renders
that state ("Not yet searchable by meaning"). Edits to category, tags,
importance or expiry do not touch the vector. No column and no migration: a
cleared vector is the pending state a fresh save already has.

### D5. Re-indexing reuses the save path's post-commit step

`PATCH /v1/memories/{id}` schedules `index_after_commit` through Starlette
`BackgroundTasks` — after the response, under the caller's own authenticated
session — exactly as `POST /v1/memories` does. It schedules only when a textual
field was supplied **and** the returned memory has no vector. That condition is
exact for every indexed memory; its one deliberate side effect is that a
still-pending memory whose text is re-sent unchanged gets a catch-up attempt,
which is the loop's normal behaviour for a pending row. A provider failure
leaves the memory pending with its new text; `POST /v1/memories/index` drains
it. There is no Brain edit tool, so the tool port is unchanged.

### Consequences

- The repository writes the embedding column only to clear it (edit, delete);
  it still never reads a vector.
- A text edit makes the memory briefly unsearchable by meaning (between the
  commit and the background re-index) instead of searchable by stale meaning.
- Verification: `docs/verification-debt.md` (CML.1) — route tests on the
  scheduling condition and the truthful response, PostgreSQL tests of the
  atomic invalidation, ranking after re-index, isolation, the outage path and
  rollback.
