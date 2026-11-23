"""The person's own clock, as the phone reports it.

The server runs in UTC. What "tomorrow" means depends on where the person is, so
the phone says what time it is there, with its offset. These tests pin down
what is believed and what is not: a time with no offset is a guess, a time far
from the server's own clock is a wrong phone, and neither may ever fail a turn.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from app.api.routes.conversations import CreateTurnRequest
from app.conversation.local_time import (
    MAX_LOCAL_TIME_LENGTH,
    LocalClock,
    parse_local_time,
)
from pydantic import ValidationError

#: The server's own idea of the moment the phone reports below.
SERVER_NOW = datetime(2026, 11, 22, 16, 43, tzinfo=UTC)
PLUS_ONE = timezone(timedelta(hours=1))


def test_a_time_with_an_offset_is_believed() -> None:
    parsed = parse_local_time("2026-11-22T17:43:00+01:00", now=SERVER_NOW)

    assert parsed == datetime(2026, 11, 22, 17, 43, tzinfo=PLUS_ONE)
    assert parsed is not None
    assert parsed.utcoffset() == timedelta(hours=1)


def test_surrounding_spaces_are_ignored() -> None:
    assert parse_local_time("  2026-11-22T17:43:00+01:00 ", now=SERVER_NOW) is not None


def test_a_time_with_no_offset_is_a_guess_and_refused() -> None:
    assert parse_local_time("2026-11-22T17:43:00", now=SERVER_NOW) is None


@pytest.mark.parametrize(
    "raw",
    [None, 5, "", "   ", "tomorrow", "2026-11-22", "17:43", "x" * (MAX_LOCAL_TIME_LENGTH + 1)],
)
def test_anything_else_is_not_a_time(raw: object) -> None:
    assert parse_local_time(raw, now=SERVER_NOW) is None


def test_a_phone_a_few_days_off_is_not_believed() -> None:
    """A wrong phone clock would put a calendar entry on the wrong day."""
    assert parse_local_time("2026-11-25T17:43:00+01:00", now=SERVER_NOW) is None
    assert parse_local_time("2026-11-19T17:43:00+01:00", now=SERVER_NOW) is None


def test_a_correct_phone_far_east_or_west_is_believed() -> None:
    """The offset is part of the time, so the *instant* is what is compared."""
    assert parse_local_time("2026-11-23T05:43:00+13:00", now=SERVER_NOW) is not None
    assert parse_local_time("2026-11-22T06:43:00-10:00", now=SERVER_NOW) is not None


def test_the_real_clock_is_used_when_none_is_given() -> None:
    report = datetime.now(UTC).astimezone(timezone(timedelta(hours=2))).isoformat()

    assert parse_local_time(report) is not None


# ---------------------------------------------------------------------------
# A clock that keeps moving
# ---------------------------------------------------------------------------
def test_the_clock_moves_on_from_the_report() -> None:
    seconds = [100.0]
    start = datetime(2026, 11, 22, 17, 43, tzinfo=PLUS_ONE)
    clock = LocalClock(start, monotonic=lambda: seconds[0])

    assert clock.now() == start

    seconds[0] += 90
    assert clock.now() == datetime(2026, 11, 22, 17, 44, 30, tzinfo=PLUS_ONE)

    seconds[0] += 3600
    assert clock.now().utcoffset() == timedelta(hours=1)
    assert clock.now().hour == 18


def test_a_clock_is_made_only_from_a_usable_report() -> None:
    usable = datetime.now(UTC).astimezone(PLUS_ONE).isoformat()

    assert LocalClock.from_report(usable) is not None
    assert LocalClock.from_report("2026-11-22T17:43:00") is None
    assert LocalClock.from_report(None) is None
    assert LocalClock.from_report("garbage") is None


# ---------------------------------------------------------------------------
# The request model
# ---------------------------------------------------------------------------
def test_a_turn_request_may_carry_the_time() -> None:
    request = CreateTurnRequest(text="tedd be", local_time="2026-11-22T17:43:00+01:00")

    assert request.local_time == "2026-11-22T17:43:00+01:00"


def test_a_turn_request_without_it_is_unchanged() -> None:
    assert CreateTurnRequest(text="tedd be").local_time is None


def test_an_absurdly_long_time_is_refused_at_the_door() -> None:
    with pytest.raises(ValidationError):
        CreateTurnRequest(text="x", local_time="2" * (MAX_LOCAL_TIME_LENGTH + 1))
