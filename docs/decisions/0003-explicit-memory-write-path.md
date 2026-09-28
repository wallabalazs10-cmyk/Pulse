# ADR 0003 — Explicit Memory Write Path

- **Status:** Accepted (decisions A–E). One interpretation is open for sign-off — see *Relationship to ADR 0001*.
- **Date:** 2026-09-26
- **Applies from:** M7.2. M7.2 is a **development milestone**, not a product or application version.

## Context

Before M7.2 the Tool Gateway and `memory.save` existed (TASK 18/19) and M7.1
wired a session-scoped `ToolPort` into every conversation turn, but nothing
reached it: the extractor never produced a write intent, and the orchestrator
ended every write in `CLARIFICATION`. A person saying *"Jegyezd meg, hogy
szeretem a teát."* got a refusal.

M7.2 connects the two halves for one case only: an **explicit** request to
remember something. It adds no new tool, table, migration or client behaviour.
The full path and its guarantees are described in `docs/brain.md` §11.

## Decisions

### A. An explicit memory request is the confirmation

When the person explicitly asks Pulse to remember something and the request is
classified `MEMORY_UPDATE`, **that request is treated as the confirmation** to
save it. The Brain adds no confirmation round-trip of its own.

The tool definition stays authoritative. The orchestrator never decides
confirmation itself: the Tool Gateway applies the definition's existing
`requires_confirmation` policy (`docs/tools.md` §4 — `HIGH` risk, `DELETES` and
`SENDS` always require it). `memory.save` is `MEDIUM` / `CREATES`, so its
definition does not require confirmation and the save proceeds.

This is **not** a statement that write tools are confirmation-free. A tool whose
definition requires confirmation is refused at the gateway's `confirmation` step
and the question reaches the user as `VALIDATION_ERROR`. Because the Brain has no
channel for carrying a user's answer back (`confirmed` is never set on a
Brain-originated invocation), such a tool **cannot currently complete through a
conversation at all** — it stops and asks.

### B. Arguments come from structured extraction, bridged through `Intent.entities`

The extractor's structured output gains one optional `memory` object
(`title`, `summary`, `category`). It is validated in `app/conversation/extraction.py`
and converted into ordinary `Entity` values:

| Entity kind | `memory.save` argument |
|---|---|
| `memory.title` | `title` |
| `memory.summary` | `summary` |
| `memory.category` | `category` |

Raw model JSON never reaches a tool. The extractor keeps only a title that is a
non-empty string of at most 200 characters (an over-long title is **refused, not
truncated**), a summary of at most 4000, and a category from the existing
`MemoryCategory` vocabulary; anything else is dropped. A `MEMORY_UPDATE` without
a usable title is removed from the intent rather than given an invented title.
The orchestrator maps `memory.*` entities onto arguments, and the Tool Gateway
validates them against `memory.save`'s schema (`additionalProperties: false`)
before anything runs. The permission, capability and risk still come only from
the routing table.

### C. Explicit memory only

M7.2 handles memory writes the person asked for in so many words. Automatic
candidate detection (`docs/memory.md` §8) is **not** part of this milestone and
remains unreachable (`FEATURE_AUTO_MEMORY=false`). Ordinary statements
(*"Szeretem a teát."*) are conversation, not memory writes.

### D. No retry idempotency — a known gap

*Superseded on the server by the M8.1 addendum below; the client half remains
open (M8.2).*

M7.2 does **not** make `memory.save` idempotent under retry. There is no
`turn_id`-derived memory id and no `tool_operations` table. `turn_id` protects
the conversation turn only (`docs/conversation.md` §3), and the current client
does not send one. A request retried after a successful save — for example after
a dropped connection — **can create a second, identical memory.** This is a known
future gap, recorded here so it is never mistaken for intended behaviour.

### E. Low confidence surfaces the generic error code

*Closed by M8.3: the refusal is raised as `InsufficientConfidence` and carries
`INSUFFICIENT_CONFIDENCE`; message, trace event and terminal state unchanged.*

A LOW-confidence intent with MEDIUM risk — which includes a LOW-confidence
`MEMORY_UPDATE` — is refused before anything executes, with the message *"I'm
not sure enough about that to go ahead."* The refusal is raised as a bare
`BrainError`, so it carries `INTERNAL_ERROR` rather than
`INSUFFICIENT_CONFIDENCE` (the `InsufficientConfidence` class exists and is
unused). Nothing is saved; only the error code is wrong. Deliberately left for a
separate change. The behaviour follows from the code; it is not covered by a
`MEMORY_UPDATE`-specific test.

## Relationship to ADR 0001

Invariant 5 reads: *"Tool execution is separated from model generation; model
output never directly triggers a side effect."* M7.2 lets a model classification
lead to a write, so the interpretation it relies on is stated here rather than
assumed:

- The side effect is taken by the **Brain**, not by model output: the request
  type is re-routed by server authority, the `LONG_TERM_MEMORY` permission the
  person granted is checked by the Brain, by the gateway and by `MemoryService`,
  the arguments are schema-validated, low confidence blocks it, the result is
  verified by read-back, and the tool's own confirmation policy applies.
- The model's contribution is the classification and the title, both constrained
  as in decision B. No model output names a tool, a permission or a risk level.
- **Residual risk:** a misclassification can save a memory the person did not
  ask for. It is bounded — the write is reversible, labelled `EXPLICIT`, visible
  and deletable in the Memory Center, and announced in the reply
  (`Saved: <title>`) — but it is not zero.

