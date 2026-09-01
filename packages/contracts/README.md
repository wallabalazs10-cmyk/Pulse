# Contracts

Shared API and event contracts consumed by **both** the Flutter client and the
FastAPI service. A contract lives here exactly once; neither side redefines it.

Empty at TASK 01. Populated by:

- **TASK 08-A** — the normalized streaming event contract:
  `response_started`, `text_delta`, `audio_started`, `audio_chunk`,
  `tool_status`, `response_completed`, `error`.
  One contract, two encoders: SSE for text streaming, WebSocket for voice. The
  client keeps a single state machine regardless of transport.
- **TASK 08+** — request/response envelope and the versioned REST surface
  (`/v1/auth/session`, `/v1/conversations`, `/v1/memories`, `/v1/permissions`,
  `/v1/voice/session`, `/v1/knowledge/query`, `/v1/profile`).
- **Error model** — machine-readable codes per MVP Technical Master
  Specification §20.
