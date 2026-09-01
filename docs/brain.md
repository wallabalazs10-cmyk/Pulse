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
  → [EXECUTION]            tools (TASK 18)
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
| `ToolPort` | TASK 18 |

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

`ACTION_CONFIRMATION` currently terminates in `CLARIFICATION`: the confirmation
UI and the tool gateway do not exist, so a write stops and asks rather than
pretending to act.

---

## 10. Tests

| File | Covers |
|---|---|
| `test_brain_states.py` | 14 tests: exhaustive transition pairs, the permission-gate walk, `COMPLETE` predecessors, terminal behaviour, the documented loop |
| `test_brain_intent.py` | 20 tests: schema versioning, server authority in both directions, routing per request type, read vs write |
| `test_brain_orchestrator.py` | 20 tests: the loop end to end, permission enforcement, unavailable capabilities, confidence, failure handling, parallel reads, trace privacy |
| `test_brain_events.py` | 7 tests: the exact event and error-code sets, trace correlation, immutability |

None need a database or a model.
