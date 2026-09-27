# Pulse Smart Memory — Schema Foundation

TASK 11 and its prerequisite TASK 11-A. **No retrieval, no ranking, no
similarity** — those are TASK 13.

---

## 1. Canonical task order

| Task | Scope |
|---|---|
| **TASK 11-A** | Embedding Gateway |
| **TASK 11** | Memory schema + pgvector extension + vector column + repository |
| **TASK 12** | Explicit memory CRUD |
| **Closed Memory Loop** | Post-commit indexing after every save; recall on memory questions (ADR 0004) |
| **TASK 13** | Semantic retrieval + HNSW index + embedding population |

The HNSW index is deliberately not created in TASK 11. Building it against an
empty table means tuning it with no data to tune against, and its recall
interacts with the RLS `user_id` predicate in ways only measurement settles.

---

## 2. The Embedding Gateway (TASK 11-A)

Same shape as the Model Gateway: adapter boundary, explicit unavailability,
isolation enforced by tests.

| | |
|---|---|
| Provider | OpenAI, behind `EmbeddingAdapter` |
| Model | `text-embedding-3-small` |
| Dimensions | **1536** |
| Endpoint | `POST https://api.openai.com/v1/embeddings` |

### The unavailability rule, in embedding form

**A zero vector is a valid embedding** — it is what near-meaningless input
legitimately produces. So an unreachable provider must never be represented as
one. `Embedding` has no failure variant; failures raise
`EmbeddingUnavailableError` carrying a reason and retryability.

`NullEmbeddingAdapter` raises rather than returning an empty batch, which would
silently mean "none of these could be indexed" while looking like success.

### Dimension is a schema commitment

`memories.embedding` is `vector(1536)` and a future HNSW index is built for that
width. A wrong-width vector is therefore **never padded or truncated** — it is
refused with `DIMENSION_MISMATCH`, and checked twice: once in the adapter and
again at the gateway boundary, because that is the last point before a vector
reaches the database.

`CANONICAL_DIMENSIONS` is declared once and read by the gateway, the migration
and the tests, rather than three copies of the number.

### Batch order is part of the contract

The caller matches vectors back to memories positionally, so the adapter sorts
by the provider's own `index` field rather than trusting arrival order. A
reordered response would otherwise attach the wrong vector to the wrong memory —
silent, and invisible until retrieval starts returning nonsense.

### Its own circuit breaker

Embedding is not on the conversational latency path but it is on the *memory
write* path: without a breaker, an outage turns every save into a slow timeout.

The breaker is a small local implementation rather than an import from the Model
Gateway. Sharing would drag `model_gateway` types into embedding contracts and
couple two gateways that should be independently replaceable. Extracting a
shared reliability helper is worth doing when a third gateway needs one.

---

## 3. The schema (TASK 11)

`create extension if not exists vector` lives in the TASK 11 migration. TASK 03
migrations are untouched.

### memories

Beyond the Blueprint sketch:

| Column | Why |
|---|---|
| `tags text[]` | Master §11 and Smart Memory v0.2/v0.6. "Metadata filtering" is canonical and tags are the mechanism |
| `device_origin` | Smart Memory v0.6 §28 |
| `embedding vector(1536)` | **Nullable** — see below |
| `deleted_at` | Tombstone for convergence (TASK 26) |

**Why the vector column is nullable.** A memory is real the moment it is saved;
whether it has been indexed yet is a separate fact. `NOT NULL` would force
TASK 12 to either block a save on a provider call or write a placeholder vector
— and a placeholder is exactly the "zero vector as failure" confusion the
gateway refuses to allow.

### Deletion purges, the database enforces it

Deleting nulls the title, summary, tags and embedding, sets `deleted_at`, and
**removes the revision history** — revisions hold the content, so leaving them
would defeat the purge entirely.

Two constraints make this mandatory rather than merely intended:

- `memories_live_has_content` — a live memory must have a title
- `memories_tombstone_is_empty` — a tombstone must have nothing else

Setting `deleted_at` without purging is rejected by the database. A test asserts
exactly that.

`purge()` is separate from `delete()`: deleting lets peers converge, purging
removes the trace, and that is only correct once convergence no longer matters.

### Revisions are append-only

Every edit appends; nothing is overwritten, so *"why does Pulse think this?"*
always has an answer (Smart Memory v0.3 §16). The edit and its revision are one
transaction — a memory whose history disagrees with it is not reachable.

`memory_revisions` has **neither an UPDATE privilege nor an UPDATE policy**: the
`authenticated` role is granted only `select`, `insert` and `delete`, so an
attempted rewrite is refused by PostgreSQL before row level security is even
consulted. No legitimate path rewrites a past revision.

The payload carries no embedding — derived data would bloat every revision and
explain nothing about what changed.

