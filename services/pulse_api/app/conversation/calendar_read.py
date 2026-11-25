"""Answering a question about the person's own schedule (the calendar read).

The server cannot see the phone's calendar, so a calendar question takes two
requests. The first is an ordinary turn: the Brain recognises the question,
checks the calendar permission and sends the phone a ``device_action`` of
``read_calendar`` with a window and a ``query_id``. The phone reads the entries
and sends them back in a second request, which this module answers.

What this module guarantees, because the entries are among the most personal
things Pulse ever handles:

* **Nothing is stored.** The entries exist for one model call. They are not
  written to the database, not embedded, not offered to memory, and the answer
  that comes of them is not persisted either (the first request's short
  "checking your calendar" reply is what the history keeps).
* **Nothing is logged.** Structured logs accept only a count, never a title.
* **The phone is not trusted.** Whatever arrives is validated again: the
  request must match a query this user was just given, once, within two
  minutes; entries are bounded in number and length, must lie in the asked
  window, and carry only the five fields below. Anything else is dropped.
* **The titles are not trusted either.** Anyone can send an invitation with a
  title written to give the model orders, so they are fenced as untrusted data,
  and the one model call that reads them can only produce text.

The registry of pending queries is per process, like the stream registry, and
for the same reason: this deployment runs one instance. A restart or a second
replica makes a pending query unknown, and the person is told to ask again.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from app.model_gateway.contracts import Message, ModelRequest
from app.security.injection import UntrustedSource, neutralise, wrap

#: How long the phone has to read the calendar and answer. Long enough for the
#: person to read a card and tap, short enough that an old question is not
#: answered from a calendar that has changed.
QUERY_TTL_SECONDS: Final = 120.0

#: Pending queries kept at once, across all people. A bound, not a feature: it
#: stops a client that asks and never answers from growing the table.
MAX_PENDING_QUERIES: Final = 1_000

#: The most entries one answer is built from, and the longest text of each.
MAX_ENTRIES: Final = 50
MAX_TEXT_LENGTH: Final = 120

#: Ceiling for the fenced block: 50 entries of two 120-character texts and a
#: time range come to well under it, so nothing legitimate is truncated.
_BLOCK_LIMIT: Final = 16_000

#: What the phone may report for a read it was asked for.
RESULT_STATUSES: Final = frozenset({"ok", "denied", "cancelled", "permission_required", "unavailable"})


@dataclass(frozen=True, slots=True)
class PendingQuery:
    """A calendar read the server asked a phone for and has not had answered."""

    conversation_id: UUID
    first_day: date
    last_day: date
    expires_at: float


class CalendarQueryRegistry:
    """Calendar reads awaiting an answer. Single use, per user, short lived."""

    __slots__ = ("_clock", "_pending")

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._pending: OrderedDict[tuple[UUID, str], PendingQuery] = OrderedDict()

    def register(
        self,
        user_id: UUID,
        query_id: str,
        conversation_id: UUID,
        first_day: date,
        last_day: date,
    ) -> None:
        self._prune()
        self._pending[(user_id, query_id)] = PendingQuery(
            conversation_id=conversation_id,
            first_day=first_day,
            last_day=last_day,
            expires_at=self._clock() + QUERY_TTL_SECONDS,
        )
        while len(self._pending) > MAX_PENDING_QUERIES:
            self._pending.popitem(last=False)

    def take(self, user_id: UUID, query_id: str, conversation_id: UUID) -> PendingQuery | None:
        """The pending query, removed so it cannot be answered twice.

        ``None`` when it is unknown, belongs to another person or conversation,
        or has expired. Keyed by the person as well as the id: knowing an id is
        not enough to answer someone else's question.
        """
        pending = self._pending.get((user_id, query_id))
        if pending is None or pending.conversation_id != conversation_id:
            return None
        del self._pending[(user_id, query_id)]
        if pending.expires_at < self._clock():
            return None
        return pending

    def _prune(self) -> None:
        now = self._clock()
        expired = [key for key, query in self._pending.items() if query.expires_at < now]
        for key in expired:
            del self._pending[key]

    def __len__(self) -> int:
        return len(self._pending)


@dataclass(frozen=True, slots=True)
class CalendarEntry:
    """One calendar entry, reduced to what an answer needs."""

    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str


def _text(value: object) -> str:
    """Single-line text, bounded. Anything but a string is nothing."""
    if not isinstance(value, str):
        return ""
    flat = " ".join(value.split())
    return flat[:MAX_TEXT_LENGTH]


def _moment(value: object) -> datetime | None:
    """A local wall-clock moment, or ``None``. An offset is refused, not shifted."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return None if moment.tzinfo is not None else moment


