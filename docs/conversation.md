# Pulse Conversation Pipeline

One user message becomes: **persist the user turn → run the Brain → stream the
reply → persist the assistant turn.** Each stage has a rule that is easy to get
wrong, so they are stated rather than left implicit.

---

## 1. Persistence ordering

```
1. persist the user turn        own transaction, closed before generation
2. read history                 same transaction
3. run the Brain                no database connection held
4. persist the assistant turn   fresh transaction, only on completion
```

**The user turn is written before generation starts.** The user said it; that
fact does not depend on whether Pulse manages to answer. If persistence and
generation shared a transaction, a model outage would erase the user's own
message — which is both wrong and the kind of bug that only shows up during an
incident.

**No database transaction is held across the stream.** A turn can last tens of
seconds. Holding a pooled connection open for its duration would pin it and,
under transaction-mode pooling, block other work for no benefit.

Within `append_turn`, content is written first and the turn second. The foreign
key is `DEFERRABLE INITIALLY DEFERRED` so the order is not forced by the
database, but writing content first means a crash between the statements leaves
an orphaned content row rather than a turn pointing at nothing — and the TASK 03
cleanup trigger is built for exactly that direction.

---

## 2. No false COMPLETE

The assistant turn is persisted **only** when the stream emits
`response_completed`. A stream that errors, is cancelled, or simply stops
mid-sentence writes nothing.

| Outcome | Persisted | Emitted |
|---|---|---|
| Complete | user + assistant | `…` `response_completed` |
| Failed mid-stream | user only | `…` `error` |
| Cancelled | user only | partial, then stops |
| Model outage before any output | user only | `error` |
| Completed but empty | user only | `response_completed` |

The last row matters: a completion carrying no text does not create a blank
assistant turn, because an empty turn in history is indistinguishable from one
that was lost.

### The honest consequence

**Partial output the user saw on screen is not stored.** The schema has no field
to mark a turn as truncated, and inventing one silently was not an option (see
§6). So a cut-off reply leaves no record, and a follow-up "continue that" has
nothing to continue from.

For a product built on continuity this is a real gap, not a neat trade-off. It
is recorded as a schema requirement rather than worked around.

---

## 3. Idempotency without a new table

Blueprint §19 asks write endpoints to be idempotent where practical. Rather than
inventing an idempotency-key table, **the client supplies the turn's UUID**.

The primary key then *is* the idempotency key:

- a replayed request finds the existing turn and is reported as already sent —
  no second turn, no second model call, no second charge;
- a request that loses an insert race violates the primary key and aborts its
  transaction, leaving nothing behind.

Durable across replicas and restarts, because the guarantee lives in the
database rather than in a process cache. A turn id belonging to another user
simply is not visible under RLS, so guessing one gains nothing.

**Since M8.1 the turn id keys the whole turn** (ADR 0003 addendum). A memory
saved by the turn is stored under an id derived from the turn id, the assistant
reply under `uuid5(ASSISTANT_TURN_NAMESPACE, user_turn_id)`, and a replayed
`turn_id` *completes* the turn instead of refusing it:

- reply stored → streamed back verbatim, no model call (`response_started`
  carries `replayed: true`);
- no reply but the turn's memory exists → `Saved: <title>` reconstructed from it,
  persisted as the reply, no model call;
- neither → the Brain runs again for the same turn; its write is idempotent, so
  the outcome is one memory and one reply.

A `turn_id` naming a reply or another conversation's turn is still refused as
already sent. **The current client sends no `turn_id`** (M8.2), so from the app a
re-send is still a new turn; from any caller that supplies one, the guarantee is
end to end.

---

## 4. Streaming and cancellation

```
Brain events → app/api/sse.py → text/event-stream
```

```
event: text_delta
data: {"trace_id":"…","text":"hello"}
```

The named `event:` field lets a browser `EventSource` dispatch by type without
parsing the body. `X-Accel-Buffering: no` and `Cache-Control: no-transform` stop
intermediaries turning a live stream into one delayed lump.

The **request id is returned in a header before the body starts**, so a client
can cancel a stream it has only just begun receiving.

Two cancellation paths:

- **Disconnect** — the ASGI server cancels the generator; cleanup runs in a
  `finally`, so no assistant turn is written.
- **Explicit** — `POST /v1/streams/{request_id}/cancel`. Needed because the
  normal voice case is the user tapping stop while the connection stays open.

Cancelling is **not a failure**. Brain v0.6 §54 treats interruption as a
legitimate ending, so nothing is recorded as an error.

The registry is keyed by `(user_id, request_id)`. Including the user is not
redundant: without it, knowing a request id would be enough to cancel a
stranger's stream. A cancel that matches nothing returns **404** — reporting a
miss as a success is the same class of untruth as reporting a failed action as
complete.

**Scope limit:** the registry is per process. With more than one replica and no
session affinity, a cancel can land on an instance that does not hold the
stream. Recorded in the verification debt.

---

## 5. Where the Brain sits

```
ConversationService
  → BrainOrchestrator.stream()      decides: intent, permissions, capabilities
      → ResponseGenerator (port)    injected
          → ModelResponseGenerator  TASK 08
              → ModelGateway        TASK 07
```

