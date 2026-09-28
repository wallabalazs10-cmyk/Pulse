# Pulse Brain

The orchestration boundary. The Brain coordinates Pulse's modules rather than
replacing them (Brain v0.1 §1): nothing calls those modules around it, and no
module transitions state — modules return results, and the orchestrator decides
what they mean.

> **TASK 06 delivers the skeleton**: the flow, the guarantees and the seams. It
> does not call a model. Provider integration is TASK 07.

---

## 1. Four guarantees, enforced rather than reviewed

**The permission gate cannot be skipped.** `EXECUTION` is unreachable without
passing `PERMISSION_CHECK` — the transition table has no other route. A test
walks every path from `RECEIVED` and asserts no path exists.

**Model output is never authorization.** An extractor proposes an `Intent`; the
orchestrator recomputes every security-sensitive field from the routing table.
`Intent.with_server_authority` unions the proposal with the server's values and
takes the **higher** risk level, so a model can make Pulse more careful but
never less. Dropping a required permission is impossible by construction.

**Failure is never reported as success.** `COMPLETE` is reachable only from
`RESPONSE_GENERATION`, and `FAILURE` / `CANCELLED` / `TIMEOUT` are terminal.
`succeeded` means *reached COMPLETE* — not "terminal and not failed", because
clarification and cancellation are legitimate endings that did not deliver an
answer, and conflating them is how a system starts claiming things it did not do
(Brain v0.1 §11).

**A missing capability stops the run early.** Unimplemented capabilities are
refused in `CAPABILITY_SELECTION`, before anything is gathered, so a request
cannot get halfway through a plan that was never going to work (Brain v0.4 §33:
report, never silently degrade).

---

## 2. The loop

Brain v0.1 §13:

```
RECEIVED
  → UNDERSTANDING          extract intent, then apply server authority
  → CONTEXT_RESOLUTION     active conversation (TASK 15)
  → PERMISSION_CHECK       every required capability, server-side
  → CAPABILITY_SELECTION   smallest sufficient set; refuse the unimplemented
  → INFORMATION_GATHERING  independent reads in parallel
  → CONFIDENCE_EVALUATION  low confidence blocks risky action
  → [ACTION_CONFIRMATION]  writes only
  → [EXECUTION]            tools (TASK 18; reached for memory.save from M7.2, §11)
  → [VERIFICATION]         confirm the result, don't trust it (v0.6 §53)
  → RESPONSE_GENERATION
  → COMPLETE
```

Branches: `CLARIFICATION` (return to the user rather than guess),
`FAILURE`, `CANCELLED` (the user may interrupt at any point, v0.6 §54),
`TIMEOUT`. All four are reachable from any active state.

**A missing permission is not a failure.** `PERMISSION_CHECK` →
`RESPONSE_GENERATION` → `COMPLETE`, carrying an explanation of what Pulse needs
(Brain v0.1 §4). The run succeeded; it just answered with a request rather than
an answer.

---

## 3. Intent schema

`Intent` / `ExecutionContext` / `Decision` (Blueprint §11.1), with the field
union from Master §7 and Brain v0.2 §16. Versioned — `INTENT_SCHEMA_VERSION` —
so an old trace stays interpretable.

The split matters: `ExecutionContext` holds what is *never* model-derived —
request id, user id, device, approved permissions, selected model. `Intent`
holds what a model proposed. Keeping them in separate objects makes it obvious
which values are untrusted.

**Confidence is a band**, not a float. The corpus deliberately declines to fix
numeric thresholds (Brain v0.5 §42: calibrate from evaluation data, not
intuition), and bands keep the rules honest until TASK 13/14 produce that data.

---

## 4. Routing

`routing.ROUTING_TABLE` maps each request type to the capabilities, permissions
and risk it requires. This table is the server authority.

