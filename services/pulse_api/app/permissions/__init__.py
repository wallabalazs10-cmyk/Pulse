"""Pulse-level authorization, server-authoritative.

An operating-system grant is never a Pulse grant: the two are stored and
enforced independently (Repository Blueprint §10). Permission state is checked
server-side before every protected operation, and absence of a grant is a
denial.

    capabilities.py  the ten capabilities, states, scopes, and the decision rule
    service.py       retrieval, update, revoke, pause, session expiry
    guard.py         the route dependency later tasks protect operations with
    errors.py        permission failures

Owner: TASK 05.
"""
