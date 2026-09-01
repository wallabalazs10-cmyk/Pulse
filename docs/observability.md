# Pulse Observability

TASK 23: structured logs, request ids, latency metrics, provider and tool health,
and error tracking.

Acceptance: **a request can be traced across the Brain, model and tool layers
without logging secrets.** Both halves are enforced by mechanism, not
convention.

---

## 1. No secrets in logs

Two mechanisms, and the first matters more.

### Structured fields are allow-listed

Only names on `SAFE_FIELDS` are emitted; everything else is dropped. So a
well-meaning `logger.info("saved", extra={"title": memory.title})` **cannot**
leak a memory into a log file.

A deny-list would have to anticipate every field anyone ever adds. An allow-list
only has to know what is safe — a much smaller and more stable set. Every entry
is an identifier, a category, a count or a duration: something describing the
*shape* of what happened, never its content.

A test asserts the list is disjoint from a set of content-bearing names
(`title`, `transcript`, `prompt`, `arguments`, `token`, …), so the list cannot
drift into unsafe territory unnoticed.

### Messages are scrubbed

The backstop, not the primary defence. JWTs, provider keys (`sk-`, `tvly-`,
`xi-`), `Bearer` values, card-shaped digit runs, emails and `secret=…` fragments
are replaced before the record is written. Pattern matching cannot know that a
sentence is a user's private thought, which is why the allow-list carries the
weight.

**Redaction happens in the formatter**, not at the call site. A caller who
forgets is the normal case, so the guarantee lives at the last point before the
write.

**Exceptions log their type, never a traceback** — a traceback carries file
paths, local variable reprs and occasionally the very content this module exists
to exclude.

---

## 2. Correlation across layers

The Brain, model gateway and tool gateway share no call signature. Threading an
id through every function that might one day log would couple unrelated modules
to observability.

A `contextvars` variable carries it instead: bound once per request, read
wherever a record is written. A tool executor three layers down emits the same
`request_id` as the HTTP handler without knowing one exists.

`contextvars` rather than a thread-local, because the service is async and a
thread-local leaks between concurrent requests on one thread — the normal case
here, not an edge case.

`release()` **resets** rather than clears, so a nested bind does not wipe the
outer request's ids when it finishes.

Instrumented today: `request.completed` / `request.failed`, `tool.refused` /
`tool.completed` (with `operation_id` and `trace_id`), and `model.unavailable`
(with reason and retryability).

---

## 3. Metrics

In-process and deliberately small — the MVP needs "is this slow, is this
failing, which layer", not a metrics platform. Call sites are stable so a real
backend can be swapped in without touching every module.

- Latency buckets are chosen around what a person notices: 100 ms instant,
  500 ms responsive, 2 s slow, 10 s broken.
- **Timers record on failure too.** A request that times out is exactly the one
  whose latency you want; a timer that only fires on success makes an outage
  look like an absence of traffic.
- Provider health is a **numeric gauge**, because "is anything zero?" is a
  question a backend can alert on and "is any label UNAVAILABLE?" is not.
- Label values are length-bounded. An unbounded label set is how a metrics store
  becomes a log store by accident — and labels are the classic route for private
  data to reach observability.

---

## 4. Request ids

Generated per request and returned in `X-Request-Id`, so a user reporting a
problem can quote something that appears in the logs.

An inbound `X-Request-Id` is accepted for correlation with a caller's own logs,
but **bounded and scrubbed** first — a header reaches a log line, and must not
be able to inject content into one.

The **route template** is logged, not the resolved path: `/v1/memories/{memory_id}`
rather than a URL containing a real id.

---

## 5. Tests

`tests/test_telemetry.py` — 23 tests. **31 assertions executed** against the
real modules: every credential shape scrubbed, user content unloggable even when
passed deliberately, the allow-list proven disjoint from content-bearing names,
exception types without tracebacks, correlation attaching without being passed,
nested bind/release, and metric labelling and bounding.
