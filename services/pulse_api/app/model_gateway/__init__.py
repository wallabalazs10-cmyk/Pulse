"""Provider-agnostic model access.

The Brain depends on the contracts here, never on a provider. A provider switch
is a change of adapter, not a change of domain model (Brain v0.4 §37).

    contracts.py   provider-neutral types, including explicit unavailability
    adapter.py     the interface every provider implements, plus a null adapter
    router.py      hard-constraint filtering and candidate selection
    health.py      health tracking and the circuit breaker
    gateway.py     the facade the Brain talks to
    errors.py      failures, each carrying a structured reason
    providers/     the only modules that know a provider exists

**The unavailability rule**: an unreachable provider is never representable as
a successful, empty response. Failures raise; readiness is reported separately.

Owner: TASK 07. Voice, memory, knowledge and tool execution are later tasks.
"""
