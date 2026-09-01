"""Orchestration boundary: intent, state machine, routing, response assembly.

The Brain coordinates Pulse's modules rather than replacing them (Brain v0.1
§1). Nothing calls those modules around it, and no module transitions state --
modules return results and the orchestrator decides what they mean.

    intent.py        versioned Intent / ExecutionContext / Decision schema
    states.py        the state machine and its legal transition table
    routing.py       server-authoritative capability and permission routing
    events.py        the normalized streaming event contract
    ports.py         protocols for the modules the Brain calls
    trace.py         machine-readable, privacy-minimised decision trace
    orchestrator.py  the decision loop
    errors.py        expected failures, each with a user-safe message

Owner: TASK 06. Model provider integration is TASK 07.
"""
