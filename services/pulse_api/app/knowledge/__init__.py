"""Knowledge Engine: source adapters, domain routing, freshness validation.

    contracts.py   provider-neutral types, metadata, explicit unavailability
    adapter.py     the KnowledgeSource interface plus a null source
    gateway.py     domain routing and freshness validation
    brain_port.py  adapter for the Brain KnowledgePort
    sources/       the only modules that know a provider exists

Owner: TASK 16.
"""
