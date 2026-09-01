"""Memory candidate detection tests (TASK 14).

Pure: no database, no model, no event loop. Detection is deterministic by
design (Smart Memory v0.4 §22), which is what makes it testable this way — and
what makes "why did you save that?" answerable.

**"Candidate" here means a proposed memory extracted from conversation**, not a
TASK 13 retrieval candidate.
"""

from __future__ import annotations

import pytest

from app.memory.detection import (
    HIGH_CONFIDENCE,
    MEDIUM_CONFIDENCE,
    CandidateConfidence,
    CandidateDisposition,
    SignalType,
    band,
    classify_category,
    detect,
    find_signals,
    is_temporary,
    score_signals,
    screen_sensitive,
)
from app.memory.repository import MemoryCategory


# ---------------------------------------------------------------------------
# Nothing is detected from ordinary conversation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "ok",
        "haha yeah that was funny",
        "The weather is nice today.",
        "What time is it?",
        "Thanks!",
        "   ",
    ],
)
def test_casual_conversation_produces_no_candidate(text: str) -> None:
    """Silence is the default. Pulse should not try to remember everything."""
    assert detect(text) is None


def test_very_short_text_is_ignored() -> None:
    assert detect("buy") is None


# ---------------------------------------------------------------------------
# Recognition signals (v0.7 §35)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Remember that I like tea.", SignalType.EXPLICIT_REQUEST),
        ("I need to call the dentist.", SignalType.INTENT),
        ("My favourite film is Stalker.", SignalType.PREFERENCE),
        ("Tomorrow I have a meeting.", SignalType.COMMITMENT),
        ("My passport expires in June.", SignalType.PERSONAL_FACT),
        ("Actually, change that to Friday.", SignalType.CORRECTION),
    ],
)
def test_each_signal_type_is_recognised(text: str, expected: SignalType) -> None:
    assert expected in {signal.type for signal in find_signals(text)}


def test_multiple_signals_increase_confidence() -> None:
    """v0.7 §35 states this explicitly."""
    single = detect("I need to buy a gift.")
    multiple = detect("Remember that my favourite restaurant is Kéhli.")

    assert single is not None and multiple is not None
    assert multiple.score > single.score


def test_the_strongest_match_within_a_type_wins() -> None:
    """A weak pattern must not shadow a strong one by appearing first.

    "tomorrow" is a weak commitment signal and "I have an appointment" a strong
    one. Taking whichever matched first turned an obvious commitment into
    something too weak to act on.
    """
    signals = find_signals("Tomorrow I have a dentist appointment at 3pm.")
    commitment = next(s for s in signals if s.type is SignalType.COMMITMENT)

    assert commitment.weight >= 0.45
    assert "appointment" in commitment.matched_text


def test_a_descriptor_does_not_break_appointment_matching() -> None:
    """"a dentist appointment", not just "an appointment"."""
    assert find_signals("I have a dentist appointment tomorrow.")


def test_one_signal_per_type_regardless_of_phrasing() -> None:
    """Verbosity must not inflate confidence."""
    signals = find_signals("I need to and I have to and I should do this.")

    assert len([s for s in signals if s.type is SignalType.INTENT]) == 1


# ---------------------------------------------------------------------------
# Scoring and bands
# ---------------------------------------------------------------------------
def test_scoring_has_diminishing_returns() -> None:
    """Otherwise four hedges outrank one clear instruction."""
    from app.memory.detection import Signal

    weak = tuple(Signal(SignalType.INTENT, "x", 0.2) for _ in range(4))
    strong = (Signal(SignalType.EXPLICIT_REQUEST, "remember that", 0.5),)

    assert score_signals(weak) < 0.8
    assert 0.0 <= score_signals(weak) <= 1.0
    assert score_signals(strong) == pytest.approx(0.5)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.95, CandidateConfidence.HIGH),
        (HIGH_CONFIDENCE, CandidateConfidence.HIGH),
        (0.5, CandidateConfidence.MEDIUM),
        (MEDIUM_CONFIDENCE, CandidateConfidence.MEDIUM),
        (0.1, CandidateConfidence.LOW),
    ],
)
def test_confidence_bands(value: float, expected: CandidateConfidence) -> None:
    assert band(value) is expected


def test_low_confidence_is_ignored_not_guessed_at() -> None:
    """v0.7 §36: low confidence ignores or clarifies -- it never assumes."""
    candidate = detect("I should probably do something at some point.")

    if candidate is not None and candidate.confidence is CandidateConfidence.LOW:
        assert candidate.disposition is CandidateDisposition.IGNORE