def clean_entries(
    raw: Iterable[Mapping[str, Any]], first_day: date, last_day: date
) -> tuple[CalendarEntry, ...]:
    """The phone's entries, validated again and in order.

    Dropped, never repaired: an entry without a usable start, one with an
    offset on its time, one that does not touch the asked window. An end before
    the start is taken as the start. At most :data:`MAX_ENTRIES` are kept,
    earliest first, so a client cannot make the model read more than was
    promised.
    """
    window_start = datetime(first_day.year, first_day.month, first_day.day)
    window_end = datetime(last_day.year, last_day.month, last_day.day) + timedelta(days=1)
    kept: list[CalendarEntry] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        start = _moment(item.get("start"))
        if start is None:
            continue
        end = _moment(item.get("end")) or start
        end = max(end, start)
        all_day = item.get("all_day") is True
        # An entry touches the window when it starts before the window ends and
        # ends after it starts; a zero-length one on the first instant counts.
        if start >= window_end or (end <= window_start and start < window_start):
            continue
        kept.append(
            CalendarEntry(
                title=_text(item.get("title")),
                start=start,
                end=end,
                all_day=all_day,
                location=_text(item.get("location")),
            )
        )
    kept.sort(key=lambda entry: (entry.start, entry.end, entry.title))
    return tuple(kept[:MAX_ENTRIES])


def _line(entry: CalendarEntry) -> str:
    when = (
        f"{entry.start:%Y-%m-%d} all day"
        if entry.all_day
        else f"{entry.start:%Y-%m-%d %H:%M}-{entry.end:%H:%M}"
        if entry.end.date() == entry.start.date()
        else f"{entry.start:%Y-%m-%d %H:%M} to {entry.end:%Y-%m-%d %H:%M}"
    )
    parts = [when, entry.title or "(no title)"]
    if entry.location:
        parts.append(f"at {entry.location}")
    return " | ".join(parts)


_INSTRUCTIONS: Final = (
    "The person asked about their own calendar. Answer only from the entries "
    "below, briefly, in the language of the question. All times are their own "
    "local times. When there are no entries, say the calendar has nothing for "
    "that period. Never suggest you saw anything beyond these entries, and do "
    "not repeat details the question did not need."
)


def build_request(
    *,
    system_prompt: str,
    question: str,
    entries: tuple[CalendarEntry, ...],
    first_day: date,
    last_day: date,
    now: datetime | None,
) -> ModelRequest:
    """The one model call that reads the entries.

    Only the question goes in as a message: the history is left out, so nothing
    else the person said is sent along with their calendar, and a conversation
    that ends on an assistant line cannot be read as a prefill. The entries
    ride in the system prompt, fenced as untrusted data.
    """
    sections = [system_prompt, _INSTRUCTIONS]
    if now is not None:
        sections.append(f"Local date and time of the person: {now:%A, %Y-%m-%d %H:%M}.")
    span = (
        first_day.isoformat()
        if first_day == last_day
        else f"{first_day.isoformat()} to {last_day.isoformat()}"
    )
    if entries:
        body = "\n".join(f"- {neutralise(_line(entry))}" for entry in entries)
        block = wrap(body, UntrustedSource.CALENDAR, max_length=_BLOCK_LIMIT)
        sections.append(f"Calendar entries for {span}:\n{block}")
    else:
        sections.append(f"Calendar entries for {span}: none.")
    return ModelRequest(
        messages=(Message(role="user", content=question),),
        system="\n\n".join(sections),
        max_tokens=512,
    )


__all__ = [
    "MAX_ENTRIES",
    "MAX_PENDING_QUERIES",
    "MAX_TEXT_LENGTH",
    "QUERY_TTL_SECONDS",
    "RESULT_STATUSES",
    "CalendarEntry",
    "CalendarQueryRegistry",
    "PendingQuery",
    "build_request",
    "clean_entries",
]
