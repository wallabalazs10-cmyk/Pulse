"""Memory candidate lifecycle.

Smart Memory v0.3 §13's pipeline, from detection to the point where a memory
would be stored:

    detect → classify → estimate confidence → apply the user's rules
           → request confirmation when needed → [store]

Detection and classification live in ``detection.py``. This module owns the
gates that sit between a proposal and a stored memory, and it is where the
central rule of TASK 14 is enforced:

> **A candidate is never stored without authorization.**

"Authorization" means one of exactly two things:

* the user explicitly accepted the candidate, or
* the candidate is HIGH confidence, its category is enabled, automatic saving
  is switched on, and the content is neither sensitive nor temporary.

Everything else results in a proposal the user can review — or in nothing at
all. Smart Memory v0.7 §36 is unambiguous: **confidence never overrides the
user's permission settings.**

**Acceptance re-derives rather than trusts.** A client accepting a candidate
sends back the original text, and detection runs again server-side. Without
that, a client could post an arbitrary memory labelled ``AUTOMATIC`` and Pulse
would tell the user it noticed something it never noticed — making
``explain()`` a lie.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from app.common.config import Settings
from app.common.database import AuthenticatedSession
from app.memory.detection import (
    CandidateConfidence,
    CandidateDisposition,
    MemoryCandidate,
    detect,
)
from app.memory.errors import MemoryPermissionError
from app.memory.repository import (
    ConfirmationState,
    Memory,
    MemoryCategory,
    MemoryConfidence,
    MemoryRepository,
    MemorySource,
)
from app.permissions.capabilities import Capability
from app.permissions.service import PermissionCenter

#: Title similarity above which a candidate is treated as a duplicate.
#: Deliberately high: merging two memories that merely rhyme is worse than
#: keeping one near-duplicate, because the user loses information they gave.
DUPLICATE_SIMILARITY: float = 0.85

#: How many recent memories a duplicate check compares against. Bounded so
#: detection stays cheap on every turn; TASK 13's semantic search would cover
#: the long tail, but calling it here would put an embedding request on the
#: conversation path.
DUPLICATE_SCAN_LIMIT: int = 200


class SaveMode(StrEnum):
    """Smart Memory v0.1 §4. The user's default handling of detections.

    **There is no column for this** — see the schema conflict reported with
    TASK 14. ``ASK`` is used as the effective default, which is both the
    canonical middle option and the safe one: v0.5 §23 says that where the
    answer is uncertain, Pulse should ask rather than assume.
    """

    MANUAL_ONLY = "MANUAL_ONLY"
    """Detection still runs, but nothing is ever proposed for saving."""

    ASK = "ASK"
    AUTOMATIC = "AUTOMATIC"
    """Automatic for enabled categories only, never for sensitive content."""


class CandidateOutcome(StrEnum):
    """What the pipeline decided, after every gate."""

    DISCARDED = "DISCARDED"
    """Below the confidence floor, or nothing detected."""

    BLOCKED_NO_PERMISSION = "BLOCKED_NO_PERMISSION"
    BLOCKED_CATEGORY_DISABLED = "BLOCKED_CATEGORY_DISABLED"
    BLOCKED_DUPLICATE = "BLOCKED_DUPLICATE"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    """A proposal the user may accept, edit or reject."""

    ELIGIBLE_AUTOMATIC = "ELIGIBLE_AUTOMATIC"
    """Would be saved automatically if automatic saving is enabled."""


@dataclass(frozen=True, slots=True)
class CandidateReview:
    """A candidate plus the decision made about it.

    Returned whether or not anything can be saved, because the outcome is
    itself the useful information — "Pulse noticed this but your settings say
    ask first" is a better answer than silence.
    """

    candidate: MemoryCandidate
    outcome: CandidateOutcome
    duplicate_of: UUID | None = None
    explanation: str = ""

    @property
    def stored(self) -> bool:
        """Always false. Nothing in TASK 14 stores a memory by itself."""
        return False


class CandidateDetector:
    """Runs the detection pipeline for one authenticated caller."""

    __slots__ = ("_permissions", "_repository", "_session", "_settings")

    def __init__(self, session: AuthenticatedSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._repository = MemoryRepository(session)
        self._permissions = PermissionCenter(session)

    # ------------------------------------------------------------------
    @property
    def save_mode(self) -> SaveMode:
        """The effective save mode.

        Derived from the feature flag rather than a user setting, because no
        column exists to hold one. ``FEATURE_AUTO_MEMORY`` ships **false** by
        canonical decision, so the effective default is ASK.
        """
        return (
            SaveMode.AUTOMATIC
            if self._settings.feature_auto_memory
            else SaveMode.ASK
        )

    async def review(self, text: str) -> CandidateReview | None:
        """Detect a candidate and decide what may happen to it.

        Returns ``None`` when nothing was detected — the common case, and the
        right one. Pulse should not try to remember everything (v0.5 §23), and
        silence is the default (Constitution R3).

        **This method never writes a memory.** It reads existing memories only
        to detect duplicates.
        """
        candidate = detect(text)
        if candidate is None:
            return None

        if candidate.disposition is CandidateDisposition.IGNORE:
            return CandidateReview(
                candidate=candidate,
                outcome=CandidateOutcome.DISCARDED,
                explanation="Not clearly something worth remembering.",
            )

        # Permission first. A capability the user has not granted must stop the
        # pipeline before Pulse reads their existing memories to compare
        # against -- checking for duplicates would itself be a memory read.
        if not (await self._permissions.check(Capability.LONG_TERM_MEMORY)).allowed:
            return CandidateReview(
                candidate=candidate,
                outcome=CandidateOutcome.BLOCKED_NO_PERMISSION,
                explanation="Long-term memory is turned off.",
            )

        if not self._category_enabled(candidate.category):
            # v0.3 §14: automatic detection must always respect user-selected
            # categories.
            return CandidateReview(
                candidate=candidate,
                outcome=CandidateOutcome.BLOCKED_CATEGORY_DISABLED,
                explanation=f"The {candidate.category.value} category is disabled.",
            )

        duplicate = await self._find_duplicate(candidate)
        if duplicate is not None:
            return CandidateReview(
                candidate=candidate,
                outcome=CandidateOutcome.BLOCKED_DUPLICATE,
                duplicate_of=duplicate.id,
                explanation="Pulse already remembers something very similar.",
            )

        if (
            candidate.disposition is CandidateDisposition.PROPOSE_AUTOMATIC
            and self.save_mode is SaveMode.AUTOMATIC
        ):
            return CandidateReview(
                candidate=candidate,
                outcome=CandidateOutcome.ELIGIBLE_AUTOMATIC,
                explanation=candidate.reason,
            )

        if self.save_mode is SaveMode.MANUAL_ONLY:
            return CandidateReview(
                candidate=candidate,
                outcome=CandidateOutcome.DISCARDED,
                explanation="Automatic detection is off; save it yourself if you like.",
            )

        return CandidateReview(
            candidate=candidate,
            outcome=CandidateOutcome.AWAITING_CONFIRMATION,
            explanation=candidate.reason,
        )

    # ------------------------------------------------------------------
    async def accept(
        self,
        source_text: str,
        *,
        title: str | None = None,
        category: MemoryCategory | None = None,
        importance: int | None = None,
    ) -> Memory:
        """Store a candidate the user accepted.

        ``source_text`` is the original utterance, and detection runs again on
        it here. A client cannot hand over an arbitrary memory and have it
        labelled ``AUTOMATIC``: the source attribution has to be earned by the
        text actually producing a candidate.

        ``title``, ``category`` and ``importance`` allow the user to edit the
        proposal before accepting -- v0.7 §37 requires approve, **edit** or
        reject.
        """
        await self._require_permission()

        candidate = detect(source_text)
        if candidate is None:
            raise ValueError("That text does not produce a memory candidate.")

        chosen_category = category or candidate.category
        if not self._category_enabled(chosen_category):
            raise MemoryPermissionError(
                None, f"The {chosen_category.value} category is disabled."
            )

        # Accepted by the user, so it is confirmed -- but the *source* stays
        # AUTOMATIC, because Pulse proposed it. Recording it as EXPLICIT would
        # erase the fact that Pulse suggested it, which is exactly what
        # `explain` exists to tell the user.
        return await self._repository.create(
            category=chosen_category,
            title=title or candidate.title,
            summary=candidate.source_text if title else None,
            source_type=MemorySource.AUTOMATIC,
            importance=(
                importance if importance is not None else candidate.suggested_importance
            ),
            confidence=_map_confidence(candidate.confidence),
            confirmation_state=ConfirmationState.CONFIRMED,
        )

    # ------------------------------------------------------------------
    def _category_enabled(self, category: MemoryCategory) -> bool:
        """Whether automatic detection may act on this category.

        **There is no per-category setting column**, so every category is
        currently enabled. Reported as a schema conflict rather than worked
        around; the method exists so the gate has one place to live when the
        column arrives.
        """
        del category
        return True

    async def _find_duplicate(self, candidate: MemoryCandidate) -> Memory | None:
        """Find an existing memory that already says this.

        Title similarity, not vector similarity. Deliberate: embedding on every
        conversational turn would put a provider call on the latency path and
        make detection fail whenever the provider is down. A near-identical
        title is the case that actually matters -- the same fact said twice.
        """
        existing = await self._repository.list_memories(
            category=candidate.category, include_deleted=False, limit=DUPLICATE_SCAN_LIMIT
        )
        normalised = _normalise(candidate.title)

        for memory in existing:
            if not memory.title:
                continue
            ratio = difflib.SequenceMatcher(
                None, normalised, _normalise(memory.title)
            ).ratio()
            if ratio >= DUPLICATE_SIMILARITY:
                return memory
        return None

    async def _require_permission(self) -> None:
        decision = await self._permissions.check(Capability.LONG_TERM_MEMORY)
        if not decision.allowed:
            raise MemoryPermissionError(
                decision.reason, "Long-term memory is turned off."
            )


def _map_confidence(confidence: CandidateConfidence) -> MemoryConfidence:
    return {
        CandidateConfidence.HIGH: MemoryConfidence.HIGH,
        CandidateConfidence.MEDIUM: MemoryConfidence.MEDIUM,
        CandidateConfidence.LOW: MemoryConfidence.LOW,
    }[confidence]


def _normalise(text: str) -> str:
    return " ".join(text.lower().split())


__all__ = [
    "DUPLICATE_SIMILARITY",
    "CandidateDetector",
    "CandidateOutcome",
    "CandidateReview",
    "SaveMode",
]
