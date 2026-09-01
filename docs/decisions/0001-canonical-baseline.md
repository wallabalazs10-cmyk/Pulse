# ADR 0001 — Canonical Pulse Baseline

- **Status:** Accepted
- **Date:** 2026-08-17
- **Applies from:** TASK 01

## Context

The Pulse documentation package is historical and **additive**: version numbers
do not mean later documents replace earlier ones. `Product_Specification_v1.0`
contains only Module 9; Modules 1–8 exist only in v0.1–v0.9. The Brain spec is
sections 1–57 spread across v0.1–v0.6. Reading "the latest version" of any
document loses most of its requirements.

Several conflicts across the package were resolved by explicit canonical
decision. This ADR records the outcome so no later task has to re-derive it.

## Documentation hierarchy

1. Canonical product requirements — Constitution, Product Specifications (all versions), Vision documentation
2. Canonical technical architecture — Technical Architecture, MVP Technical Master Specification, Repository & Implementation Blueprint
3. Module specifications (additive unless overridden above) — Brain, Smart Memory, Context, Voice, Vision, Actions, Knowledge, Multilingual, Permission Center
4. UX / Design — UX Bible, Design System
5. Engineering / Operations — Security, Privacy, API Contracts, QA, Reliability, Business
6. Implementation — Implementation Task Specification

Conflict rules: higher level wins; at the same level the newest explicit
decision wins; if neither resolves it, **stop and report** rather than inventing
a resolution.

There is no Master PRD file. Do not pretend one exists. The authoritative
baseline is Product Specifications + Constitution + MVP Technical Master
Specification + Repository & Implementation Blueprint.

The historical Development Roadmap has **no scope authority** and is superseded
by the canonical task list.

## Decisions

### Stack

| Layer | Decision |
| --- | --- |
| Client | Flutter — Android **primary**, Windows **secondary**. iOS/macOS/wearables deferred |
| Backend | Python + FastAPI, modular monolith |
| Hosting | Railway — development / staging / production |
| Database | Supabase PostgreSQL |
| Vector | pgvector, HNSW, cosine distance, `vector(1536)` |
| Auth | Supabase Auth; JWT verified server-side via JWKS |
| LLM | `ModelAdapter` → Claude |
| Embeddings | `EmbeddingAdapter` → OpenAI `text-embedding-3-small`, 1536 dims |
| STT | `STTProvider` → ElevenLabs Scribe v2 Realtime |
| TTS | `TTSProvider` → ElevenLabs `eleven_flash_v2_5` |
| General web knowledge | `KnowledgeSource` → Tavily (`GENERAL_WEB` category only) |
| Text streaming | SSE |
| Voice transport | WebSocket. WebRTC deferred |
| Telemetry | OpenTelemetry + structured logs |

`eleven_flash_v2_5` rather than Eleven Multilingual v2: Multilingual v2 covers 29
languages and **does not include Hungarian**, which is a canonical MVP language.
Flash v2.5 covers all 15 canonical languages and is the low-latency model, which
suits real-time conversation.

### MVP languages

English, Hungarian, German, French, Spanish, Italian, Portuguese, Dutch, Polish,
Czech, Slovak, Romanian, Ukrainian, Turkish, Russian.

Represented in a capability-aware `languages` registry (TASK 03) so adding a
language is a data change, not a code change. STT coverage is broader than TTS
coverage, so each language carries `stt_supported` / `tts_supported` /
`tts_model`. **Never attempt TTS where `tts_supported = false`.**

### Architectural invariants

1. Four provider gateways stay abstract even with one provider each: Model, Embedding, Voice, Knowledge.
2. Permission checks are server-enforced. An OS grant is never a Pulse grant.
3. Memory is user-controlled, inspectable, revisioned, deletable.
4. The Brain is the sole orchestration boundary.
5. Tool execution is separated from model generation; model output never directly triggers a side effect.
6. Modular monolith until scaling evidence forces a split.
7. Provider protocols — including reconnect and segmentation behaviour — terminate server-side and never become client architecture.
8. The normal user-data path runs under RLS with a user-scoped identity; service-role access is restricted to explicitly privileged operations.
9. No module references a vendor SDK type outside its own adapter.

### MVP scope

**In:** Authentication · Permission Center · Brain · Model Gateway · Embedding
Gateway · Conversation (SSE) · Voice (WebSocket, barge-in) · Smart Memory
(pgvector) · Automatic candidate detection (flag-off) · Context Engine ·
Knowledge with domain routing · Multilingual foundation · Tool Gateway · First
Safe Tool · Orb + Memory Center + Permission Center UI · Synchronization ·
Observability · Security hardening · Failure & fallback.

**Out:** Wearables · unrestricted OS control · autonomous purchasing ·
continuous camera monitoring · agent swarms · advanced Memory Graph UI ·
integration marketplace · complex automation · **Vision** (Camera and Screen
Vision remain inert permission definitions with no activation path) · Memory
Graph storage and `memory_links` · floating OS-overlay Orb · Whisper/Headphone/
Silent/Driving modes · wake word · user automations · WebRTC · secondary model
provider · reminder/calendar tooling · iOS · macOS.

## Consequences

- Changing embedding provider or model later requires re-embedding affected rows
  and rebuilding the vector index. Accepted explicitly.
- The Permission Center will show Camera and Screen Vision as unavailable. They
  must have no code path that can activate them.
- Each task implements only its own scope and stops. No silent scope expansion,
  no architecture replacement.
