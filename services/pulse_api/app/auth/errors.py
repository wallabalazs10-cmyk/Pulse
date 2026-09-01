"""Authentication errors.

Every message here is written to be safe to return to a caller and safe to log.
None of them reveals which part of a token failed, whether a user exists, or
anything about the configured identity provider.

That is deliberate. A verifier that says "signature valid but audience wrong"
is an oracle: it tells an attacker which knob to turn next. The caller gets one
of two answers -- the credential is not acceptable, or the service cannot check
right now -- and the detail goes to the server log.
"""

from __future__ import annotations


class AuthenticationError(Exception):
    """Base class for authentication failures."""


class InvalidCredentialsError(AuthenticationError):
    """The presented token is missing, malformed, expired or not trusted.

    Maps to HTTP 401. One error for every rejection reason, on purpose.
    """


class SigningKeyUnavailableError(AuthenticationError):
    """Signing keys could not be retrieved or none matched the token.

    Maps to HTTP 503, not 401: the credential may be perfectly valid and the
    fault is ours. Reporting it as 401 would make an outage look like a
    password problem and send every user to a login screen that cannot help.
    """


class DeviceNotRegisteredError(AuthenticationError):
    """The device is unknown or has been revoked.

    Maps to HTTP 401. Revoking a device deletes its record, so "unknown" and
    "revoked" are the same state and produce the same answer.
    """


__all__ = [
    "AuthenticationError",
    "DeviceNotRegisteredError",
    "InvalidCredentialsError",
    "SigningKeyUnavailableError",
]