### Row level security

Enabled *and* forced on both tables. `memory_revisions` is protected in its own
right: its payload holds the memory's content, so a policy guarding only the
parent would leak exactly what deletion removes. Its INSERT policy also requires
the referenced memory to belong to the caller, so a foreign key cannot become an
ownership bypass.

---

## 4. Known risk carried to TASK 13

**HNSW approximate search combined with RLS `user_id` filtering can reduce
effective recall.** Every memory query carries an implicit user predicate;
filtering an approximate result set afterwards can return far fewer rows than
requested, or none. The failure is silent and presents as *"Pulse forgot."*

TASK 13 must include **measured recall** as an acceptance criterion, plus
mitigation — pgvector iterative index scans, a tuned `ef_search`, and an exact
fallback below a row-count threshold.

Not solved in TASK 11.

---

## 5. Tests

| File | Needs a database | Covers |
|---|---|---|
| `test_embedding_gateway.py` | No | 20: unavailability rule, dimension refusal, batch integrity, breaker |
| `test_embedding_isolation.py` | No | 6: provider boundary, and that TASK 11 writes no embeddings |
| `test_memory_schema_db.py` | Yes | 29: extension and column, no vector index, RLS, ownership isolation, deletion and purge, revisions |


---

## 6. Explicit memory operations (TASK 12)

Blueprint §14.3's required controls, mapped onto `/v1/memories`:

| Control | Endpoint |
|---|---|
| List memories | `GET /v1/memories` |
| Edit memory | `PATCH /v1/memories/{id}` |
| Delete memory | `DELETE /v1/memories/{id}` |
| Delete all | `DELETE /v1/memories` (optional `?category=`) |
| Disable long-term memory | The `LONG_TERM_MEMORY` capability |
| Explain why a memory exists | `GET /v1/memories/{id}/explain` |
| Inspect | `GET /v1/memories/{id}` · `GET /v1/memories/{id}/revisions` |
| **Search memories** | **Not here — TASK 13** |

§14.3 lists search, but the canonical order gives "semantic/structured search
and relevance ranking" to TASK 13. Listing supports only the filters the schema
already indexes.

### Disabling memory closes reads too

"Disable long-term memory" is not a separate switch: it is the capability being
denied. Every route refuses — **including reads**. Blocking writes alone would
leave existing memories readable by a feature the user just switched off.

A paused capability refuses identically, so the emergency pause from TASK 05
covers memory without needing its own path.

### Fail-closed, twice

The route guard refuses before the handler runs; the service checks again. The
duplication is deliberate: the guard makes the failure declarative and early for
HTTP callers, and the service check means a non-HTTP caller — TASK 14's
candidate detection, TASK 15's context resolution — cannot reach memory by
skipping a decorator.

A test asserts that a denied capability produces **zero writes**.

### The source type cannot be forged

`MemoryService.save` has **no `source_type` parameter** and always writes
`EXPLICIT`. A caller able to label its own writes as explicit would make
`explain` meaningless — automatic detection (TASK 14) goes through the
repository with its own source type.

For the same reason `SaveMemoryRequest` carries no `source_type`, `confidence`
or `user_id`, and a structural test asserts it never gains one.

### Explicit saves from conversation (M7.2)

