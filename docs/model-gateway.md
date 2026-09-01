# Pulse Model Gateway

Provider-agnostic model access. The Brain depends on the contracts here and
never on a provider, so a provider switch is a change of adapter rather than a
change of domain model (Brain v0.4 §37).

---

## 1. The unavailability rule

The rule that shapes every type in this module:

> **An unreachable provider must never be representable as a successful, empty
> response.**

That mistake is subtle and expensive. An empty string reads as *"the model had
nothing to say"* rather than *"the model was never reached"*, and every layer
above then treats an outage as an answer — the Brain assembles a reply, the
user gets silence, and nothing anywhere records a failure.

So the types are built to make it impossible:

- **`ModelResponse` has no failure variant.** If you hold one, the call
  succeeded. `is_empty` is a real answer that happened to be empty. A test
  asserts the dataclass has no `error` / `failed` / `ok` field.
- **Failures raise `ModelUnavailableError`**, carrying a structured
  `Unavailability` that always names a reason and states whether retrying could
  help.
- **`GatewayStatus` reports readiness** without pretending to be a result.
- **`NullModelAdapter` raises on every method.** It never returns an empty
  response — that is the whole point of it existing.

### Reasons, and why they are separate

| Reason | Retryable | Caller's correct response |
|---|---|---|
| `NOT_CONFIGURED` | no | Fix configuration; retrying never helps |
| `NOT_IMPLEMENTED` | no | The owning task has not landed |
| `CAPABILITY_UNSUPPORTED` | no | Use a different model, not another attempt |
| `PROVIDER_ERROR` | yes | Retry or fall back |
| `TIMEOUT` | yes | Retry |
| `RATE_LIMITED` | yes | Back off |
| `CIRCUIT_OPEN` | yes | Wait for the cooldown |
| `INVALID_RESPONSE` | yes | Retry; the provider replied with something unusable |

One catch-all reason would have collapsed all of these into "try again", which
is wrong for half of them.

---

## 2. Layers

```
Brain
  │  speaks only app.model_gateway.contracts
  ▼
ModelGateway          circuit breaker · routing · Brain event normalization
  ▼
ModelRouter           hard-constraint filtering, candidate selection
  ▼
ModelAdapter          the interface (Blueprint §12.1)
  ▼
providers/claude.py   the ONLY module that knows this provider exists
  ▼
Anthropic Messages API
```

The adapter interface is Blueprint §12.1 exactly: `capabilities`, `generate`,
`stream`, `structured_output`, `tool_call`, `health`.

---

## 3. Provider isolation, enforced by tests

`test_model_isolation.py` scans source rather than trusting review:

- no provider name (`anthropic`, `openai`, `elevenlabs`, `tavily`) appears
  outside the adapter package, the gateway factory, and the two configuration
  modules that declare variable names;
- the Brain imports nothing from `app.model_gateway.providers`;
- the Brain contains no HTTP client at all;
- only `providers/claude.py` knows the API endpoint;
- no credential-shaped literal exists anywhere in `app/`.

**Implemented with `httpx` rather than a vendor SDK.** The translation into
Pulse contracts has to be written either way, and doing it directly makes a
vendor type escaping structurally impossible — there is no vendor type in the
process.

---

## 4. Hard constraints

Brain v0.5 §41: constraints are filtered before scoring. With one provider the
scoring half is vacuous — tuning coefficients against a single candidate has no
signal in it — so TASK 07 implements the filter and a stable primary choice.

Checked: required modality, context capacity, structured output support, tool
call support.

**Every violation is reported, not just the first**, so one log line explains
the whole gap rather than sending someone round the loop one constraint at a
time.

A request no candidate can serve is **refused**, not attempted. Attempting it
produces a confidently wrong answer, which is worse than no answer.

---

## 5. Circuit breaker

Brain v0.4 §34–§35.

```
CLOSED     → consecutive failures counted
OPEN       → threshold reached; calls refused immediately
HALF_OPEN  → cooldown elapsed; limited probes allowed
```

**Refusing fast is the point.** A user told immediately that something is wrong
is better served than one who waits out a 30-second timeout to learn the same
thing.

Traffic returns only after the configured number of probes succeed, so a
provider that is still broken re-opens the breaker instead of taking the full
load again.

`DEGRADED` is a signal, not a gate: a provider failing intermittently still
receives traffic but is visible in telemetry.

---

## 6. Streaming into the Brain event contract

`stream_events()` is where the two transports converge:

```
ModelChunk (provider-neutral)
    → response_started · text_delta · response_completed · error
        → TASK 08 encodes over SSE
        → TASK 09 encodes over WebSocket
```

Neither transport invents an event; the contract lives in `app.brain.events`.

**A failure yields an `error` event and no `response_completed`**, so a client
cannot mistake a broken stream for a finished one.

The adapter translates the provider's server-sent events into neutral chunks.
Unknown event types are ignored rather than raising — a provider adding an event
must not break a running deployment.

---

## 7. Configuration

| Variable | Default | Notes |
|---|---|---|
| `MODEL_PROVIDER_PRIMARY` | `claude` | Unknown value → null adapter |
| `ANTHROPIC_API_KEY` | — | Server-only, `SecretStr`, header only |
| `ANTHROPIC_MODEL` | **none** | Deliberately no default |
| `MODEL_TIMEOUT_SECONDS` | 30 | |
| `MODEL_MAX_TOKENS` | 1024 | |
| `MODEL_CIRCUIT_FAILURE_THRESHOLD` | 5 | |
| `MODEL_CIRCUIT_COOLDOWN_SECONDS` | 30 | |

**`ANTHROPIC_MODEL` has no default on purpose.** An invented model id would
fail at the provider with a confusing 404; an unset one reports
`NOT_CONFIGURED` immediately and says which variable to set.

The credential travels in the request header only. A test asserts it never
appears in the request body, and provider error bodies — which carry request
ids and echoed input — are never surfaced in an exception or a user message.

Without configuration the service still starts and serves `/health`; the
gateway logs a warning and reports `NOT_CONFIGURED` when used.

---

## 8. What TASK 07 does not do

No voice provider, no memory, no knowledge, no tool execution, no autonomous
action, no routes. `tool_call` returns the model's **proposals**; validating and
executing them is the Tool Gateway's job (Brain v0.6 §49, TASK 18).

No model scoring. Deferred until a second provider exists.

**The Embedding Gateway is not included.** My canonicalization report proposed
it as TASK 07-B, but the TASK 07 brief covers the Model Gateway only. It must
land before TASK 11, which needs it for `memories.embedding`.

---

## 9. Tests

| File | Covers |
|---|---|
| `test_model_gateway.py` | 26 tests: the unavailability rule, hard constraints, circuit breaker open/probe/recover, event normalization, broken streams |
| `test_claude_adapter.py` | 25 tests: request and response translation, status-code mapping, SSE parsing, structured output, credential handling |
| `test_model_isolation.py` | 7 tests: the architectural boundary, checked by scanning source |

None need a network or a database.
