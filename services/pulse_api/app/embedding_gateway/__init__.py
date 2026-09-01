"""Provider-agnostic embedding access.

Memory depends on the contracts here, never on a provider.

    contracts.py   provider-neutral types and explicit unavailability
    adapter.py     the interface, plus a null adapter that raises
    gateway.py     the facade, circuit breaker and dimension contract
    errors.py      failures carrying a structured reason
    providers/     the only modules that know a provider exists

**The unavailability rule**: a zero vector is a valid embedding, so an
unreachable provider is never representable as one. Failures raise.

Owner: TASK 11-A.
"""
