# Pulse Tool Gateway

TASK 18: registry, schema validation, permission gate, risk classification and
operation IDs. **The registry is empty** — TASK 19 registers the first tool
through this gate.

---

## 1. The acceptance criterion

> *Model output cannot directly execute an unregistered or unauthorized tool.*

Two mechanisms, both executed in test:

**Unregistered → nothing.** The registry is an allow-list. A name the model
invents resolves to `NOT_FOUND` before any schema, permission or executor is
touched. The error names no alternatives — telling a failed guess what *does*
exist turns it into a directory.

**Unauthorized → nothing.** Every capability a tool declares must be granted.
All of them, not any: partial authorization is not authorization.

---

## 2. Ordering is the security property

```
resolve → validate → permission → risk/confirmation → execute → verify
```

Each position is load-bearing:

- **Resolution first** — an unregistered name reaches nothing at all.
- **Validation before permission** — a malformed call must not probe which
  capabilities a user holds.
- **Permission before confirmation** — a denied capability must not surface a
  prompt implying the operation was otherwise available.
- **Execution last** — only after every gate has passed.

All three orderings are asserted directly, including that the permission center
records **zero checks** when validation fails.

---

## 3. Validation defaults to deny

Arguments come from a language model, so **unknown properties are rejected by
default**; `additionalProperties: true` must be asked for explicitly rather than
being the default nobody noticed. An unvalidated extra field is the most direct
route from generated text into an executor.

**Values are never coerced.** `"3"` does not become `3`: a tool must receive what
the model actually said, not a helpful reinterpretation. And because `bool`
subclasses `int` in Python, `true` is explicitly rejected for an integer field.

A small JSON-Schema subset is implemented rather than pulled in as a dependency —
the supported keywords are the ones tool definitions use, and a full validator
would add failure modes nobody here understands.

---

## 4. Risk and confirmation

Actions v0.1 §3: LOW no confirmation, MEDIUM by settings, **HIGH always**.

Plus a backstop: `DELETES` and `SENDS` require confirmation **regardless of
declared risk**. A tool author who marks a deletion LOW has made a mistake, and
this keeps that mistake from destroying something.

Confirmation is carried on the invocation by the caller that obtained it from
the user. The gateway cannot ask — and a gateway that assumed consent would
defeat the purpose of asking.

**From the Brain (M7.2).** The Brain adds no confirmation policy of its own; this
section is the only one. Brain-originated invocations never carry `confirmed`,
so a tool whose definition requires confirmation is refused at the
`confirmation` step, and the question reaches the user as `VALIDATION_ERROR`.
No such tool can yet complete through a conversation. `memory.save` requires
none, so an explicit request to remember something is executed (ADR 0003).

---

## 5. Failure is never success

Actions v0.1 §5. Every refusal returns a `ToolResult` naming the **failed step**
(`resolution`, `validation`, `permission`, `confirmation`, `execution`,
`verification`).

`ToolResult` has **no `success` field separate from `outcome`** — one field, so a
caller cannot read a failed operation as successful by checking the wrong one.
`succeeded` requires `SUCCESS` **and** verification: a result that ran but could
not be confirmed is an attempt, not an outcome. A verifier that itself raises
means *unverified*, because if the check is broken the honest answer is that
Pulse does not know.

**Into the Brain (M7.2).** `BrainToolPort.execute()` turns any refusal into
`app.brain.errors.ToolFailed`. That is a `BrainError` carrying `TOOL_FAILED`,
the result's user-safe `message`, and the `tool_id` and `failed_step`. The
orchestrator reports it as a `TOOL_FAILED` error event rather than a generic
`INTERNAL_ERROR`. The exception behind an execution failure stays in the
gateway's log.

---

## 6. Declarations

Blueprint §17: every tool declares **scope, permissions, risk and side effects**.
All four are required fields; a tool that cannot state what it touches is
refused at construction, because it cannot be confirmed meaningfully by a user.

Duplicate registration is refused rather than overwritten — silently replacing
would let a later import change what an existing tool id does.

---

## 7. Operation IDs

Generated server-side per invocation, never supplied by the caller. They
correlate validation, permission, execution and verification for one attempt and
survive into the result, so a failure traces to an attempt rather than to a tool.

**No durable audit log.** There is no `tool_operations` table, so operation IDs
are correlation identifiers within a request, not a persisted history. Recorded
as debt.

---

## 8. Tests

`test_tool_gateway.py` — 37 tests / 38 assertions executed: the acceptance
criterion both ways, validation defaults, coercion refusal, risk and
irreversibility, all three gate orderings, failure-never-success, operation IDs,
declaration requirements, and the Brain port raising rather than returning a
refusal.


---

## 9. The first safe tool (TASK 19)

`memory.save` — from Blueprint §17.1's MVP list. Chosen because it exercises
every gate the gateway provides while touching only tables Pulse already owns:
no new migration, no external provider, no operating-system access.

| Declaration | |
|---|---|
| Risk | **MEDIUM** — storing something about a person changes what Pulse believes about them. Recoverable, since memories are editable and deletable, but LOW is for operations that leave no trace. |
| Side effect | `CREATES` |
| Permission | `LONG_TERM_MEMORY` |
| Scope | "save a new memory to your long-term memory" |
| Confirmation | Not required — a save the user asked for is not a moment to interrupt them |

### Verification is a real read-back

Actions v0.1 §4 asks for a verification step; **one that always succeeds is
decoration**, and would let a silently failed write be reported as done. So
`verify()` re-reads the memory through the same RLS-scoped session and compares
the title — a row that exists with the wrong title is not the memory the user
asked for. Deleting the memory before verification runs makes it return `False`,
which the gateway turns into `VERIFICATION_FAILED`.

### It cannot bypass the gateway

The tool never touches the database directly; it goes through `MemoryService`,
so TASK 12's own permission check, validation, source labelling and revision
history still apply. **The gateway's gate and the service's check are
independent, and both must pass.**

Ownership comes from the session, never from the invocation. `run()` explicitly
discards `context` when choosing an owner — taking the user id from the payload
would make ownership a function of what the caller passed in.

### Registry is per-request

An executor holds the caller's RLS-scoped session, so the registry is built per
request. A process-wide registry would need either a privileged connection — a
security hole — or a session handed in at call time, which puts a database
handle in every executor signature.

### Reached from conversation (M7.2)

A turn reaches `memory.save` through `_SessionScopedToolPort`
(`app/conversation/service.py`). Each call opens one `authenticated_session` for
the turn's user and builds the registry, the `PermissionCenter` and the gateway
inside it. A refusal is raised inside that transaction, which therefore rolls
back: a save that fails after its insert, or that is inserted but fails
verification, leaves no memory and no revision. The database-backed tests in
`test_memory_write_pipeline_db.py` prove both. The full path is in
`docs/brain.md` §11.

### Routes

| Method | Path |
|---|---|
| `GET` | `/v1/tools` |
| `POST` | `/v1/tools/{tool_id}` |

Both go through the gateway. `operation_id` appears only in the response and the
`X-Operation-Id` header — never as an input, so two distinct attempts cannot be
made to look like one in the logs.