Per `docs/README.md`, a tension with ADR 0001 is reported rather than resolved
silently. **This interpretation needs explicit product-owner sign-off.**

Actions v0.1 §3 also says MEDIUM-risk confirmation depends on user settings. No
per-user confirmation setting exists (`docs/verification-debt.md`, TASK 18), so
MEDIUM currently never forces confirmation. Decision A matches that behaviour; it
does not add the missing setting.

## Consequences

- `PERMITTED_REQUEST_TYPES` includes `MEMORY_UPDATE`. `ACTION`, `AUTOMATION`,
  `VISION_ANALYSIS` and `MIXED` stay excluded; a write with no tool behind it
  still ends in `CLARIFICATION`.
- **`FEATURE_ACTIONS` does not gate this path.** The flag is read by nothing; the
  memory write is live wherever the extractor classifies `MEMORY_UPDATE` and the
  person holds `LONG_TERM_MEMORY`.
- The reply to a verified save is deterministic, `Saved: <title>`, with no second
  model call. The `Saved:` prefix is English whatever the person's language; the
  title stays in their words. Localising the prefix is not part of M7.2.
- The client receives `tool_status` events it does not render yet; it ignores
  unknown event names, so this is harmless.
- Explicit saves are not screened for sensitive content. Screening
  (`screen_sensitive`) belongs to candidate detection; a person who explicitly
  asks Pulse to remember something — including under the existing `HEALTH`
  category — has it saved.
- No duplicate-title suppression on this path.

## Not implemented by M7.2

Retry idempotency (server half closed by M8.1) · automatic memory · `ACTION` / `AUTOMATION` or any other tool ·
a confirmation UI or confirmation round-trip · sensitive-content screening on the
explicit path · semantic retrieval changes · localisation of the save reply ·
a dedicated low-confidence error code (closed by M8.3).

## Verification

Recorded in `docs/verification-debt.md` (M7.2). In short: unit and contract tests
cover extraction, the orchestrator write path and error mapping. Eight
database-backed tests run the real extractor, Brain, session-scoped tool port,
gateway, `PermissionCenter` and `memory.save` against a disposable local
PostgreSQL, with only the model gateway scripted. The real model's
classification of the multilingual examples has **not** been verified.

## Addendum M8.1 — Turn-scoped idempotent memory writes (server side)

- **Status:** Accepted
- **Date:** 2026-09-27
- **Applies from:** M8.1 (a development milestone, not a product version)

Decision D recorded that a retried request could save the same memory twice.
At `97a8173` the same *turn* could not run twice — a replayed `turn_id` was
refused before the Brain ran — so the duplicate always came from a *new* turn:
the client sends no `turn_id`, and after "My answer was cut short. Try again?"
the person re-sends. Closing that needs three things; this addendum delivers
the server's share, so that a client which sends and reuses a `turn_id` gets a
real end-to-end guarantee.

### F. The memory a turn saves is keyed to the turn

`ExecutionContext` carries the persisted user turn's id (`turn_id`, set by the
conversation service after the turn commits, `None` for the direct tool route).
`memory.save` derives its memory id as
`uuid5(TURN_MEMORY_NAMESPACE, str(turn_id))` with a fixed, documented namespace
(`app/tools/builtin/memory_save.py`). The id is never an argument: the tool
schema declares none and refuses undeclared ones, the extractor's entity kinds
are fixed in code, and the context is server-owned — the model has no path to
it. Without a turn nothing changes.

### G. A supplied memory id is idempotent by get-then-create

`MemoryService.save` with a `memory_id` first reads the row under row level
security. Same title, summary and category → the existing memory is returned,
no revision written. Anything else, or a deleted tombstone → `MemoryConflictError`,
which `memory.save` turns into a deterministic tool failure ("this turn already
saved a different memory"); nothing is overwritten. The repository stays a plain
insert. Two identical saves racing for one id leave exactly one memory; the loser
meets the primary key. Another user's row under the same id is invisible, so the
insert meets the primary key too — the id is not a way to touch anyone else's
memory.

### H. The assistant turn id is anchored to the user turn

`uuid5(ASSISTANT_TURN_NAMESPACE, str(user_turn_id))` instead of the per-request
id: a retry is a new HTTP request but the same turn, and its reply must be found
under the same id. This is what lets a replay find the stored reply without a
parent column or a migration.

### I. A replayed `turn_id` completes the turn instead of refusing it

- **D1** — the reply is stored: it is streamed back verbatim; no model call,
  nothing written. `response_started` carries `replayed: true`.
- **D2′** — no reply, but the turn's memory exists under its turn-keyed id: the
  deterministic `Saved: <title>` is reconstructed from it, persisted as the
  reply, and streamed; no model call.
- **Fallback** — neither exists (the first run got nowhere), or long-term memory
  has since been switched off: the Brain runs again for the *same* turn (a second
  model call, accepted — the first produced no answer). Its write is keyed to the
  turn, so it saves what the first run would have saved, never a second memory.
- A `turn_id` naming a reply, or a turn of another conversation, is still refused
  as already sent.

### Not done here (M8.2)

The client still sends no `turn_id`. Until it generates one per message and
reuses it on "Try again", none of the above is reachable from the app; it is
reachable by any API caller today. Duplicate-title suppression, a
`tool_operations` table and confirmation UI remain out of scope.
