"""The person's own clock, as their phone reports it.

A request such as "remind me next Tuesday at three" cannot be understood
without knowing today's date *where the person is*. The server runs in UTC and
knows nothing of the person's time zone, so the phone says what time it is
there, with its UTC offset, and the Brain passes that on to the places that
need it.

Two rules keep this safe. A time with no offset is refused, because "15:00"
without a zone is a guess. And a time that disagrees with the server's own
clock by more than a day is refused too: a phone with a wrong clock would
otherwise put a calendar entry on the wrong day. In both cases the answer is
``None``, never an error -- a turn without a local time still works, it just
cannot be given a date.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

#: Longest ISO-8601 text accepted ("2026-11-22T17:43:00.123456+05:30" fits).
MAX_LOCAL_TIME_LENGTH: Final = 40

#: How far the phone's clock may differ from the server's before it is not
#: believed. Real time zones differ from UTC by hours, but the *instant* a
#: correct phone reports is the same one the server sees, to within seconds.
MAX_CLOCK_SKEW: Final = timedelta(days=1)


def parse_local_time(raw: object, *, now: datetime | None = None) -> datetime | None:
    """An aware local time from the phone's text, or ``None`` when not usable."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > MAX_LOCAL_TIME_LENGTH:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None or moment.utcoffset() is None:
        return None
    reference = now if now is not None else datetime.now(UTC)
    if abs(moment - reference) > MAX_CLOCK_SKEW:
        return None
    return moment


class LocalClock:
    """The person's local time, kept current from one report.

    A voice session sends its local time once, when it connects, and may run
    for a long while. This keeps the report moving with the server's own
    monotonic clock so the time is right when the person speaks, not when they
    connected.
    """

    __slots__ = ("_mark", "_monotonic", "_start")

    def __init__(
        self,
        start: datetime,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._start = start
        self._monotonic = monotonic
        self._mark = monotonic()

    @classmethod
    def from_report(cls, raw: object) -> LocalClock | None:
        """A clock from the phone's report, or ``None`` when it is not usable."""
        start = parse_local_time(raw)
        return None if start is None else cls(start)

    def now(self) -> datetime:
        """The person's local time right now."""
        return self._start + timedelta(seconds=self._monotonic() - self._mark)


__all__ = ["MAX_CLOCK_SKEW", "MAX_LOCAL_TIME_LENGTH", "LocalClock", "parse_local_time"]
