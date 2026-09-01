# Pulse Performance Pass (TASK 28)

Measure and optimize time-to-first-response, voice latency, database queries and
model routing overhead.

Acceptance: *agreed beta latency targets are met **or documented with measured
limitations**.* No live providers, database or device exist in this environment,
so the first half cannot be claimed. This document is the second half, and it is
explicit about which numbers are measured and which are budgets awaiting
measurement.

---

## 1. Two defects found and fixed

### The history window fetched the wrong end of the conversation

`list_turns` returns rows **ascending from the oldest** with a limit. Both
callers then sliced the tail:

```
history = await repository.list_turns(conversation_id)   # oldest 100
window  = history[-20:]                                  # turns 81..100
```

Past the limit this silently stops returning anything recent:

| Conversation length | Model saw | Should have seen |
|---|---|---|
| 50 turns | 31–50 | 31–50 ✓ |
| 150 turns | **81–100** | 131–150 |
| 300 turns | **81–100** | 281–300 |
| 600 turns (context) | **189–200** | 589–600 |

So a long-running conversation froze: from turn 100 onward the model received
the same twenty ancient turns forever. A correctness defect that presents as a
quality problem, which is why it survived — nothing errors, the answers just
quietly stop making sense.

Fixed with `list_recent_turns`, ordering **descending in SQL** and reversing in
Python. The existing
`conversation_turns_conversation_id_created_at_idx` supports either direction,
so **no migration was needed**.

Rows fetched per turn also drop: **100 → 20** in the conversation pipeline and
**200 → 12** in the Context Engine.

### The rate limiter leaked memory

Buckets were created per identity and never removed. Measured: 50,000 distinct
identities produced 50,000 permanent dict entries. A long-running instance
serving many users grows steadily — a slow outage rather than a visible bug.

Fixed with an amortised sweep every 1,000 checks, dropping buckets whose window
has entirely expired. Amortised rather than per-call because sweeping on every
request would make the hot path proportional to the number of identities ever
seen, which is the exact cost the sweep removes. Measured after the fix: 13,191
buckets → 1, active identities retained, an in-window limit still enforced, and
the hot path unchanged at **4.13 µs**.

---

## 2. Measured CPU cost per turn

Real execution, median of 5–7 runs, Python 3.12 in this container. This is the
work Pulse does *around* a provider call.

| Operation | Measured | Budget |
|---|---|---|
| Permission `evaluate()` | **1.07 µs** | 10 µs |
| Rate limit `check()` | **4.13 µs** | 25 µs |
| Log `safe_fields()` | **4.17 µs** | 50 µs |
| Injection `wrap_all()` (5 memories) | **2.35 µs** | 100 µs |
| Tool `validate()` | **2.60 µs** | 50 µs |
| Log `scrub()` (200 chars) | **23.0 µs** | 100 µs |
| Language `detect()` | **27.4 µs** | 500 µs |
| Turn convergence (121 events) | **29.0 µs** | 1 ms |
| Context `allocate()` (18 items) | **137 µs** | 1 ms |

Total non-provider CPU is well under a millisecond, against a model call
measured in hundreds. **Pulse's own overhead is not the latency problem**, and
optimising it further would be effort spent where no user could notice.

### One number worth knowing before it changes

The rate limiter's prune is proportional to **requests in the window**, not to
users. At the shipped limit of 120 that is ≤120 timestamps:

| Configured limit | Cost per check |
|---|---|
| 120 (shipped) | 4.11 µs |
| 1,000 | 20.6 µs |
| 10,000 | 179 µs |
| 100,000 | 913 µs |

Raising the limit is not free. Anyone changing it should see this table first.

---

## 3. Instrumentation added

`time_to_first_token_ms` — the metric that matters for perceived speed, measured
at the **first visible token**, not the first event. `response_started` arrives
before any content and would flatter the number. Total turn duration is a poor
proxy: a long answer that starts instantly feels fast; a short one that stalls
for three seconds feels broken.

`turn_duration_ms` — labelled with the turn's outcome, because a fast failure
and a fast success are different facts.

`model_routing_ms` — routing overhead is pure CPU, so if it ever appears next to
a provider call, the scoring is wrong rather than the network.

---

## 4. Budgets awaiting measurement

**Not met, not claimed — no target has been agreed, and nothing here can measure
them.** Recorded so the beta has something to measure against.

| Stage | Proposed budget | Why |
|---|---|---|
| Time to first token (text) | 1.5 s p95 | Beyond this a reply feels stalled |
| Voice acknowledgement | 300 ms p95 | Master §10 asks for fast perceived acknowledgement |
| Voice round trip | 2.0 s p95 | Conversational turn-taking breaks down past this |
| Memory retrieval | 200 ms p95 | Runs inside the turn, before generation |
| DB query (indexed) | 50 ms p95 | |
| Model routing overhead | 5 ms p95 | Pure CPU; measured at microseconds today |

These need a live deployment, real providers and a populated database.