# ---------------------------------------------------------------------------
# Sensitive content
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "Remember that my password is hunter2.",
        "Remember my card number 4111 1111 1111 1111.",
        "Remember my api_key is abcd1234efgh.",
        "Remember I was diagnosed with something.",
        "Remember my recovery phrase.",
    ],
)
def test_sensitive_content_is_never_proposed_automatically(text: str) -> None:
    """The single worst thing a memory system can do is helpfully store a secret.

    A high-confidence detection of a password is a reason to be *more* careful,
    not less, so sensitivity overrides confidence entirely.
    """
    candidate = detect(text)

    assert candidate is not None
    assert candidate.is_sensitive is True
    assert candidate.disposition is not CandidateDisposition.PROPOSE_AUTOMATIC


def test_the_sensitivity_reason_does_not_echo_the_secret() -> None:
    """Reporting the matched text would defeat the point of screening for it."""
    candidate = detect("Remember my card number 4111 1111 1111 1111.")

    assert candidate is not None
    assert candidate.sensitivity_reason is not None
    assert "4111" not in candidate.sensitivity_reason


def test_ordinary_content_is_not_flagged_sensitive() -> None:
    flagged, _ = screen_sensitive("Remember that I like green tea.")

    assert flagged is False


# ---------------------------------------------------------------------------
# Temporary versus permanent (v0.5 §25)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "I need to buy milk for tonight.",
        "Remember this just for today.",
        "Book a table for this evening.",
    ],
)
def test_temporary_markers_are_recognised(text: str) -> None:
    assert is_temporary(text) is True


def test_temporary_information_is_never_automatic() -> None:
    """"Buy milk for tonight" is not a lasting fact about someone."""
    candidate = detect("Remember to buy milk for tonight.")

    assert candidate is not None
    assert candidate.is_temporary is True
    assert candidate.disposition is not CandidateDisposition.PROPOSE_AUTOMATIC


def test_lasting_statements_are_not_marked_temporary() -> None:
    candidate = detect("Remember that my favourite restaurant is Kéhli.")

    assert candidate is not None
    assert candidate.is_temporary is False


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I'm allergic to penicillin.", MemoryCategory.HEALTH),
        ("I have a meeting with the client on Friday.", MemoryCategory.WORK),
        ("My favourite colour is green.", MemoryCategory.PREFERENCE),
        ("I need to buy bread.", MemoryCategory.TASK),
        ("My wife's name is Anna.", MemoryCategory.RELATIONSHIP),
    ],
)
def test_categories_are_inferred(text: str, expected: MemoryCategory) -> None:
    assert classify_category(text) is expected


def test_an_unclassifiable_statement_falls_back_to_other() -> None:
    """Better a vague category than a confident wrong one."""
    assert classify_category("Remember the thing about the thing.") is MemoryCategory.OTHER


# ---------------------------------------------------------------------------
# Explainability
# ---------------------------------------------------------------------------
def test_a_candidate_explains_itself_with_the_matched_phrase() -> None:
    """"These phrases matched" is an answer; "the model was confident" is not."""
    candidate = detect("Remember that my favourite restaurant is Kéhli.")

    assert candidate is not None
    assert "noticed" in candidate.reason.lower()
    assert any(
        signal.matched_text in candidate.reason for signal in candidate.signals[:3]
    )


def test_the_title_quotes_rather_than_paraphrases() -> None:
    """A rewritten title could assert something the user never said."""
    text = "Remember that my favourite restaurant is Kéhli."
    candidate = detect(text)

    assert candidate is not None
    assert candidate.title in text


def test_a_long_utterance_is_truncated_not_rewritten() -> None:
    candidate = detect("Remember that " + "a" * 400)

    assert candidate is not None
    assert len(candidate.title) <= 200


def test_the_source_text_is_preserved() -> None:
    """Acceptance re-derives from this, so it must survive intact."""
    text = "Remember that I prefer aisle seats."
    candidate = detect(text)

    assert candidate is not None
    assert candidate.source_text == text


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------
def test_detection_is_deterministic() -> None:
    """v0.4 §22: the same input and settings behave consistently."""
    text = "Remember that my dentist is Dr Kovács."

    first, second = detect(text), detect(text)

    assert first is not None and second is not None
    assert first.title == second.title
    assert first.score == second.score
    assert first.category is second.category
    assert first.disposition is second.disposition


def test_nothing_in_detection_stores_anything() -> None:
    """Structural guard: the module must have no database surface."""
    import inspect

    from app.memory import detection

    source = inspect.getsource(detection)
    for forbidden in ("session", "execute(", "insert into", "AuthenticatedSession"):
        assert forbidden not in source, f"detection references {forbidden}"
