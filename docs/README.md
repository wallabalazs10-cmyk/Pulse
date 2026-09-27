# Pulse Documentation

| Path | Contents |
| --- | --- |
| `decisions/` | Architecture Decision Records. `0001` is the canonical baseline every task must respect. `0003` records the explicit memory write path (M7.2); `0004` the Closed Memory Loop (post-commit indexing, recall scope, 429 mapping). |
| `environments.md` | Environment and configuration reference: variables, scopes, local/staging/production setup. |
| `authentication.md` | Token verification, JWKS caching, device registration and revocation, the identity chain. |
| `brain.md` | Orchestration boundary: intent schema, state machine, routing, ports, event contract, decision trace. |
| `voice.md` | Speech recognition, session lifecycle, interruption, languages, audio privacy. |
| `conversation.md` | Turn pipeline, persistence ordering, streaming, cancellation, idempotency. |
| `context.md` | Context layers, authority, budgeting and degradation. |
| `validation.md` | MVP validation signals, what gates advanced scope. |
| `release.md` | Scope freeze, migration checklist, rollback, privacy review, beta telemetry. |
| `performance.md` | Measured CPU cost, latency budgets, performance defects. |
| `integration.md` | Integration verification, contract reconciliation, tooling limits. |
| `reliability.md` | Retry policy, circuit breaking, safe fallback. |
| `security.md` | Prompt-injection defence, rate limiting, security regression coverage. |
| `observability.md` | Structured logging, redaction, correlation, metrics. |
| `client-ui.md` | Orb states, conversation screen, accessibility foundation. |
| `tools.md` | Tool registry, validation, permission gate, risk and operation IDs. |
| `language.md` | Text detection, language preference, cross-language routing. |
| `knowledge.md` | Live information, freshness enforcement, source provenance. |
| `memory.md` | Embedding Gateway, memory schema, pgvector, deletion and revisions. |
| `model-gateway.md` | Provider-agnostic model access, the unavailability rule, circuit breaker, adapter isolation. |
| `permissions.md` | Capabilities, the fail-closed decision rule, the route guard, emergency controls. |
| `database.md` | Schema, ownership model, ON DELETE rationale, row level security, session safety, database testing. |

The full product and specification corpus (Constitution, Product Specifications,
MVP Technical Master Specification, Repository & Implementation Blueprint, module
specifications, UX Bible, Implementation Task Specification) is maintained
outside this repository. ADR 0001 summarises the decisions binding on
implementation so a task can be executed without re-reading the whole corpus —
but when a task's specification and ADR 0001 disagree, **stop and report** rather
than choosing silently.
