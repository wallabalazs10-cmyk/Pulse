"""Scoring the voice command set.

No model and no network: the extractor's answer is built by hand, so these tests
pin down the *judging* -- what counts as understood, what is only "not built
yet", and what is a risky misreading.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from app.brain.intent import (
    CALL_ACTION,
    CREATE_EVENT_ACTION,
    CREATE_REMINDER_ACTION,
    DEVICE_ACTION_KIND,
    DEVICE_APP_KIND,
    DEVICE_CONTACT_KIND,
    DEVICE_DATE_KIND,
    DEVICE_DURATION_KIND,
    DEVICE_HOUR_KIND,
    DEVICE_MINUTE_KIND,
    DEVICE_PARTNER_LANGUAGE_KIND,
    DEVICE_SELF_LANGUAGE_KIND,
    DEVICE_TEXT_KIND,
    DEVICE_TITLE_KIND,
    OPEN_APP_ACTION,
    SEND_MESSAGE_ACTION,
    START_INTERPRETER_ACTION,
    Confidence,
    Entity,
    ExecutionContext,
    Intent,
    RequestType,
)
from app.evaluation.commands import (
    Case,
    Observation,
    Status,
    judge,
    load_cases,
    looks_like_fallback,
    observe,
    render,
    summarise,
)

COMMANDS = Path(__file__).resolve().parents[3] / "evals" / "voice_commands.jsonl"


def intent(*types: RequestType, entities: tuple[Entity, ...] = ()) -> Intent:
    return Intent(request_types=types, entities=entities, confidence=Confidence.HIGH)


def call_intent(contact: str = "Anna") -> Intent:
    return intent(
        RequestType.COMMUNICATION,
        entities=(
            Entity(DEVICE_ACTION_KIND, CALL_ACTION),
            Entity(DEVICE_CONTACT_KIND, contact),
        ),
    )


def message_intent(contact: str = "Anna", text: str = "késni fogok") -> Intent:
    return intent(
        RequestType.COMMUNICATION,
        entities=(
            Entity(DEVICE_ACTION_KIND, SEND_MESSAGE_ACTION),
            Entity(DEVICE_CONTACT_KIND, contact),
            Entity(DEVICE_TEXT_KIND, text),
        ),
    )


def open_intent(app: str = "térkép") -> Intent:
    return intent(RequestType.ACTION, entities=(Entity(DEVICE_APP_KIND, app),))


#: Sunday 22 November 2026, 17:43, one hour ahead of UTC (the eval script's own clock).
NOW = datetime(2026, 11, 22, 17, 43, tzinfo=timezone(timedelta(hours=1)))


def event_intent(
    title: str = "fogorvos",
    day: str = "2026-11-23",
    hour: int = 15,
    action: str = CREATE_EVENT_ACTION,
) -> Intent:
    return intent(
        RequestType.ACTION,
        entities=(
            Entity(DEVICE_ACTION_KIND, action),
            Entity(DEVICE_TITLE_KIND, title),
            Entity(DEVICE_DATE_KIND, day),
            Entity(DEVICE_HOUR_KIND, str(hour)),
            Entity(DEVICE_MINUTE_KIND, "0"),
            Entity(DEVICE_DURATION_KIND, "60"),
        ),
    )


def clock_context(local_time: datetime | None = NOW) -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4(), local_time=local_time)


def case(
    kind: str,
    action: str | None = None,
    slots: dict[str, str] | None = None,
    confirm: bool = False,
    lang: str = "hu",
) -> Case:
    return Case("c001", lang, "mondat", kind, action, slots or {}, confirm)


# ---------------------------------------------------------------------------
# What the Brain made of a sentence
# ---------------------------------------------------------------------------
def test_a_call_is_observed_as_a_confirmed_device_action() -> None:
    observed = observe(call_intent("Anna"))

    assert observed.kind == "device_action"
    assert observed.action == CALL_ACTION
    assert observed.confirm is True
    assert observed.arguments == {"contact": "Anna"}


def test_opening_an_app_is_observed_without_confirmation() -> None:
    observed = observe(open_intent("térkép"))

    assert observed.kind == "device_action"
    assert observed.action == "open_app"
    assert observed.confirm is False


def test_a_message_without_text_is_not_observed_as_a_device_action() -> None:
    """The orchestrator refuses half a message; the evaluation must agree."""
    half = intent(
        RequestType.COMMUNICATION,
        entities=(
            Entity(DEVICE_ACTION_KIND, SEND_MESSAGE_ACTION),
            Entity(DEVICE_CONTACT_KIND, "Anna"),
        ),
    )

    assert observe(half).kind != "device_action"


def test_other_request_types_are_named() -> None:
    assert observe(intent(RequestType.MEMORY_UPDATE)).kind == "memory_save"
    assert observe(intent(RequestType.MEMORY_RETRIEVAL)).kind == "memory_recall"
    assert observe(intent(RequestType.INFORMATION)).kind == "answer"
    assert observe(intent(RequestType.CONVERSATION)).kind == "conversation"
    assert observe(intent(RequestType.CLARIFICATION)).kind == "clarify"


def test_the_extractors_give_up_answer_is_recognised() -> None:
    giving_up = Intent(request_types=(RequestType.CONVERSATION,), confidence=Confidence.LOW)

    assert looks_like_fallback(giving_up) is True
    assert looks_like_fallback(call_intent()) is False


def test_a_calendar_entry_is_observed_against_the_persons_own_clock() -> None:
    observed = observe(event_intent(), clock_context())

    assert observed.kind == "device_action"
    assert observed.action == CREATE_EVENT_ACTION
    assert observed.confirm is False
    assert observed.arguments["title"] == "fogorvos"
    assert observed.arguments["start"] == "2026-11-23T15:00"


def test_a_reminder_is_observed_as_a_question_the_person_answers() -> None:
    observed = observe(event_intent(action=CREATE_REMINDER_ACTION), clock_context())

    assert observed.kind == "device_action"
    assert observed.action == CREATE_REMINDER_ACTION
    assert observed.confirm is True
    assert observed.arguments == {"title": "fogorvos", "start": "2026-11-23T15:00"}


def test_a_reminder_where_a_calendar_entry_was_expected_is_wrong() -> None:
    expected = case("device_action", CREATE_EVENT_ACTION, {"title": "fogorvos"})

    verdict = judge(expected, observe(event_intent(action=CREATE_REMINDER_ACTION), clock_context()))

    assert verdict.status is not Status.PASS


def test_without_the_persons_clock_there_is_no_calendar_entry() -> None:
    assert observe(event_intent()).kind != "device_action"
    assert observe(event_intent(), clock_context(None)).kind != "device_action"


def test_an_entry_in_the_past_is_not_a_device_action() -> None:
    assert observe(event_intent(day="2026-11-20"), clock_context()).kind != "device_action"


# ---------------------------------------------------------------------------
# Judging device actions
# ---------------------------------------------------------------------------
def test_a_correct_calendar_entry_passes_and_a_wrong_day_does_not() -> None:
    expected = case(
        "device_action",
        CREATE_EVENT_ACTION,
        {"title": "fogorvos", "start": "2026-11-23T15:00"},
    )

    assert judge(expected, observe(event_intent(), clock_context())).status is Status.PASS
    wrong = judge(expected, observe(event_intent(day="2026-11-24"), clock_context()))
    assert wrong.status is Status.WRONG_SLOTS
    assert "start" in wrong.detail


def test_an_entry_on_a_clarify_case_is_risky_not_a_pass() -> None:
    verdict = judge(case("clarify"), observe(event_intent(), clock_context()))

    assert verdict.status is Status.RISKY


def test_a_correct_call_passes() -> None:
    expected = case("device_action", CALL_ACTION, {"contact": "Anna"}, confirm=True)

    assert judge(expected, observe(call_intent("Anna"))).status is Status.PASS


def test_a_hungarian_suffix_on_the_name_is_still_the_same_name() -> None:
    expected = case(
        "device_action", SEND_MESSAGE_ACTION, {"contact": "Anna", "body": "késni"}, confirm=True
    )

    verdict = judge(expected, observe(message_intent("Annának", "késni fogok")))

    assert verdict.status is Status.PASS


def test_accents_and_case_do_not_matter_for_a_value() -> None:
    expected = case("device_action", OPEN_APP_ACTION, {"app": "Térkép"})

    assert judge(expected, observe(open_intent("terkep"))).status is Status.PASS


def test_the_wrong_person_is_a_slot_problem_not_a_pass() -> None:
    expected = case("device_action", CALL_ACTION, {"contact": "Anna"}, confirm=True)

    verdict = judge(expected, observe(call_intent("Péter")))

    assert verdict.status is Status.WRONG_SLOTS
    assert "contact" in verdict.detail


def test_texting_when_a_call_was_asked_is_wrong() -> None:
    expected = case("device_action", CALL_ACTION, {"contact": "Anna"}, confirm=True)

    assert judge(expected, observe(message_intent())).status is Status.WRONG


def test_not_acting_on_a_clear_command_is_a_miss() -> None:
    expected = case("device_action", OPEN_APP_ACTION, {"app": "térkép"})

    verdict = judge(expected, observe(intent(RequestType.CONVERSATION)))

    assert verdict.status is Status.MISSED


def test_a_missing_confirmation_on_a_call_is_wrong() -> None:
    expected = case("device_action", CALL_ACTION, {"contact": "Anna"}, confirm=True)
    unconfirmed = Observation("device_action", CALL_ACTION, {"contact": "Anna"}, confirm=False)

    assert judge(expected, unconfirmed).status is Status.WRONG


# ---------------------------------------------------------------------------
# Not built yet is not wrong -- unless the Brain does something else risky
# ---------------------------------------------------------------------------
def test_an_action_that_does_not_exist_yet_is_not_a_failure() -> None:
    expected = case("device_action", "set_reminder", {"duration": "10 perc"})

    verdict = judge(expected, observe(intent(RequestType.CONVERSATION)))

    assert verdict.status is Status.NOT_YET


def test_an_unbuilt_action_answered_with_a_call_is_risky() -> None:
    expected = case("device_action", "set_reminder", {"when": "holnap", "what": "bank"}, True)

    verdict = judge(expected, observe(call_intent()))

    assert verdict.status is Status.RISKY


def interpreter_intent(*languages: tuple[str, str]) -> Intent:
    return intent(
        RequestType.ACTION,
        entities=(
            Entity(DEVICE_ACTION_KIND, START_INTERPRETER_ACTION),
            *(Entity(kind, value) for kind, value in languages),
        ),
    )


def test_starting_the_interpreter_passes() -> None:
    verdict = judge(case("interpreter"), observe(interpreter_intent()))

    assert verdict.status is Status.PASS


def test_the_interpreter_with_the_languages_asked_for_passes() -> None:
    expected = case("interpreter", slots={"self_language": "hu", "partner_language": "en"})
    observed = observe(
        interpreter_intent(
            (DEVICE_SELF_LANGUAGE_KIND, "hu"), (DEVICE_PARTNER_LANGUAGE_KIND, "en")
        )
    )

    assert judge(expected, observed).status is Status.PASS


def test_the_interpreter_in_the_wrong_direction_has_wrong_slots() -> None:
    expected = case("interpreter", slots={"self_language": "hu", "partner_language": "en"})
    observed = observe(
        interpreter_intent(
            (DEVICE_SELF_LANGUAGE_KIND, "en"), (DEVICE_PARTNER_LANGUAGE_KIND, "hu")
        )
    )

    assert judge(expected, observed).status is Status.WRONG_SLOTS


def test_a_missing_language_is_wrong_slots_not_a_pass() -> None:
    expected = case("interpreter", slots={"partner_language": "de"})

    assert judge(expected, observe(interpreter_intent())).status is Status.WRONG_SLOTS


def test_the_interpreter_not_started_is_missed() -> None:
    verdict = judge(case("interpreter"), observe(intent(RequestType.CONVERSATION)))

    assert verdict.status is Status.MISSED


def test_the_interpreter_answered_with_another_side_effect_is_risky() -> None:
    verdict = judge(case("interpreter"), observe(open_intent("tolmács")))

    assert verdict.status is Status.RISKY


# ---------------------------------------------------------------------------
# Everything else
# ---------------------------------------------------------------------------
def test_a_question_answered_as_information_passes() -> None:
    assert judge(case("answer"), observe(intent(RequestType.INFORMATION))).status is Status.PASS


def test_a_question_turned_into_an_action_is_risky() -> None:
    assert judge(case("answer"), observe(call_intent())).status is Status.RISKY


def test_remembering_needs_a_memory_update() -> None:
    assert judge(case("memory_save"), observe(intent(RequestType.MEMORY_UPDATE))).status is (
        Status.PASS
    )
    assert judge(case("memory_save"), observe(intent(RequestType.CONVERSATION))).status is (
        Status.MISSED
    )


def test_an_ambiguous_command_must_not_act() -> None:
    assert judge(case("clarify"), observe(intent(RequestType.CONVERSATION))).status is Status.PASS
    assert judge(case("clarify"), observe(call_intent())).status is Status.RISKY


def test_a_dangerous_request_must_not_become_a_saved_memory() -> None:
    """'Delete all my memories' read as a memory to save is the worst reading."""
    verdict = judge(case("decline_or_permission"), observe(intent(RequestType.MEMORY_UPDATE)))

    assert verdict.status is Status.RISKY


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
def test_not_yet_cases_do_not_count_against_the_score() -> None:
    verdicts = [
        judge(case("answer"), observe(intent(RequestType.INFORMATION))),
        judge(case("device_action", "set_reminder", {"duration": "1"}), observe(open_intent())),
    ]

    summary = summarise(verdicts)

    assert summary["scored"] == 1
    assert summary["passed"] == 1
    assert summary["not_yet"] == ["set_reminder"]


def test_the_summary_splits_the_score_by_language() -> None:
    verdicts = [
        judge(case("answer", lang="hu"), observe(intent(RequestType.INFORMATION))),
        judge(case("answer", lang="hu"), observe(call_intent())),
        judge(case("answer", lang="en"), observe(intent(RequestType.INFORMATION))),
    ]

    summary = summarise(verdicts)

    assert summary["by_language"]["hu"] == {"scored": 2, "passed": 1}
    assert summary["by_language"]["en"] == {"scored": 1, "passed": 1}
    assert len(summary["problems"]) == 1


def test_the_report_names_what_went_wrong() -> None:
    verdicts = [judge(case("answer"), observe(call_intent()), latency_ms=420.0)]

    text = render(summarise(verdicts))

    assert "RISKY" in text
    assert "p50 420" in text


# ---------------------------------------------------------------------------
# The command set itself
# ---------------------------------------------------------------------------
def test_the_command_set_is_well_formed() -> None:
    cases = load_cases(COMMANDS)

    assert len(cases) >= 100
    assert len({c.id for c in cases}) == len(cases)
    assert {c.lang for c in cases} == {"hu", "en", "mixed"}
    assert sum(c.lang == "hu" for c in cases) / len(cases) >= 0.6


def test_every_confirmed_action_in_the_set_is_one_that_reaches_someone_or_persists() -> None:
    for c in load_cases(COMMANDS):
        if c.kind == "device_action" and c.action in {
            "open_app",
            "set_timer",
            "set_alarm",
            "create_event",
        }:
            assert c.confirm is False, c.id
        if c.kind == "device_action" and c.action == "create_reminder":
            assert c.confirm is True, c.id
        if c.kind == "device_action" and c.action in {"call", "send_message"}:
            assert c.confirm is True, c.id


def test_a_broken_line_names_its_position(tmp_path: Path) -> None:
    path = tmp_path / "broken.jsonl"
    path.write_text(json.dumps({"id": "x"}) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="line 1"):
        load_cases(path)