A person can also save a memory by asking in conversation (*"Jegyezd meg, hogy
szeretem a teát."*). The Brain executes `memory.save` (`docs/tools.md` §9), which
calls `MemoryService.save`. The result is therefore labelled `EXPLICIT` and gets
its first revision like any other explicit save, and the same capability check
applies. The title is the person's own words as extracted, and importance is
the default 50.

What this path does **not** do, by decision (ADR 0003): it runs no
sensitive-content screening — that belongs to candidate detection (§8), not to a
save the person asked for. It suppresses no duplicate titles. It is not
idempotent under retry, so a retried request can create a second, identical
memory. It is not automatic memory: §8 is unchanged and still unreachable.

### Content and index state are different facts

The API reports `is_indexed` — whether a semantic vector exists — and never the
vector. The repository selects `embedding is not null`, so the 1536 floats are
never loaded into the process and no caller can read or write one outside the
Embedding Gateway.

**TASK 12 generates no embeddings.** A memory saved here has `is_indexed: false`
until TASK 13 indexes it.

### An edit re-confirms

A user correcting a memory means the corrected version. Leaving it
`UNCONFIRMED` would let a later task treat a deliberately fixed memory as
doubtful, so an edit sets `CONFIRMED`.

### Deleting twice is not found

Removing something that is not there is worth saying out loud rather than
reporting a silent success. A deleted memory is never returned as an empty
shell either — its content is gone, so showing the husk is worse than saying it
is not there.


---

## 7. Retrieval (TASK 13)

### The recall problem, measured

HNSW finds approximate nearest neighbours **globally**; RLS then drops other
users' rows. Naively combined:

```
HNSW returns k global neighbours -> RLS drops everyone else's
  -> far fewer than k of the caller's remain -> Pulse looks like it forgot
```

Measured on a simulated 10,000-row corpus across 50 users, asking for k=10:

| Strategy | Returned | Recall |
|---|---|---|
| Fetch k globally, then filter | 0/10 | **0%** |
| Oversample ×5 | 0/10 | 0% |
| Oversample ×20 | 0/10 | 0% |
| Oversample ×50 | 4/10 | 40% |
| Iterative scan | 10/10 | 80% |
| **Exact scan over own rows** | 10/10 | **100%** |

Oversampling — the obvious fix — is not one. At ×50 it still loses more than
half the true neighbours.

### The implemented policy

| Condition | Path | Recall |
|---|---|---|
| ≤ 2,000 indexed memories | Exact sequential scan | Perfect |
| > 2,000 | HNSW + `hnsw.iterative_scan = relaxed_order`, `ef_search` scaled to the request | Approximate |
| Indexed path under-delivered | Exact fallback | Perfect |

Most users sit below the threshold for a long time, so **the common case is
exact by construction rather than by tuning**.

`RetrievalResult` reports `strategy`, `candidates_examined` and
`exact_verified`, because recall is only measurable if the path that produced a
result is observable.

**An honest limitation.** The under-delivery fallback triggers on *count*, not
recall. The simulation shows the iterative path returning a full 10/10 while
still losing 20% of true neighbours — a full result set is not proof of good
recall. Above the threshold, approximation loss is accepted and unmeasured in
production. Detecting it would need periodic sampling against exact ground
truth, which belongs with observability (TASK 23).

### Ownership

Every query runs under RLS **and** carries an explicit `user_id` predicate. The
redundancy is deliberate: a vector match belonging to another user cannot reach
the application layer even if a policy were misconfigured. No service-role
access anywhere in retrieval.

`test_another_users_closer_match_never_surfaces` makes the other user's memory
an *exact* match for the query — closer than anything the caller owns — so the
test fails loudly if ownership filtering ever moves after the application layer.

### Ranking is not distance

Smart Memory v0.4 §18.4: **relevance, importance and freshness**.

```
score = 0.60·relevance + 0.20·importance + 0.20·freshness
        + 0.05 if CONFIRMED
        − 0.15 if SUPERSEDED
        × 0.5  if expired
```

Relevance dominates because it is the only signal that knows what was asked.
Freshness decays exponentially with a 60-day half-life — the gap between
yesterday and last week matters more than between one year and two.

Weights are a **starting point, not a result**. Brain v0.5 §42 asks for
coefficients calibrated from evaluation data; none exists yet.

**Nothing is ever dropped.** Smart Memory v0.2 §9 requires importance to
influence order without hiding lower-ranked memories, and the same applies to
every other signal — expired and superseded memories rank down but stay
retrievable, because the user may be asking precisely about the thing that
lapsed. Truncation is the caller's explicit `limit`, never a silent threshold.

### Confidence has a margin rule

Smart Memory v0.4 §19 bands the top score, but a band alone is not enough: a
high score with a near-identical runner-up means the query was **ambiguous**,
not that the answer is certain. Confidence therefore requires both a band and a
lead over second place. Without the margin rule, an assistant answers the wrong
question confidently.

### Indexing is never on the save path

A user asking Pulse to remember something must not wait on an embedding
provider, and must not lose the memory if that provider is down. `POST
/v1/memories/index` drains the backlog; a save stores content immediately with
`is_indexed: false`.

**Since the Closed Memory Loop (ADR 0004) indexing follows every save on its
own.** Once the save's transaction has committed, `index_after_commit` opens a
second short-lived session as the owner and writes the vector: from a
conversation turn as a tracked background task (the `Saved: <title>` reply is
not delayed), from `POST /v1/memories` as a Starlette background task after
the response. A provider failure logs `memory.index_failed` with the memory id,
the reason code and whether a retry could help — never content, never a
credential — and leaves the row pending for the drain.

**An edit that changes the title or the summary clears the vector in the edit's
own transaction (CML.1, ADR 0004 D4/D5).** The `PATCH` response then reports
`is_indexed: false` truthfully, and the same `index_after_commit` runs after the
response under the caller's session to rebuild it — so recall follows the new
text, never the replaced one. Edits to category, tags, importance or expiry
leave the vector alone. A memory is therefore briefly not searchable by meaning
after a text edit, rather than searchable by stale meaning.

**The backlog catches up on its own (CML.2, ADR 0004 D6/D7).** Every
successful post-commit index goes on to drain the same owner's pending
memories, up to one batch, in a second owner session; and a memory question
first indexes up to eight pending memories, then recalls. Both are bounded,
both run only when the gateway is usable, and a failure in either is logged
(`memory.index_catch_up`, counts only) and swallowed. `POST /v1/memories/index`
remains the manual drain; nothing schedules it.

When embeddings are unavailable, search returns **503** rather than an empty
list — an empty result means "you have nothing like that", and reporting an
outage that way would teach a user their memories had vanished.

### Route ordering is load-bearing

`/v1/memories/search` and `/index` are declared **before** `/{memory_id}`.
FastAPI matches in declaration order, so the parameterised route would
otherwise swallow them and reject "search" as a malformed UUID. A test asserts
the ordering.


---

## 8. Candidate detection (TASK 14)

> **"Candidate" here means a proposed memory extracted from conversation.**
> Unrelated to a TASK 13 retrieval candidate despite the shared word.

### Nothing is stored without authorization

The central rule. `review()` never writes a memory — it reads existing ones only
to check for duplicates. A memory is created by exactly two paths:

* the user explicitly accepts a proposal, or
* the candidate is HIGH confidence, the category is enabled, automatic saving
  is on, and the content is neither sensitive nor temporary.

`FEATURE_AUTO_MEMORY` ships **false** by canonical decision, so the effective
mode is ASK and the second path is currently unreachable.

**Confidence never overrides permission** (v0.7 §36). A HIGH-confidence
candidate with the capability denied returns `BLOCKED_NO_PERMISSION`, and the
permission check runs *before* the duplicate scan — checking for duplicates
would itself be a memory read.

### Deterministic, not model-driven

Smart Memory v0.4 §22 asks for determinism; Brain v0.5 §42 warns against
coefficients fixed by intuition. But the deciding reason is explainability:
when a user asks *"why did you save that?"*, **"these three phrases matched"**
is an answer. **"The model was 0.8 confident"** is not.

A model-assisted detector can sit behind the same interface later, subject to
the same gates.

### Signals (v0.7 §35)

`EXPLICIT_REQUEST` · `INTENT` · `PREFERENCE` · `COMMITMENT` · `PERSONAL_FACT` ·
`CORRECTION`. Multiple signals raise confidence, combined with **diminishing
returns** rather than summed — otherwise four hedges outrank one clear
instruction.

At most one signal per type, and **the strongest match within a type wins**.
Taking the first match instead let a weak pattern shadow a strong one: "tomorrow"
(0.25) hid "I have a dentist appointment" (0.45), turning an obvious commitment
into something too weak to act on.

### Two overrides sit above confidence

**Sensitive content is never proposed automatically** — credentials, card
numbers, national identifiers, health information. A high-confidence detection
of a password is a reason to be *more* careful, not less. The sensitivity reason
names the *category* and never echoes the matched text.

**Temporary information is never automatic** (v0.5 §25). "Buy milk for tonight"
is not a lasting fact about someone.

### Acceptance re-derives rather than trusts

`POST /v1/memories/candidates/accept` takes the **original text** and runs
detection again server-side. Without that, a client could post arbitrary content
and have it recorded as `AUTOMATIC` — Pulse would tell the user it noticed
something it never noticed, making `explain()` untrue.

An accepted memory is `AUTOMATIC` + `CONFIRMED`: the user approved it, but Pulse
proposed it, and `explain()` must keep saying so.

### Duplicates

Title similarity at 0.85, over the caller's own memories in the same category.
Not vector similarity: embedding on every conversational turn would put a
provider call on the latency path and break detection whenever the provider is
down.

### Endpoints

| Method | Path | Stores? |
|---|---|---|
| `POST` | `/v1/memories/candidates` | **No** — proposal only |
| `POST` | `/v1/memories/candidates/accept` | Yes, on explicit acceptance |

---

## 9. Schema conflicts reported by TASK 14

Neither was added. Both block canonical behaviour.

**1. No candidate/review-queue table.** v0.7 §37 requires a Memory Center review
queue holding *recently detected* memories for later approval. The current schema
can only represent a stored memory, and putting proposals in `memories` would
make them listable and searchable — that is *saving* them, which TASK 14 must not
do. Detection is therefore **synchronous**: detect → review → accept in one
exchange, with the client holding the proposal. A durable queue needs a table.

**2. No save-mode setting.** v0.1 §4 requires three user-selectable modes —
manual only, ask before saving, smart automatic for selected categories. There is
no column, so the mode is derived from `FEATURE_AUTO_MEMORY`, which is
process-wide rather than per user.

**3. No per-category enablement.** v0.3 §14 says automatic detection must always
respect user-selected categories. There is no per-category setting, so
`_category_enabled` currently returns `True` for everything. The gate exists so
it has one place to live when the column arrives.