| Request type | Capabilities | Permissions | Risk |
|---|---|---|---|
| `CONVERSATION` | context | — | LOW |
| `INFORMATION` | context, knowledge | — | LOW |
| `MEMORY_RETRIEVAL` | context, memory.read | LONG_TERM_MEMORY | LOW |
| `MEMORY_UPDATE` | context, memory.write | LONG_TERM_MEMORY | MEDIUM |
| `ACTION` | context, tools | — | MEDIUM |
| `AUTOMATION` | context, tools | NOTIFICATIONS | HIGH |
| `VISION_ANALYSIS` | context, **vision** | SCREEN_VISION | MEDIUM |
| `NAVIGATION` / `CLARIFICATION` | context | — | LOW |
| `MIXED` | context | — | MEDIUM |

A message may carry several types (v0.2 §17), so the result is the union of
their rules and the **highest** risk among them — the safe direction when a
request is ambiguous. An unclassified request falls back to conversation, which
requires nothing: a guess must not earn capabilities.

A `LIVE` freshness requirement forces a knowledge source regardless of type,
because time-sensitive facts never come from model knowledge (Master §13).

**Vision routes somewhere explicit and is then refused twice** — the capability
is unimplemented, and `SCREEN_VISION` is a permission the Permission Center can
never grant.

---

## 5. Ports

Protocols, not implementations, so each later task supplies the real thing
without the orchestrator changing shape (Brain v0.4 §32/§37).

| Port | Owner |
|---|---|
| `IntentExtractor` | TASK 07–08 |
| `ContextResolver` | TASK 15 |
| `MemoryPort` | TASK 12–13 |
| `KnowledgePort` | TASK 16 |
| `ToolPort` | TASK 18; supplied to every turn from M7.1 (`_SessionScopedToolPort`, §11) |

Every port has a null implementation. **These are not test doubles** — they are
what a build that has not reached that task actually runs, and each reports its
absence by name rather than returning a plausible empty value. An empty result
would read as *"the user has no memories"* rather than *"memory does not exist
yet"*, and that difference is the whole point of Brain v0.4 §33.

---

## 6. Event contract

Defined here, not in a transport, so the client keeps one state machine:

```
response_started · text_delta · audio_started · audio_chunk ·
tool_status · response_completed · error
```

TASK 08 encodes these over SSE; TASK 09 over WebSocket. Every event carries
`trace_id`, so a stream can be correlated with the decision trace it produced.
Error codes follow Master §20.

---

## 7. Decision trace

Brain v0.1 §12 asks for traceability *while minimising stored private content*.
Both halves matter, so a trace records the **shape** of a decision — states,
rationale codes, capability names, timings — and never the user's words, memory
contents or knowledge results.

The rule for anything added later: **if a field could contain something the user
said, it does not belong here.** A test feeds a secret through the loop and
asserts it does not appear in the serialised trace.

---

## 8. Parallelism

Independent read-only operations run together (Brain v0.2 §20). Writes are not
gathered at all — they are executed, sequentially, after confirmation (v0.6
§52). An irreversible action must never hide inside a larger plan, which is why
`Intent.is_write()` treats a mixed request containing an action as a write.

---

## 9. What TASK 06 does not do

No model calls, no provider adapters, no model router scoring, no tool
execution, no plan state machine, no routes. The Brain registers nothing —
conversation endpoints arrive in TASK 08.

`ACTION_CONFIRMATION` originally terminated in `CLARIFICATION`, because the
confirmation UI and the tool gateway did not exist. **Superseded in M7.2 (§11):**
a write with a tool behind it (`MEMORY_UPDATE` → `memory.save`) is executed. A
write with no tool behind it (`ACTION`, `AUTOMATION`, or a mixed request that
contains one) still terminates in `CLARIFICATION`, so it stops and asks rather
than pretending to act.

---

## 10. Tests

| File | Covers |
|---|---|
| `test_brain_states.py` | 14 tests: exhaustive transition pairs, the permission-gate walk, `COMPLETE` predecessors, terminal behaviour, the documented loop |
| `test_brain_intent.py` | 20 tests: schema versioning, server authority in both directions, routing per request type, read vs write |
| `test_brain_orchestrator.py` | 20 tests: the loop end to end, permission enforcement, unavailable capabilities, confidence, failure handling, parallel reads, trace privacy |
| `test_brain_events.py` | 7 tests: the exact event and error-code sets, trace correlation, immutability |

