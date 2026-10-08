"""Memory candidate detection.

Smart Memory v0.3 §13: detect a candidate, classify its type, estimate
confidence, apply the user's rules, request confirmation when needed, and only
*then* store. This module owns the first three steps. It never stores anything.

**"Candidate" here means a proposed memory extracted from conversation** — not
a retrieval candidate. The two are unrelated despite sharing a word.

Deliberately **deterministic and rule-based**, not model-driven. Three reasons:

* Smart Memory v0.4 §22 requires the engine to be deterministic where possible,
  and the same input with the same settings to behave consistently.
* Brain v0.5 §42 warns against fixing coefficients by intuition. Rules can be
  read, argued with and adjusted; a model's confidence cannot.
* A model deciding what to remember about someone is exactly the kind of
  judgement that should be inspectable. When a user asks *"why did you save
  that?"*, "these three phrases matched" is an answer; "the model was 0.8
  confident" is not.

A model-assisted detector can be added behind the same interface later. It
would still be subject to the same gates: signals raise confidence, but
confidence never overrides permission (v0.7 §36).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from app.memory.repository import MemoryCategory

# ---------------------------------------------------------------------------
# Signals
# ---------------------------------------------------------------------------


class SignalType(StrEnum):
    """Recognition signals from Smart Memory v0.7 §35.

    Multiple signals increase confidence — the spec says so explicitly, and it
    matches intuition: "don't let me forget my favourite restaurant" is far
    more clearly a memory than either phrase alone.
    """

    INTENT = "INTENT"
    """"I need to...", "don't let me forget..." """

    PREFERENCE = "PREFERENCE"
    """"my favourite...", "I prefer..." """

    COMMITMENT = "COMMITMENT"
    """"tomorrow I have...", "on Friday..." """

    PERSONAL_FACT = "PERSONAL_FACT"
    """"my passport expires...", "my doctor is..." """

    CORRECTION = "CORRECTION"
    """"actually, change that to..." — a correction of something Pulse holds."""

    EXPLICIT_REQUEST = "EXPLICIT_REQUEST"
    """"remember that..." — not inference at all, but a direct instruction."""


@dataclass(frozen=True, slots=True)
class Signal:
    """One matched recognition signal.

    ``matched_text`` is kept so a user asking *why* gets the actual phrase back
    rather than a category name. Explainability is the whole point of detecting
    deterministically.
    """

    type: SignalType
    matched_text: str
    weight: float


#: Patterns per signal. Ordered by how strongly each implies lasting intent.
#:
#: English only. Pulse ships 15 languages, and a detector that works in one of
#: them is a gap, not a feature — see the report accompanying this task.
_PATTERNS: Final[dict[SignalType, tuple[tuple[str, float], ...]]] = {
    SignalType.EXPLICIT_REQUEST: (
        (r"\bremember (?:that |this )?\b", 0.50),
        (r"\bmake a note\b", 0.45),
        (r"\bkeep in mind\b", 0.40),
        (r"\bnote (?:that|down)\b", 0.40),
    ),
    SignalType.INTENT: (
        (r"\bdon'?t let me forget\b", 0.45),
        (r"\bi need to\b", 0.30),
        (r"\bi have to\b", 0.28),
        (r"\bi should\b", 0.22),
        (r"\bi want to\b", 0.20),
        (r"\bi must\b", 0.28),
        (r"\b(?:buy|pick up|order|book)\b", 0.30),
    ),
    SignalType.PREFERENCE: (
        (r"\bmy favou?rite\b", 0.40),
        (r"\bi prefer\b", 0.35),
        (r"\bi (?:really )?(?:like|love)\b", 0.25),
        (r"\bi (?:don'?t like|hate|dislike)\b", 0.25),
        (r"\bi'?m allergic to\b", 0.40),
    ),
    SignalType.COMMITMENT: (
        (r"\btomorrow\b", 0.25),
        (r"\bnext (?:week|month|year|monday|tuesday|wednesday|thursday|friday)\b", 0.28),
        (r"\bon (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", 0.25),
        (r"\bi have (?:an? )?(?:\w+ )?(?:appointment|meeting|call|reservation)\b", 0.45),
        (r"\bi'?m meeting\b", 0.28),
        (r"\bat \d{1,2}(?::\d{2})?\s?(?:am|pm)?\b", 0.15),
    ),
    SignalType.PERSONAL_FACT: (
        (r"\bmy (?:doctor|dentist|landlord|manager|partner|wife|husband)\b", 0.35),
        (r"\bmy (?:passport|licence|license|insurance|subscription) expires\b", 0.40),
        (r"\bmy (?:address|birthday|phone number) is\b", 0.35),
        (r"\bi (?:live|work) (?:in|at)\b", 0.28),
    ),
    SignalType.CORRECTION: (
        (r"\bactually,? (?:change|make) (?:that|it)\b", 0.45),
        (r"\bno,? i meant\b", 0.40),
        (r"\bthat'?s wrong\b", 0.30),
    ),
}

#: Phrases that mark information as deliberately short-lived. Smart Memory
#: v0.5 §25: temporary knowledge must not silently become permanent.
_TEMPORARY_MARKERS: Final = (
    r"\bfor (?:today|now|tonight|this (?:morning|afternoon|evening))\b",
    r"\bjust for (?:today|now)\b",
    r"\btemporarily\b",
    r"\bthis one time\b",
)

#: Content Pulse must never propose saving on its own initiative, whatever the
#: confidence. Detecting a password and helpfully remembering it is the single
#: worst thing an assistant with memory can do.
_SENSITIVE_PATTERNS: Final[tuple[tuple[str, str], ...]] = (
    (r"\b(?:password|passcode|pin code|pin number)\b", "credential"),
    (r"\b(?:\d[ -]?){13,19}\b", "possible card number"),
    (r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b", "possible bank account"),
    (r"\b\d{3}-\d{2}-\d{4}\b", "possible national identifier"),
    (r"\b(?:api[_ -]?key|secret[_ -]?key|access[_ -]?token)\b", "credential"),
    (r"\b(?:diagnosed with|my diagnosis|prescribed)\b", "health information"),
    (r"\b(?:seed phrase|recovery phrase|private key)\b", "credential"),
)

#: Category inference. First match wins, so order matters: more specific
#: phrasings sit above general ones.
_CATEGORY_HINTS: Final[tuple[tuple[str, MemoryCategory], ...]] = (
    (r"\b(?:allergic|doctor|dentist|medication|symptom)\b", MemoryCategory.HEALTH),
    (r"\b(?:meeting|deadline|project|client|standup|colleague)\b", MemoryCategory.WORK),
    (r"\b(?:buy|shop|grocer|shopping list|pick up)\b", MemoryCategory.TASK),
    (r"\b(?:appointment|remind|don'?t forget|need to)\b", MemoryCategory.TASK),
    (r"\b(?:favou?rite|prefer|i like|i love|i hate)\b", MemoryCategory.PREFERENCE),
    (
        r"\b(?:wife|husband|partner|mother|father|friend|brother|sister)\b",
        MemoryCategory.RELATIONSHIP,
    ),
    (r"\b(?:live in|address|restaurant|cafe|city|street)\b", MemoryCategory.LOCATION),
    (r"\bmy (?:passport|birthday|licence|license)\b", MemoryCategory.PERSONAL),
)

#: Confidence bands (v0.7 §36). Starting points, not calibrated values --
#: Brain v0.5 §42 asks for evaluation data, which does not exist yet.
HIGH_CONFIDENCE: Final = 0.70
MEDIUM_CONFIDENCE: Final = 0.40

MAX_TITLE_LENGTH: Final = 200
MIN_CANDIDATE_LENGTH: Final = 8


class CandidateConfidence(StrEnum):
    """v0.7 §36.

    HIGH may be stored automatically *if the user's settings allow*.
    MEDIUM asks for confirmation. LOW is ignored rather than guessed at.
    """

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class CandidateDisposition(StrEnum):
    """What should happen to a candidate, before user settings are applied."""

    PROPOSE_AUTOMATIC = "PROPOSE_AUTOMATIC"
    """Eligible for automatic saving, if settings and permission allow."""

    ASK_CONFIRMATION = "ASK_CONFIRMATION"
    IGNORE = "IGNORE"
    """Too weak to act on. v0.5 §23: if uncertain, ask -- or say nothing."""


@dataclass(frozen=True, slots=True)
class MemoryCandidate:
    """A proposed memory. **Not a stored memory.**

    Nothing in this module writes one to the database. A candidate becomes a
    memory only through an explicit acceptance path, and that path re-derives
    the candidate server-side rather than trusting a client's word for it.
    """

    title: str
    category: MemoryCategory
    confidence: CandidateConfidence
    score: float
    disposition: CandidateDisposition
    signals: tuple[Signal, ...]
    source_text: str
    is_temporary: bool = False
    is_sensitive: bool = False
    sensitivity_reason: str | None = None
    suggested_importance: int = 50
    duplicate_of: str | None = field(default=None)

    @property
    def reason(self) -> str:
        """Why this was proposed, in the user's terms.

        Built from the phrases that actually matched, so the explanation is the
        evidence rather than a restatement of the conclusion.
        """
        if not self.signals:
            return "No recognisable signal."
        phrases = ", ".join(f"'{signal.matched_text}'" for signal in self.signals[:3])
        return f"Pulse noticed {phrases} in what you said."


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def find_signals(text: str) -> tuple[Signal, ...]:
    """Match recognition signals.

    At most one match per signal type: three ways of saying "I need to" is one
    intent, not three, and counting them separately would inflate confidence
    for verbose phrasing rather than for clear phrasing.

    Within a type the **strongest** match wins, not the first one found.
    Taking the first meant a weak pattern could shadow a strong one purely
    because it appeared earlier in the list -- "tomorrow" (weak) hiding "I have
    an appointment" (strong) turned an obvious commitment into a candidate that
    scored too low to act on.
    """
    lowered = text.lower()
    found: list[Signal] = []

    for signal_type, patterns in _PATTERNS.items():
        best: Signal | None = None
        for pattern, weight in patterns:
            match = re.search(pattern, lowered)
            if match and (best is None or weight > best.weight):
                best = Signal(
                    type=signal_type,
                    matched_text=match.group(0).strip(),
                    weight=weight,
                )
        if best is not None:
            found.append(best)

    return tuple(found)


def screen_sensitive(text: str) -> tuple[bool, str | None]:
    """Detect content Pulse must never propose saving on its own.

    Returns the *category* of concern, never the matched text — echoing a
    detected card number back into a candidate object would defeat the purpose
    of screening for it.
    """
    lowered = text.lower()
    for pattern, reason in _SENSITIVE_PATTERNS:
        if re.search(pattern, lowered, flags=re.IGNORECASE):
            return True, reason
    return False, None


def is_temporary(text: str) -> bool:
    """Whether the text marks itself as short-lived (v0.5 §25)."""
    lowered = text.lower()
    return any(re.search(pattern, lowered) for pattern in _TEMPORARY_MARKERS)


def classify_category(text: str) -> MemoryCategory:
    """Infer a category. Falls back to OTHER rather than guessing."""
    lowered = text.lower()
    for pattern, category in _CATEGORY_HINTS:
        if re.search(pattern, lowered):
            return category
    return MemoryCategory.OTHER


def score_signals(signals: tuple[Signal, ...]) -> float:
    """Combine signal weights into [0, 1].

    Combined with diminishing returns rather than summed. Summing lets a
    chatty sentence with four weak signals outrank a clear one with a single
    strong signal, which is backwards: an explicit "remember that" should beat
    an accumulation of hedges.
    """
    remaining = 1.0
    for signal in signals:
        remaining *= 1.0 - min(0.95, max(0.0, signal.weight))
    return round(1.0 - remaining, 4)


def band(score: float) -> CandidateConfidence:
    if score >= HIGH_CONFIDENCE:
        return CandidateConfidence.HIGH
    if score >= MEDIUM_CONFIDENCE:
        return CandidateConfidence.MEDIUM
    return CandidateConfidence.LOW


def detect(text: str) -> MemoryCandidate | None:
    """Extract a candidate from one piece of conversation, or nothing.

    Returning ``None`` is the common and correct outcome. Pulse should not try
    to remember everything (v0.5 §23), and silence is the product's default
    (Constitution R3).
    """
    cleaned = text.strip()
    if len(cleaned) < MIN_CANDIDATE_LENGTH:
        return None

    signals = find_signals(cleaned)
    if not signals:
        return None

    score = score_signals(signals)
    confidence = band(score)
    sensitive, reason = screen_sensitive(cleaned)
    temporary = is_temporary(cleaned)

    disposition = _disposition(confidence, sensitive=sensitive, temporary=temporary)

    return MemoryCandidate(
        title=_summarise(cleaned),
        category=classify_category(cleaned),
        confidence=confidence,
        score=score,
        disposition=disposition,
        signals=signals,
        source_text=cleaned,
        is_temporary=temporary,
        is_sensitive=sensitive,
        sensitivity_reason=reason,
        suggested_importance=_importance(signals, confidence),
    )


def _disposition(
    confidence: CandidateConfidence, *, sensitive: bool, temporary: bool
) -> CandidateDisposition:
    """Decide what should happen, before user settings narrow it further.

    Two overrides sit above confidence:

    **Sensitive content is never proposed for automatic saving**, however
    confident the detector is. A high-confidence detection of a password is a
    reason to be more careful, not less.

    **Temporary information is never automatic** (v0.5 §25). "Buy milk for
    tonight" is not a lasting fact about someone, and quietly promoting it to
    permanent memory is how a memory system fills with noise.
    """
    if confidence is CandidateConfidence.LOW:
        return CandidateDisposition.IGNORE
    if sensitive or temporary:
        return CandidateDisposition.ASK_CONFIRMATION
    if confidence is CandidateConfidence.HIGH:
        return CandidateDisposition.PROPOSE_AUTOMATIC
    return CandidateDisposition.ASK_CONFIRMATION


def _importance(signals: tuple[Signal, ...], confidence: CandidateConfidence) -> int:
    """Suggest an importance. The user's own settings may override it later."""
    base = 50
    if confidence is CandidateConfidence.HIGH:
        base += 15
    if any(signal.type is SignalType.EXPLICIT_REQUEST for signal in signals):
        base += 15
    if any(signal.type is SignalType.PERSONAL_FACT for signal in signals):
        base += 10
    return max(0, min(100, base))


def _summarise(text: str) -> str:
    """Turn the source into a title.

    First sentence, trimmed. Deliberately not a paraphrase: a rewritten title
    could assert something the user did not say, and a memory that misquotes
    its owner is worse than none.
    """
    first = re.split(r"(?<=[.!?])\s", text.strip())[0].strip()
    title = first or text.strip()
    if len(title) > MAX_TITLE_LENGTH:
        title = title[: MAX_TITLE_LENGTH - 1].rstrip() + "…"
    return title


__all__ = [
    "HIGH_CONFIDENCE",
    "MEDIUM_CONFIDENCE",
    "MIN_CANDIDATE_LENGTH",
    "CandidateConfidence",
    "CandidateDisposition",
    "MemoryCandidate",
    "Signal",
    "SignalType",
    "band",
    "classify_category",
    "detect",
    "find_signals",
    "is_temporary",
    "score_signals",
    "screen_sensitive",
]
