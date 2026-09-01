"""Conversations, turns and the streaming turn pipeline.

    repository.py  RLS-scoped persistence, schema-native idempotency
    service.py     the turn pipeline: persist, orchestrate, stream, persist
    generation.py  the seam between the Brain's response port and the gateway
    streams.py     active stream registry, for server-side cancellation
    errors.py

Owner: TASK 08. Voice, memory, knowledge and tool execution are later tasks.
"""
