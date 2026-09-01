"""Relevance ranking.

Smart Memory v0.4 §18.4: rank by **relevance, importance and freshness** — not
by vector distance alone. A memory that is textually closest is not
automatically the one the user meant; an important, recent memory that is
slightly less similar usually is.

Smart Memory v0.2 §9 adds a constraint that shapes the whole design:

> *Importance influences retrieval order but never hides lower ranked memories.*

So importance is a **weight, never a filter**. There is no importance cutoff and
no score threshold that silently drops candidates — a low-scoring memory ranks
last, it does not disappear. Dropping it is how a system starts looking like it
forgot something it plainly has.

Deliberately pure and synchronous: no database, no embedding gateway, no event
loop. The ranking *is* the retrieval behaviour, so it must be measurable on its
own rather than only observable through a live query.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final
from uuid import UUID

#: Weights for the three canonical signals. They sum to 1 so a score stays in
#: [0, 1] and stays comparable across queries.
#:
#: Relevance dominates because it is the only signal that knows what was asked.
#: Importance and freshness are tie-breakers among things that are all roughly
#: on topic -- which is exactly the situation where "the recent, important one"
#: is the right answer.
#:
#: These are a starting point, not a result. Brain v0.5 §42 asks for
#: coefficients calibrated from evaluation data rather than fixed by intuition,
#: and no such data exists yet.
WEIGHT_RELEVANCE: Final = 0.60
WEIGHT_IMPORTANCE: Final = 0.20
WEIGHT_FRESHNESS: Final = 0.20

#: Days after which freshness has decayed by half. Long, because a preference
#: stated eight weeks ago is usually still true -- unlike a task from last
#: Tuesday.
FRESHNESS_HALF_LIFE_DAYS: Final = 60.0

#: A memory the user confirmed outranks one Pulse guessed at, all else equal.
CONFIRMED_BOOST: Final = 0.05
SUPERSEDED_PENALTY: Final = 0.15

#: Confidence bands. Deliberately paired with a *margin* rule below rather than
#: used alone -- see `score_confidence`.
HIGH_CONFIDENCE_SCORE: Final = 0.62
MEDIUM_CONFIDENCE_SCORE: Final = 0.42

#: How far the best result must lead the runner-up to be called high
#: confidence. Two near-identical scores mean the query was ambiguous, however
#: high they both are.
HIGH_CONFIDENCE_MARGIN: Final = 0.08


class MatchConfidence(StrEnum):
    """Smart Memory v0.4 §19.

    HIGH may be answered directly; MEDIUM should carry a brief clarification;
    LOW should offer alternatives rather than assert.
    """

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclass(frozen=True, slots=True)
class RankingSignals:
    """Everything ranking needs about one candidate.

    A plain value object rather than a database row, so ranking can be tested
    and measured without a database.
    """

    memory_id: UUID
    distance: float
    """Cosine distance from pgvector, in [0, 2]."""

    importance: int
    updated_at: datetime
    confirmation_state: str
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ScoredMemory:
    """A candidate with its score broken out.

    The components are kept rather than collapsed into one number: when a
    retrieval looks wrong, "why did this rank first?" needs an answer, and
    a single float cannot give one.
    """

    memory_id: UUID
    score: float
    relevance: float
    importance: float
    freshness: float
    distance: float

    def __repr__(self) -> str:
        return (
            f"ScoredMemory({self.memory_id}, score={self.score:.3f}, "
            f"rel={self.relevance:.3f}, imp={self.importance:.2f}, "
            f"fresh={self.freshness:.3f})"
        )


def relevance_from_distance(distance: float) -> float:
    """Convert cosine distance to a relevance in [0, 1].

    pgvector's cosine distance is ``1 - cosine_similarity``, so it spans [0, 2]
    and only reaches 2 for vectors pointing opposite ways. Clamping rather than
    rescaling keeps the common range meaningful: everything genuinely on topic
    lands in [0, 1], and near-opposite vectors all score 0 rather than
    compressing the useful part of the scale.
    """
    return max(0.0, min(1.0, 1.0 - distance))


def freshness_from_age(updated_at: datetime, *, now: datetime | None = None) -> float:
    """Exponential decay on age, in [0, 1].

    Exponential rather than linear because relevance of age is not uniform: the
    difference between yesterday and last week matters far more than between
    one year and two.

    A future timestamp scores 1 rather than overflowing -- clock skew across
    devices is normal and must not produce a score above the scale.
    """
    reference = now or datetime.now(tz=UTC)
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=UTC)
    age_days = (reference - updated_at).total_seconds() / 86_400
    if age_days <= 0:
        return 1.0
    return math.exp(-age_days / FRESHNESS_HALF_LIFE_DAYS * math.log(2))


def importance_weight(importance: int) -> float:
    """Normalise the stored 0-100 importance into [0, 1]."""
    return max(0.0, min(100.0, float(importance))) / 100.0


def score(signals: RankingSignals, *, now: datetime | None = None) -> ScoredMemory:
    """Score one candidate on the three canonical signals."""
    reference = now or datetime.now(tz=UTC)

    relevance = relevance_from_distance(signals.distance)
    importance = importance_weight(signals.importance)
    freshness = freshness_from_age(signals.updated_at, now=reference)

    value = (
        WEIGHT_RELEVANCE * relevance
        + WEIGHT_IMPORTANCE * importance
        + WEIGHT_FRESHNESS * freshness
    )

    if signals.confirmation_state == "CONFIRMED":
        value += CONFIRMED_BOOST
    elif signals.confirmation_state == "SUPERSEDED":
        # Newer information replaced this. It stays retrievable -- the user may
        # still be asking about it -- but it must not outrank its replacement.
        value -= SUPERSEDED_PENALTY

    expires_at = signals.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= reference:
            # Expired memories are not hidden, for the same reason low
            # importance is not: the user may be asking precisely about the
            # thing that lapsed. They simply rank below anything current.
            value *= 0.5

    return ScoredMemory(
        memory_id=signals.memory_id,
        score=max(0.0, min(1.0, value)),
        relevance=relevance,
        importance=importance,
        freshness=freshness,
        distance=signals.distance,
    )


def rank(
    candidates: list[RankingSignals], *, now: datetime | None = None
) -> list[ScoredMemory]:
    """Score and order candidates, best first.

    **Nothing is dropped.** Smart Memory v0.2 §9 requires that importance
    influence order without hiding lower-ranked memories, and the same reasoning
    applies to every other signal. Truncation is the caller's decision, made
    explicit by passing a limit -- not something ranking does quietly.

    Ties break on memory id so the order is stable across calls. Unstable
    ordering makes "Pulse gave a different answer to the same question" a real
    complaint with no reproducible cause.
    """
    reference = now or datetime.now(tz=UTC)
    scored = [score(candidate, now=reference) for candidate in candidates]
    return sorted(scored, key=lambda item: (-item.score, str(item.memory_id)))


def score_confidence(ranked: list[ScoredMemory]) -> MatchConfidence:
    """Confidence in the top result (Smart Memory v0.4 §19).

    Two rules, and the second is the one that matters:

    * the best score must clear a band, and
    * it must **lead the runner-up by a margin**.

    A high score with a near-identical second place means the query was
    ambiguous, not that the answer is certain. Reporting that as HIGH is how an
    assistant confidently answers the wrong question -- so it is capped at
    MEDIUM, which asks a clarifying question instead.
    """
    if not ranked:
        return MatchConfidence.LOW

    best = ranked[0].score
    margin = best - ranked[1].score if len(ranked) > 1 else 1.0

    if best >= HIGH_CONFIDENCE_SCORE and margin >= HIGH_CONFIDENCE_MARGIN:
        return MatchConfidence.HIGH
    if best >= MEDIUM_CONFIDENCE_SCORE:
        return MatchConfidence.MEDIUM
    return MatchConfidence.LOW


__all__ = [
    "CONFIRMED_BOOST",
    "FRESHNESS_HALF_LIFE_DAYS",
    "HIGH_CONFIDENCE_MARGIN",
    "HIGH_CONFIDENCE_SCORE",
    "MEDIUM_CONFIDENCE_SCORE",
    "SUPERSEDED_PENALTY",
    "WEIGHT_FRESHNESS",
    "WEIGHT_IMPORTANCE",
    "WEIGHT_RELEVANCE",
    "MatchConfidence",
    "RankingSignals",
    "ScoredMemory",
    "freshness_from_age",
    "importance_weight",
    "rank",
    "relevance_from_distance",
    "score",
    "score_confidence",
]
