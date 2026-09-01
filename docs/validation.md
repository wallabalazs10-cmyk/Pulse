# Pulse MVP Validation (TASK 30)

Acceptance: **product decisions are based on measured user behaviour before
advanced scope is added.**

That has two halves. The dimensions must be measurable, and measuring them must
not require reading what users said.

---

## 1. Behaviour, not opinion

Every signal is a count or a bounded category. None carries text, and none
identifies content.

| Dimension | Signal | Why this one |
|---|---|---|
| Repeated daily usefulness | `validation_turns_completed` | Active days per user; the ratio, not the raw count |
| Memory usefulness | `validation_memory_stored` vs `validation_memory_recalled` | Stored-and-never-recalled is cost without value |
| Trust | `validation_trust_signal` | Measured by **withdrawal** |
| Voice reliability | `validation_voice_session` | Clean versus not |
| Retention | `validation_turns_completed` | Aggregated per cohort by the backend |

**Trust is measured by what people take back**, not by what they say. A user who
grants a permission and revokes it a day later is telling you something a
satisfaction score will not: `PERMISSION_REVOKED`, `ALL_PAUSED`,
`MEMORY_DELETED`, `ALL_MEMORIES_DELETED`, `CANDIDATE_REJECTED`.

**Interruption is not a voice failure.** Interrupting Pulse is a feature; its
rate is a usefulness signal, and counting it as unreliability would push the
product in exactly the wrong direction.

---

## 2. Recorded after the fact, never before

Signals fire only once the operation has succeeded. An operation that failed is
not an operation that happened, and a validation dataset that counts attempts as
outcomes will overstate every dimension it measures. `ALL_PAUSED` is likewise
recorded only when something was actually paused.

---

## 3. What gates advanced scope

The frozen-out scope in `docs/release.md` — vision, more tools, automatic
memory saving, cross-device sync — stays frozen until the beta produces data
answering:

1. Do people return? (turns per active day, week over week)
2. Does memory earn its place? (recalled ÷ stored)
3. Is Pulse trusted? (withdrawal rate, and whether it falls over time)
4. Is voice reliable enough to prefer over typing? (failure rate; interruptions
   excluded)

**No thresholds are proposed here.** Inventing a bar before seeing a single real
number would be the opposite of what this task asks for — the numbers set the
bar, not the other way round.

---

## 4. What this cannot answer

Cohort retention curves and per-user aggregation belong to the analytics
backend, which does not exist yet (`OTEL_ENDPOINT` is registered and unused).
What is guaranteed here is that the events reaching that backend are
privacy-safe **at the point of emission**, which is the only place the guarantee
can be enforced.

**No real-user evaluation has been run.** There are no users, no deployment and
no data. This task delivers the instrumentation and the decision framework; the
evaluation itself is the beta.
