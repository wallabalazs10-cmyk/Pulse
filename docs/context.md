# Pulse Context Engine

Context Specification v0.1 §3: search the active conversation, then short-term
context, then long-term memory, then approved external sources — and **if no
reliable context exists, ask for clarification instead of guessing.**

---

## 1. Conversation is authoritative. Memory is not.

The distinction the type system enforces, and the reason `ContextItem` exists
rather than a list of strings.

What the user said in this conversation is a **fact**. What Pulse recalled from
six weeks ago is a **retrieval result** — ranked, approximate, possibly about
something else. Collapsing the two into one blob of "context" is how an
assistant states a half-remembered thing with the same confidence as the
sentence before it.

`ContextItem.authority` is **derived from the layer, never assigned**. If it
were a constructor argument some future caller would set it, and a retrieval
would eventually be presented as fact. A memory with relevance 0.99 is still
`RECALLED`.

| Layer | Authority | Permission |
|---|---|---|
| `ACTIVE_CONVERSATION` | AUTHORITATIVE | — |
| `RECENT_HISTORY` | AUTHORITATIVE | — |
| `LONG_TERM_MEMORY` | **RECALLED** | `LONG_TERM_MEMORY` |
| `EXTERNAL` | RECALLED | Not implemented |

`has_reliable_context` counts only authoritative items. **Recalled memory alone
does not clear the bar** — answering a follow-up purely from an old memory is
exactly the guess v0.1 §3 warns against.

---

## 2. Memory is queried only when required

v0.2 §10: query long-term memory *only when long-term information is needed*,
and avoid retrieving unrelated memories.

That decision belongs to the Brain, which knows the request type. The engine
takes `needs_long_term_memory` from the caller rather than guessing — guessing
would put an embedding call and a vector scan on every turn, including "hello".

When skipped, the layer reports `NOT_REQUESTED`. Not silence.

---

## 3. Degradation is visible

**"You have no memories about that" and "memory was unreachable" produce the
same empty list**, and a response built on the first when the second is true
misleads the user about their own data.

So every layer reports why it contributed nothing:

| Reason | Meaning |
|---|---|
| `PERMISSION_DENIED` | The capability is denied or paused |
| `RETRIEVAL_UNAVAILABLE` | Provider or database unreachable |
| `NOT_REQUESTED` | The resolver decided it was not needed |
| `NOT_IMPLEMENTED` | No source exists yet |
| `BUDGET_EXHAUSTED` | Dropped to fit the window |

`degraded` is set only for the first two — the ones where something *should*
have contributed. And degradation is stated in the **rendered prompt text**, not
just in telemetry, so a model that knows part of its context is missing can
hedge instead of asserting.

An unavailable layer never fails the request. Context from the conversation
alone usually beats no answer, provided the caller can tell that is what
happened.

---

## 4. Budgeting

Token counting is a **character heuristic**, not a tokenizer — a
provider-specific tokenizer in a provider-agnostic layer is the coupling the
Model Gateway exists to prevent. `CHARS_PER_TOKEN = 3.2` is deliberately low so
the estimate errs high: over-estimating wastes a little window, under-estimating
overflows it and the provider rejects the request. Hungarian, Czech and Turkish
tokenize worse than English, and Pulse ships all three, so an English-tuned
estimate would under-count exactly the languages most at risk.

**Truncation order is the design.** Memory is dropped before history, history
before the active conversation. Measured:

| Budget | Active | History | Memory |
|---|---|---|---|
| 2000 | 1 | 5 | 5 |
| 600 | 1 | 5 | 3 |
| 300 | 1 | 2 | 1 |
| 130 | 1 | 1 | 0 |

**The active conversation is never truncated.** Dropping what the user just said
to make room for something recalled from six weeks ago is backwards. Verified
down to a one-token budget:

| Budget | Kept |
|---|---|
| 5000 | current turn + 10 history + 10 memories |
| 500 | current turn + 3 history |
| 100 | current turn only |
| 10 | current turn only |
| 1 | current turn only |

The current message is supplied by the caller rather than read from the
database, because the current turn may not be persisted yet — and because an
item that does not exist cannot be protected from truncation.

Within a layer, order is preserved — re-sorting would silently override TASK
13's relevance ranking with a rule that knows nothing about relevance.

---

## 5. Consuming TASK 13 and TASK 14 without changing them

The engine calls `MemoryRetrieval.search()` and uses its ranking as given. It
does not re-rank, re-filter or reinterpret scores. TASK 13 owns retrieval
semantics; TASK 15 decides *whether* to ask and *how much* fits.

**Reading context never writes a memory.** Master §12: temporary context must
not silently become long-term knowledge. Verified structurally — no insert, no
update, no create anywhere in `app/context`.

---

## 6. The Brain adapter

TASK 06 defined `ContextResolver` returning `str | None`. `BrainContextResolver`
implements it unchanged, so the Brain still learns nothing about memory,
retrieval or embeddings.

Flattening loses provenance, so `last_bundle` keeps it for the trace rather than
widening the port. What survives flattening is the distinction that matters:
recalled material is **labelled** in the rendered text.

`render()` returns `None` for an empty bundle rather than `""`, so the Brain can
tell "no context" from "context that happened to be blank".

---

## 7. The twelve verification requirements

Each is covered by a named test rather than inferred from adjacent behaviour.

| # | Requirement | Test |
|---|---|---|
| 1 | Cross-user memory isolation | `another_users_memory_never_enters_context` |
| 2 | Cross-user conversation isolation | `another_users_conversation_yields_no_history` |
| 3 | Denial prevents retrieval | `denied_permission_degrades_visibly` |
| 4 | Denial prevents **injection** | `req04_denied_permission_injects_no_memory_item` |
| 5 | Unavailable retrieval degrades gracefully | `an_unavailable_provider_degrades_visibly`, `degradation_does_not_lose_the_conversation` |
| 6 | History distinguishable from memory | `conversation_history_is_authoritative`, `rendered_context_labels_recalled_material` |
| 7 | Every item retains provenance | `every_item_carries_its_source` |
| 8 | Retrieval never gains conversation authority | `req08_retrieval_never_gains_conversation_authority` |
| 9 | Budget overflow is deterministic | `req09_budget_overflow_is_deterministic` |
| 10 | Truncation keeps the current turn | `req10_truncation_never_removes_the_current_turn` |
| 11 | Failed retrieval ≠ "no memories" | `req11_a_failed_retrieval_is_distinguishable_from_having_no_memories` |
| 12 | No service-role shortcut | `req12_context_uses_no_service_role_shortcut` |

**Requirement 4 is stronger than requirement 3.** Three checks that the layer
*reports* denial; four checks that no memory item reaches `bundle.items` or the
rendered prompt at all — which is what would actually be sent to a model.

**Requirement 11 is tested as a contrast**, because that is where the risk
lives. A broken provider and a user with no memories both produce zero items;
only the reason separates them, and answering as though the second were true
when the first is would misinform someone about their own data.

---

## 8. Tests

| File | Needs a database | Covers |
|---|---|---|
| `test_context_budget.py` | No | 18 tests (21 assertions executed): priority, derived authority, estimation, truncation order, protection, determinism |
| `test_context_engine_db.py` | Yes | 21 tests: cross-user isolation, layer separation, skip-when-not-required, both degradation paths, explainability, rendering, budget, write-freedom |
