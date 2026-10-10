"""Rate limiting.

Master §17 lists rate limiting among the security requirements. Two distinct
risks, and they need different limits:

* **Cost.** A model or embedding call costs money and provider quota. An
  unbounded caller can exhaust both for everyone.
* **Abuse.** Authentication and search endpoints are the ones worth grinding
  against, and they are cheap enough that a generous limit still stops nothing.

Limits are **per identity**, not per connection: an attacker controls how many
connections they open, so a per-connection limit limits nothing.

In-process and deliberately simple. A single instance is the current deployment
shape; a shared limiter arrives with horizontal scaling. Stated plainly rather
than implied, because a per-process limiter silently multiplies by the replica
count.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Final

#: Requests per window, per identity, for each class of endpoint.
#:
#: Chosen to be invisible to a person and obstructive to a script. A human in a
#: fast conversation sends a handful of turns a minute; 30 leaves generous
#: headroom while making a thousand-request burst impossible.
#: ``expensive`` covers the model, embedding and live-search paths -- the ones
#: that cost money and provider quota. ``auth`` is tightest because credential
#: grinding is the attack a generous limit does nothing about.
DEFAULT_LIMITS: Final[dict[str, tuple[int, float]]] = {
    # category: (requests, window seconds)
    "conversation": (30, 60.0),
    "expensive": (20, 60.0),
    "auth": (10, 60.0),
    "default": (120, 60.0),
}


#: Checks between eviction sweeps.
#:
#: Amortised rather than per-call: sweeping every request would make the hot
#: path proportional to the number of identities ever seen, which is the exact
#: cost the sweep exists to remove.
SWEEP_INTERVAL: Final = 1_000


@dataclass(slots=True)
class _Bucket:
    """A sliding window of recent request timestamps.

    A sliding window rather than a token bucket because the failure it prevents
    is a burst, and a token bucket refills smoothly enough to permit one.
    """

    hits: list[float] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Whether a request may proceed, and what to tell the caller."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int

    @property
    def headers(self) -> dict[str, str]:
        """Standard headers so a client can back off rather than hammer."""
        values = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(max(0, self.remaining)),
        }
        if not self.allowed:
            values["Retry-After"] = str(self.retry_after_seconds)
        return values


class RateLimiter:
    """Per-identity sliding-window limiter."""

    __slots__ = ("_buckets", "_checks", "_limits")

    def __init__(self, limits: dict[str, tuple[int, float]] | None = None) -> None:
        self._limits = dict(limits or DEFAULT_LIMITS)
        self._buckets: dict[tuple[str, str], _Bucket] = {}
        self._checks = 0

    def check(self, identity: str, category: str = "default") -> RateLimitDecision:
        """Record a request and decide whether it may proceed."""
        limit, window = self._limits.get(category, self._limits["default"])
        now = time.monotonic()
        key = (identity, category)

        self._checks += 1
        if self._checks % SWEEP_INTERVAL == 0:
            # Without this the bucket dict grows for the life of the process:
            # one entry per identity ever seen, never removed. A long-running
            # instance serving many users leaks steadily, which is a slow
            # outage rather than a visible bug.
            self._evict_idle(now)

        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket()
            self._buckets[key] = bucket

        cutoff = now - window
        bucket.hits = [hit for hit in bucket.hits if hit > cutoff]

        if len(bucket.hits) >= limit:
            oldest = bucket.hits[0]
            # Rounded up: a Retry-After that expires a moment early invites an
            # immediate retry that fails again.
            retry_after = max(1, int(window - (now - oldest)) + 1)
            return RateLimitDecision(
                allowed=False,
                limit=limit,
                remaining=0,
                retry_after_seconds=retry_after,
            )

        bucket.hits.append(now)
        return RateLimitDecision(
            allowed=True,
            limit=limit,
            remaining=limit - len(bucket.hits),
            retry_after_seconds=0,
        )

    def _evict_idle(self, now: float) -> None:
        """Drop buckets whose window has entirely expired.

        An identity with no request inside any window carries no state worth
        keeping -- its next request behaves identically whether the bucket was
        retained or rebuilt.
        """
        longest = max((window for _, window in self._limits.values()), default=60.0)
        cutoff = now - longest
        stale = [
            key
            for key, bucket in self._buckets.items()
            if not bucket.hits or bucket.hits[-1] <= cutoff
        ]
        for key in stale:
            del self._buckets[key]

    def reset(self) -> None:
        self._buckets.clear()
        self._checks = 0

    @property
    def tracked_identities(self) -> int:
        return len({identity for identity, _ in self._buckets})


def categorise(path: str) -> str:
    """Classify a route so the right limit applies.

    Matched on the route template, so a path carrying an id cannot be
    misclassified by its contents.
    """
    if path.startswith("/v1/auth"):
        return "auth"
    if "/turns" in path or path.startswith("/v1/voice"):
        return "conversation"
    if path.endswith("/search") or path.endswith("/index") or "/tools" in path:
        return "expensive"
    if path.startswith("/v1/documents") and (path == "/v1/documents" or path.endswith("/ask")):
        # Reading a file, embedding it, and the model answering about it.
        return "expensive"
    return "default"


#: Process-wide limiter.
limiter: Final = RateLimiter()


__all__ = [
    "DEFAULT_LIMITS",
    "RateLimitDecision",
    "RateLimiter",
    "categorise",
    "limiter",
]
