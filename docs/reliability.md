# Pulse Failure & Fallback

TASK 25: provider timeout handling, retry policy, circuit breaker and safe
fallback.

Acceptance: **Pulse never claims success after a failed operation.**

---

## 1. What was missing

Five subsystems already classified every failure as retryable or not — and
**nothing acted on it.** A transient blip and a permanent misconfiguration
failed identically, and the user waited the same amount of time to reach the
same dead end.

| | before | after |
|---|---|---|
| Model | breaker, timeout | **+ retry** |
| Embedding | breaker, timeout | unchanged |
| Knowledge | timeout only | **+ breaker, + retry** |

---

## 2. A retry must never turn one failure into two side effects

The rule that shapes the module. Retrying a read is free; retrying a send is how
a user gets two emails.

`idempotent` is an **explicit parameter**, not an assumption. A caller wrapping
a side-effecting operation has to say so, and saying so disables retrying
entirely — attempted exactly once, reported as `NOT_IDEMPOTENT`. A silent
default would eventually send something twice.

**Streaming is deliberately not retried.** Partial output has already reached
the user; restarting would replay it.

### Three guards

**Only retryable failures are retried.** Retrying a missing credential wastes
the user's time to reach the same answer and delays the error that would let
someone fix it.

**A deadline caps the whole attempt.** A user waiting forty seconds through
three backoffs is worse served than one told quickly. When the next backoff
would exceed the budget, it fails *now* rather than sleeping first — the extra
wait buys nothing.

**Backoff is jittered.** Without jitter every client that failed during an
outage retries in lockstep the moment it ends, and the recovering provider is
knocked over by its own users. Jitter is **symmetric** around the nominal delay,
so the average backoff is what the configuration says rather than quietly 15%
longer.

The original exception is re-raised on giving up, so retrying is invisible to
the caller's error handling — except in the `RetryReport`, which names *why* it
stopped so a failure is diagnosable rather than merely failed.

---

## 3. Circuit breaking

`CLOSED → OPEN → HALF_OPEN`, evaluated lazily so the breaker needs no background
task and behaves identically whether or not anything is calling it.

Traffic returns only after the configured number of probes succeed, so a
provider still broken re-opens rather than taking the full load again.

Knowledge gains one here: it refuses fast rather than timing out per request,
because a user told immediately is better served than one who waits out a
timeout to learn the same thing.

**The Model and Embedding gateways keep their own breakers.** They work and are
tested, and rewriting them would put churn in this task that TASK 25 does not
need. The shared implementation exists and migrating them is now justified —
recorded rather than done.

---

## 4. Success is never the default

The acceptance criterion, enforced by type shape rather than discipline:

- `ToolResult` has **no `success` field** separate from `outcome` — one field, so
  a caller cannot read failure as success by checking the wrong one.
- `ToolResult.verified` defaults to **`False`**, and `succeeded` requires both
  `SUCCESS` **and** verification. A result that ran but could not be confirmed
  is an attempt, not an outcome.
- `ModelResponse` has no error variant: holding one means the call succeeded.

---

## 5. Tests

`tests/test_reliability.py` — 20 tests, **22 assertions executed** against the
real module: transient retried and permanent not, bounded attempts, original
error preserved, non-idempotent attempted exactly once, exponential capped
jittered backoff with a measured symmetric average, deadline short-circuiting,
the full breaker lifecycle with an injected clock, and the acceptance checks on
result shape.