None need a database or a model.

---

## 11. Write execution (M7.1–M7.2)

M7.1 gave every conversation turn a real `ToolPort`. M7.2 made one write reachable
from it: an **explicit** request to remember something. The decisions behind it —
confirmation, argument source, scope, and the known gaps — are recorded in
`docs/decisions/0003-explicit-memory-write-path.md`. M7.1 and M7.2 are
development milestones, not product versions.

### The verified path

```
"Jegyezd meg, hogy szeretem a teát."
  → ModelIntentExtractor              structured output, validated
  → RequestType.MEMORY_UPDATE
  → Intent.entities                   memory.title / memory.summary / memory.category
  → BrainOrchestrator                 server authority → MEMORY_WRITE, LONG_TERM_MEMORY, MEDIUM
  → PERMISSION_CHECK                  _SessionScopedPermissions
  → CONFIDENCE_EVALUATION             LOW + MEDIUM is refused here
  → ACTION_CONFIRMATION               per tool definition (gateway), no Brain round-trip
  → EXECUTION                         _SessionScopedToolPort → authenticated_session(user_id)
                                      → ToolGateway → PermissionCenter → memory.save → PostgreSQL
  → VERIFICATION                      read-back inside the gateway; port.verify() must agree
  → RESPONSE_GENERATION               deterministic "Saved: <title>", no model call
  → COMPLETE
```

### Who is responsible for what

| Stage | Where | What it guarantees |
|---|---|---|
| Extraction | `app/conversation/extraction.py` | Only `MEMORY_UPDATE` among write types. Title kept only if a non-empty string ≤ 200 chars (refused, never truncated); summary ≤ 4000; category only from `MemoryCategory`. No usable title → `MEMORY_UPDATE` is dropped, never invented. Proposes no permission, capability or risk. |
| Authorization | routing table, `_SessionScopedPermissions`, `PermissionCenter`, `MemoryService` | `LONG_TERM_MEMORY` is required by server-side routing and checked by the Brain, again by the gateway, and again by `MemoryService`. A denial in the Brain answers with a permission explanation and never reaches the tool. |
| Tool validation | `ToolGateway` | Arguments come from `memory.*` entities only and are validated against `memory.save`'s schema (`additionalProperties: false`). Confirmation follows the tool definition; `memory.save` requires none. |
| Persistence | `_SessionScopedToolPort`, `memory.save`, `MemoryService` | One short-lived, RLS-scoped transaction per call, bound to the turn's user. Ownership comes from the session, never from the payload. The memory is labelled `EXPLICIT`, with a revision. |
| Verification | `memory.save.verify`, `ToolGateway`, orchestrator | The gateway verifies by read-back before the transaction ends; the orchestrator also calls `ToolPort.verify()`, and `False` is a failure. |
| Response | orchestrator | `Saved: <title>` from the executed arguments, then `response_completed`. The response generator is not called. |

`handle()` and `stream()` share one helper (`_execute_write`), so the tool call,
verification, error mapping and reply cannot drift between them.

### Events and error mapping

`tool_status` (the existing event) carries `started` before execution, then
`completed` after verification or `failed` on any failure. A failure never
yields `response_completed`, so no assistant turn is stored.

| What happened | State | Error code | Message |
|---|---|---|---|
| Gateway refused (validation, permission, execution) | `FAILURE` | `TOOL_FAILED` | the gateway's user-safe `ToolResult.message` |
| Executed but not verified | `FAILURE` | `TOOL_FAILED` | "The action ran but I couldn't confirm it worked." |
| Tool definition requires confirmation | `FAILURE` | `VALIDATION_ERROR` | the gateway's question |
| Unexpected exception | `FAILURE` | `INTERNAL_ERROR` | "Something went wrong on my side." |