The Brain gained one additive port, `ResponseGenerator`. Without it the Brain
could decide but not answer, and the conversation layer would have to call the
model itself — moving orchestration out of the Brain and breaking the invariant
that nothing calls Pulse's modules around it.

`app.brain` still imports nothing from `app.model_gateway`. The generator is
injected at construction, so the Brain never learns which provider exists.

Permission checks open their own short-lived session rather than holding one for
the stream's lifetime, for the same pooling reason as §1.

---

## 6. The schema field this task wanted and did not add

`conversation_turns` has no status, finish reason or truncation marker. Storing
a partial reply would therefore make it **indistinguishable from a complete
one** — precisely the false-COMPLETE state this task must not create.

Two options existed. Add a column to TASK 03's approved schema, or persist only
completed turns. The instruction was to stop and report rather than silently
change TASK 03, so partial replies are dropped and the requirement is recorded:

> `conversation_turns` needs a way to mark a turn as truncated — a status column
> or a finish-reason column — before partial replies can be persisted honestly.
> TASK 25 (Failure & Fallback) is the natural owner; TASK 26 (Synchronization)
> will also need it, since a partial turn must not converge as a complete one.

This is reported, not blocking: the pipeline is correct without it, just lossier.

---

## 7. Endpoints

| Method | Path | Notes |
|---|---|---|
| `POST` | `/v1/conversations` | 201 |
| `GET` | `/v1/conversations` | Addition: lets a client resume |
| `GET` | `/v1/conversations/{id}` | 404 for missing *and* not-yours |
| `GET` | `/v1/conversations/{id}/turns` | Addition: history for rendering |
| `POST` | `/v1/conversations/{id}/turns` | Blocking; returns `completed` |
| `POST` | `/v1/conversations/{id}/turns/stream` | Addition: the SSE path Master §21 requires |
| `POST` | `/v1/streams/{request_id}/cancel` | Addition: server-side termination |

The first, third and fifth are Blueprint §18. The four additions each exist for
a stated reason rather than convenience.

**No request model carries a user id**, and a structural test asserts none ever
gains one. Ownership comes from the verified token; the capability to write is
enforced by RLS underneath.

---

## 8. History window

The last 20 turns are replayed to the model. Bounded deliberately and named as a
placeholder: the Context Engine (TASK 15) decides what is actually relevant, and
until it exists a fixed window is honest about being a stopgap rather than
pretending to be memory.

---

## 9. Tests

| File | Needs a database | Covers |
|---|---|---|
| `test_conversation_pipeline.py` | No | 10 tests: streaming lifecycle, early stop, generator failure, cancellation, permission denial never reaching the model, message assembly |
| `test_sse_and_streams.py` | No | 14 tests: frame format, newline and unicode handling, every event type, registry ownership and cancellation |
| `test_conversation_routes.py` | No | 14 tests: authentication on all seven routes, 404 symmetry, ownership never from the body, streaming contract |
| `test_conversation_db.py` | Yes | 14 tests: RLS ownership, persistence ordering, idempotency via the primary key, orphan cleanup through the real write path |


---

## 10. Turn convergence (TASK 26)

> A turn becomes COMPLETE only if a genuine `response_completed` arrived, **no
> failure preceded it**, and there is content to store.

TASK 08 enforced this with two local variables inside the streaming loop. That
was right for the cases it considered and wrong for three it did not. The
decision now lives in `TurnCompletion` — one gate, asked once.

### Defects this fixed

| Defect | Before | Now |
|---|---|---|
| Content arriving **after** completion | absorbed into the stored reply | rejected, `AFTER_TERMINAL` |
| `error` then `response_completed` | reported complete | failure wins, `COMPLETION_AFTER_FAILURE` |
| Duplicate/retried request | random assistant turn id → duplicate reply | deterministic id, refused by primary key |
| `run_turn` | its own weaker rule | same tracker as streaming |

### Terminal means terminal

Once a turn ends, nothing changes it. Content after the end is refused, a
completion after a failure is refused, a duplicate completion is recorded rather
than doubled. Two asymmetries are deliberate:

- an **error after completion does not un-complete** a turn the user already
  received in full;
- a **cancel after completion is ignored** — a socket closing a moment later
  does not retroactively cancel a finished answer.

### Cancellation never fabricates a completion

Disconnect and interruption are caught as `CancelledError`/`GeneratorExit`,
recorded as `CANCELLED`, and re-raised — so the persistence check below is never
reached and no completion is invented.

### Idempotency

The assistant turn id is `uuid5` of the **user turn id** (M8.1; it was the
request id before). Deterministic, so a duplicated or retried request for the
same turn derives the same id and the primary key refuses the second — and a
replay finds the stored reply under it. Idempotency in the database, exactly as
for user turns.

### Retry compatibility

`emitted_content` reports whether text has already reached the client. TASK 25
never retries streaming, so an answer the user has partly seen is never replayed
— asserted structurally against `model_gateway/gateway.py`.

### The server is authoritative

The client also treats a stream ending without `response_completed` as an error
(TASK 20), but that is a **second opinion**. A client can be old, modified or
replaced by a script; only the server decides what is stored. The tracker never
raises on a malformed stream either — a bug is recorded and survived, not turned
into a failure mid-flight.
