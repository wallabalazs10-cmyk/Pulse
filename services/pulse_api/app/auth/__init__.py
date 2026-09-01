"""Identity and device sessions.

Supabase Auth issues the tokens; this module verifies them. The client holds
the session material, the backend validates the identity before every protected
operation, and server-side authorization is authoritative (Repository Blueprint
§9).

    tokens.py   verify a bearer token -> VerifiedIdentity
    jwks.py     fetch and cache the provider's signing keys
    devices.py  device registration, listing and revocation
    errors.py   deliberately uninformative failures

Owner: TASK 04.
"""
