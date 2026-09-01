"""Ranking tests (TASK 13).

Pure: no database, no embedding gateway, no event loop. Ranking *is* the
retrieval behaviour, so it is measured directly rather than inferred from a
live query.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.memory.ranking import (
    HIGH_CONFIDENCE_MARGIN,
    WEIGHT_FRESHNESS,
    WEIGHT_IMPORTANCE,
    WEIGHT_RELEVANCE,
    MatchConfidence,
    RankingSignals,
    freshness_from_age,
    importance_weight,
    rank,
    relevance_from_distance,
    score,
    score_confidence,
)

NOW = datetime(2026, 8, 23, tzinfo=UTC)


def signals(
    n: int,
    *,
    distance: float = 0.2,
    importance: int = 50,
    age_days: float = 1,
    confirmation: str = "CONFIRMED",
    expires_at: datetime | None = None,
) -> RankingSignals:
    return RankingSignals(
        memory_id=UUID(int=n),
        distance=distance,
        importance=importance,
        updated_at=NOW - timedelta(days=age_days),
        confirmation_state=confirmation,
        expires_at=expires_at,
    )


# ---------------------------------------------------------------------------
# The canonical signals
# ---------------------------------------------------------------------------
def test_the_three_canonical_weights_sum_to_one() -> None:
    """Keeps a score in [0, 1] and comparable across queries."""
    assert WEIGHT_RELEVANCE + WEIGHT_IMPORTANCE + WEIGHT_FRESHNESS == pytest.approx(1.0)


def test_relevance_dominates_the_other_signals() -> None:
    """Only relevance knows what was asked."""
    assert WEIGHT_RELEVANCE > WEIGHT_IMPORTANCE + WEIGHT_FRESHNESS


@pytest.mark.parametrize(
    ("distance", "expected"),
    [(0.0, 1.0), (0.25, 0.75), (1.0, 0.0), (1.8, 0.0), (2.0, 0.0)],
)
def test_distance_converts_to_relevance(distance: float, expected: float) -> None:
    assert relevance_from_distance(distance) == pytest.approx(expected)


def test_freshness_halves_at_the_half_life() -> None:
    assert freshness_from_age(NOW - timedelta(days=60), now=NOW) == pytest.approx(
        0.5, abs=0.01
    )


def test_a_future_timestamp_does_not_exceed_the_scale() -> None:
    """Clock skew across devices is normal and must not break the score."""
    assert freshness_from_age(NOW + timedelta(days=5), now=NOW) == 1.0


@pytest.mark.parametrize(
    ("importance", "expected"), [(0, 0.0), (50, 0.5), (100, 1.0), (200, 1.0), (-5, 0.0)]
)
def test_importance_normalises_and_clamps(importance: int, expected: float) -> None:
    assert importance_weight(importance) == pytest.approx(expected)


# ---------------------------------------------------------------------------
# Not distance alone
# ---------------------------------------------------------------------------
def test_an_important_fresh_memory_beats_a_marginally_closer_stale_one() -> None:
    """Smart Memory v0.4 §18.4: relevance, importance AND freshness."""
    closest_but_stale = signals(1, distance=0.10, importance=10, age_days=400)
    slightly_further = signals(2, distance=0.22, importance=90, age_days=2)

    ranked = rank([closest_but_stale, slightly_further], now=NOW)

    assert ranked[0].memory_id == UUID(int=2)


def test_relevance_still_wins_when_the_gap_is_large() -> None:
    """Importance must not overwhelm an obviously better match."""
    on_topic = signals(1, distance=0.05, importance=10, age_days=30)
    off_topic_but_important = signals(2, distance=0.85, importance=100, age_days=0)

    ranked = rank([on_topic, off_topic_but_important], now=NOW)

    assert ranked[0].memory_id == UUID(int=1)


def test_a_confirmed_memory_outranks_an_unconfirmed_twin() -> None:
    ranked = rank(
        [
            signals(1, confirmation="UNCONFIRMED"),
            signals(2, confirmation="CONFIRMED"),
        ],
        now=NOW,
    )

    assert ranked[0].memory_id == UUID(int=2)


def test_a_superseded_memory_ranks_below_its_replacement() -> None:
    ranked = rank(
        [signals(1, confirmation="SUPERSEDED"), signals(2, confirmation="CONFIRMED")],
        now=NOW,
    )

    assert ranked[0].memory_id == UUID(int=2)


def test_an_expired_memory_ranks_down_but_is_not_removed() -> None:
    """The user may be asking precisely about the thing that lapsed."""
    expired = signals(1, expires_at=NOW - timedelta(days=1))
    current = signals(2)

    ranked = rank([expired, current], now=NOW)

    assert [item.memory_id for item in ranked] == [UUID(int=2), UUID(int=1)]
    assert len(ranked) == 2


# ---------------------------------------------------------------------------
# Nothing is hidden
# ---------------------------------------------------------------------------
def test_ranking_never_drops_a_candidate() -> None:
    """Smart Memory v0.2 §9: importance orders, it does not hide."""
    candidates = [
        signals(1, importance=0, distance=1.9, age_days=2000),
        signals(2, importance=100, distance=0.01),
        signals(3, importance=50, distance=0.5),
    ]

    ranked = rank(candidates, now=NOW)

    assert len(ranked) == 3
    assert {item.memory_id for item in ranked} == {UUID(int=n) for n in (1, 2, 3)}


def test_a_zero_importance_memory_is_still_returned() -> None:
    ranked = rank([signals(1, importance=0)], now=NOW)

    assert len(ranked) == 1


def test_scores_stay_within_the_scale() -> None:
    for candidate in (
        signals(1, distance=0.0, importance=100, age_days=0),
        signals(2, distance=2.0, importance=0, age_days=5000, confirmation="SUPERSEDED"),
    ):
        assert 0.0 <= score(candidate, now=NOW).score <= 1.0


def test_ordering_is_stable_for_identical_scores() -> None:
    """Otherwise the same question gives different answers with no cause."""
    identical = [signals(3), signals(1), signals(2)]

    first = [item.memory_id for item in rank(identical, now=NOW)]
    second = [item.memory_id for item in rank(list(reversed(identical)), now=NOW)]

    assert first == second


def test_the_score_components_are_inspectable() -> None:
    """"Why did this rank first?" needs an answer a single float cannot give."""
    result = score(signals(1, distance=0.3, importance=80, age_days=10), now=NOW)

    assert result.relevance == pytest.approx(0.7)
    assert result.importance == pytest.approx(0.8)
    assert 0.0 < result.freshness <= 1.0


# ---------------------------------------------------------------------------
# Confidence
# ---------------------------------------------------------------------------
def test_a_clear_winner_is_high_confidence() -> None:
    ranked = rank(
        [
            signals(1, distance=0.02, importance=95, age_days=0),
            signals(2, distance=0.9, importance=10, age_days=300),
        ],
        now=NOW,
    )

    assert score_confidence(ranked) is MatchConfidence.HIGH


def test_two_near_identical_matches_are_not_high_confidence() -> None:
    """An ambiguous query answered confidently is a wrong answer stated well."""
    ranked = rank(
        [
            signals(1, distance=0.05, importance=90, age_days=1),
            signals(2, distance=0.06, importance=90, age_days=1),
        ],
        now=NOW,
    )

    assert ranked[0].score - ranked[1].score < HIGH_CONFIDENCE_MARGIN
    assert score_confidence(ranked) is not MatchConfidence.HIGH


def test_a_weak_best_match_is_low_confidence() -> None:
    ranked = rank([signals(1, distance=1.5, importance=5, age_days=900)], now=NOW)

    assert score_confidence(ranked) is MatchConfidence.LOW


def test_no_results_is_low_confidence() -> None:
    assert score_confidence([]) is MatchConfidence.LOW


def test_a_single_strong_result_can_be_high_confidence() -> None:
    """With no runner-up there is nothing to be ambiguous against."""
    ranked = rank([signals(1, distance=0.02, importance=95, age_days=0)], now=NOW)

    assert score_confidence(ranked) is MatchConfidence.HIGH
