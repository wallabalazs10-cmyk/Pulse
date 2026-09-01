# Cross-Cutting Tests

Tests spanning client and service. Unit tests live beside their own project
(`services/pulse_api/tests`, `apps/pulse_client/test`).

| Directory | Contents | Introduced |
| --- | --- | --- |
| `integration/` | Cross-module flows: auth → permission → Brain → model → memory/context/knowledge → response | TASK 27 |
| `e2e/` | Full user journeys across client and backend | TASK 27 |
| `security/` | RLS isolation, permission bypass attempts, prompt-injection suite, rate limiting, cross-user memory leakage | TASK 24 (started in TASK 03/05) |

Empty at TASK 01.