Tool refusals reach the Brain as `ToolFailed` (a `BrainError` carrying
`tool_id` and `failed_step`). Exception text, stack traces and SQL stay in the
server log. The decision trace records tool ids and step names, never the title.

### Rollback boundary

`_SessionScopedToolPort` runs each call inside `authenticated_session`, whose
transaction rolls back when an exception leaves it. Any refusal is raised as
`ToolFailed` *inside* that block, so a write that fails after its insert — or
that is inserted but not verified — leaves **no memory row and no revision**.
Consequence: the "action ran" wording for an unverified write is conservative.
The row was rolled back, and the user is not told it was saved.

### Verified by

| File | What it proves |
|---|---|
| `test_brain_errors.py` | `ToolFailed` carries `TOOL_FAILED`; named failures have distinct codes |
| `test_tool_gateway.py`, `test_tool_wiring.py` | The Brain port raises `ToolFailed` with the safe message and the failing step; success unchanged |
| `test_brain_write_execution.py` | The write path through `handle()` and `stream()`: one execution, verification honoured, event order, error mapping, no leaked exception text, parity of events and payloads, no Brain confirmation round-trip |
| `test_intent_extraction.py` | `MEMORY_UPDATE` extraction in five languages (scripted), conversation stays conversation, title/summary/category validation, no invented titles, `ACTION`/`AUTOMATION` still excluded |
| `test_memory_write_contract.py` | Real extractor output consumed by the real orchestrator; the arguments pass `memory.save`'s schema |
| `test_memory_write_pipeline_db.py` | 8 PostgreSQL tests through `ConversationService._build_brain`: save via `handle()` and `stream()`, a full `stream_turn` storing the reply, permission denial (Brain and gateway), RLS isolation, rollback after a mid-write failure, rollback of an unverified write |

Only the model gateway is scripted. The real model's classification of explicit
memory requests has **not** been measured.

### The write is keyed to the turn (M8.1, ADR 0003 addendum)

`ExecutionContext.turn_id` — the persisted user turn, set by the conversation
service and never model-derived — keys the write: `memory.save` stores under
`uuid5(TURN_MEMORY_NAMESPACE, turn_id)`, and a supplied id is idempotent by
get-then-create (same content → the existing memory; different content → a
deterministic `TOOL_FAILED`). Running the same turn twice therefore saves once
and answers `Saved:` both times. The id is not an argument and not an entity:
the tool schema refuses undeclared arguments and the extractor's entity kinds
are fixed, so the model cannot choose or change it. Without a turn (the direct
tool route) the behaviour is unchanged.

### After the save: the loop closes (Closed Memory Loop, ADR 0004)

`_SessionScopedToolPort` runs an optional follow-up **after** its session has
closed — after the tool's transaction committed — and the conversation
service supplies one when an embedding gateway exists: for `memory.save` it
schedules `index_after_commit` as a tracked background task, so the reply above
is never delayed by a provider round trip. A later turn the extractor classifies
as `MEMORY_RETRIEVAL` routes to `memory.read`, passes the permission gate, and
`BrainMemoryPort` recalls the indexed memory through `MemoryRetrieval` under
the caller's own session; what comes back is fenced as untrusted `MEMORY`
content before it reaches the model. Since CML.2 (ADR 0004 D7) that recall
first indexes up to eight of the person's pending memories — only when the
gateway is usable and long-term memory is still enabled, in its own session,
with any failure swallowed — so a memory saved during a provider outage is
found the first time it is asked about. Recall is **not** performed on ordinary
conversation turns (ADR 0004, D1).

### Not done here

Retry idempotency (a retried request can save twice) · `ACTION`, `AUTOMATION` or
any other tool · a confirmation round-trip or UI · sensitive-content screening on
the explicit path · localisation of the `Saved:` prefix · implicit recall on
ordinary turns. (A LOW-confidence `MEMORY_UPDATE` is refused with
`INSUFFICIENT_CONFIDENCE` since M8.3; it was `INTERNAL_ERROR` before.)
`FEATURE_ACTIONS` does not gate this path.
