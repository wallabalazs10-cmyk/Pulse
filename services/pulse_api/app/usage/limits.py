"""A daily allowance per person.

The beta runs on paid providers, so one person (or one runaway client) must not
be able to spend without bound. This counts **actions**, not money: a message,
a spoken utterance, a file. It is a proxy for cost, not a measure of it; the
provider-side spend limits are the hard ceiling, and this is what keeps a single
account from reaching it alone.

**Durable.** The count lives in ``usage_daily`` rather than in this process, so a
deploy does not give everyone a fresh day.

**Atomic.** One statement increments the row *and* refuses at the limit, so
parallel requests cannot slip past it.

**Fails open.** If the counter itself cannot be read or written, the request
goes ahead and the failure is logged. A fault in the allowance must not lock
testers out of the product -- at the price that, for that moment, the allowance
does not protect. Chosen deliberately for the beta.

**A limit of 0 means no limit**, which is also how it is switched off.

Reset: the day is the UTC calendar day, so the allowance renews at UTC midnight.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final
from uuid import UUID

from app.common.config import Settings
from app.common.database import Database

logger = logging.getLogger("pulse-api")

#: What a person sees, and the code the app recognises, when the allowance is
#: used up. The code is not an environment variable name on purpose: the
#: repository forbids those in client sources, and the client knows this one.
DAILY_LIMIT_CODE: Final = "DAILY_LIMIT_REACHED"
DAILY_LIMIT_MESSAGE: Final = "You have reached today's limit. Try again tomorrow."


class UsageKind(StrEnum):
    """What is being counted. The values are stored, so they are part of the schema."""

    TURN = "turn"
    DOCUMENT = "document"


#: Increment today's row, or refuse once it has reached the limit.
#:
#: No row comes back when the limit is reached: the ``where`` on the update
#: stops it. The date is the database's own UTC day, so every instance of the
#: API agrees on when the day turns over. ``$2`` is always at least 1 here, so a
#: first use of the day always fits.
_CONSUME: Final = """
insert into usage_daily (user_id, day, kind, used)
values (pulse_auth.current_user_id(), (now() at time zone 'utc')::date, $1, 1)
on conflict (user_id, day, kind)
do update set used = usage_daily.used + 1
  where usage_daily.used < $2
returning used
"""


@dataclass(frozen=True, slots=True)
class UsageDecision:
    """Whether one more action may go ahead."""

    allowed: bool
    kind: UsageKind
    limit: int
    used: int
    retry_after_seconds: int = 0


def seconds_until_utc_midnight(now: datetime) -> int:
    """Whole seconds to the next UTC midnight, never less than one."""
    moment = now.astimezone(UTC)
    tomorrow = (moment + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - moment).total_seconds()) + 1)


class UsageLimiter:
    """Counts a person's actions against the day's allowance."""

    __slots__ = ("_clock", "_database", "_settings")

    def __init__(
        self,
        database: Database | None,
        settings: Settings,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._database = database
        self._settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))

    def limit_for(self, kind: UsageKind) -> int:
        if kind is UsageKind.TURN:
            return self._settings.usage_daily_turns
        return self._settings.usage_daily_documents

    def for_user(self, user_id: UUID) -> UserUsage:
        """A handle bound to one person, for code that does not carry their id."""
        return UserUsage(self, user_id)

    async def consume(self, user_id: UUID, kind: UsageKind) -> UsageDecision:
        """Count one action and say whether it may go ahead. Never raises."""
        limit = self.limit_for(kind)
        if limit <= 0 or self._database is None:
            return UsageDecision(True, kind, limit, 0)

        try:
            async with self._database.authenticated_session(user_id) as session:
                row = await session.fetchrow(_CONSUME, kind.value, limit)
        except Exception:
            # Nothing about the person is logged: the kind of use is all there is
            # to say. See "fails open" above.
            logger.warning("usage.check_failed kind=%s", kind.value, exc_info=True)
            return UsageDecision(True, kind, limit, 0)

        if row is None:
            logger.info("usage.limit_reached kind=%s limit=%d", kind.value, limit)
            return UsageDecision(
                False,
                kind,
                limit,
                limit,
                retry_after_seconds=seconds_until_utc_midnight(self._clock()),
            )
        return UsageDecision(True, kind, limit, int(row["used"]))


class UserUsage:
    """The allowance of one person, for code that already knows who they are."""

    __slots__ = ("_limiter", "_user_id")

    def __init__(self, limiter: UsageLimiter, user_id: UUID) -> None:
        self._limiter = limiter
        self._user_id = user_id

    async def consume(self, kind: UsageKind) -> UsageDecision:
        return await self._limiter.consume(self._user_id, kind)


__all__ = [
    "DAILY_LIMIT_CODE",
    "DAILY_LIMIT_MESSAGE",
    "UsageDecision",
    "UsageKind",
    "UsageLimiter",
    "UserUsage",
    "seconds_until_utc_midnight",
]
