"""Model-backed intent extraction.

The adapter between the Brain's :class:`IntentExtractor` port and the Model
Gateway, and the sibling of :mod:`app.conversation.generation`. It lives here
rather than in ``app.brain`` for the same reason that one does: ``app.brain``
imports nothing from ``app.model_gateway``, so the Brain never learns which
provider is behind its understanding.

Two rules shape this module.

**Master §7 -- model output is never authorization.** Nothing here proposes a
permission, a capability or a risk level. Those are the routing table's to
decide, and the orchestrator applies them through
:meth:`Intent.with_server_authority` after this returns. The only fields this
module fills are ``goal``, ``request_types`` and ``confidence``.

**A failed understanding must not fail the turn.** Every error path -- provider
unavailable, circuit open, malformed JSON, an unrecognised value -- falls back
to the same conservative intent the Brain used before an extractor existed.
Pulse answering a classified-as-conversation message is a small loss; Pulse
refusing to answer because classification failed is a large one.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from app.brain.intent import Confidence, ExecutionContext, Intent, RequestType
from app.model_gateway.contracts import Message, ModelRequest
from app.model_gateway.errors import ModelUnavailableError
from app.model_gateway.gateway import ModelGateway
from app.telemetry.logging import log_event

logger = logging.getLogger("pulse-api")

#: Longest goal kept, matching the Brain's own default intent.
MAX_GOAL_LENGTH: Final = 200

#: The only request types this extractor may produce.
#:
#: Write types (``MEMORY_UPDATE``, ``ACTION``, ``AUTOMATION``) are deliberately
#: absent. ``Intent.is_write()`` makes the orchestrator stop the turn and ask
#: for confirmation, and the tool execution that would follow does not exist
#: yet. Classifying "remember that I prefer espresso" as a write would end that
#: turn in a refusal rather than an answer -- worse than treating it as
#: conversation. They become available when tools do.
#:
#: ``VISION_ANALYSIS`` is absent because vision is out of MVP scope, and
#: ``MIXED`` because it carries no routing information the union of real types
#: does not already carry.
PERMITTED_REQUEST_TYPES: Final[frozenset[RequestType]] = frozenset(
    {
        RequestType.CONVERSATION,
        RequestType.INFORMATION,
        RequestType.MEMORY_RETRIEVAL,
        RequestType.CLARIFICATION,
    }
)

#: Classification instructions. Short on purpose: this call sits in front of
#: every turn, and its latency is the user's latency.
EXTRACTION_PROMPT: Final = (
    "Classify what the person is asking for. Reply only through the tool.\n\n"
    "CONVERSATION -- chat, greetings, opinions, anything answerable directly.\n"
    "INFORMATION -- facts about the world that may need looking up.\n"
    "MEMORY_RETRIEVAL -- asking about something they told Pulse before, or "
    "about their own life, preferences or past.\n"
    "CLARIFICATION -- too ambiguous to act on without asking back.\n\n"
    "Several may apply. Judge the language the person used; do not translate. "
    "Set confidence HIGH only when the classification is obvious."
)

#: The structure the provider must return.
INTENT_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "request_types": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": sorted(str(t) for t in PERMITTED_REQUEST_TYPES),
            },
            "description": "Every category that applies.",
        },
        "confidence": {
            "type": "string",
            "enum": ["HIGH", "MEDIUM", "LOW"],
            "description": "How sure the classification is.",
        },
    },
    "required": ["request_types", "confidence"],
}

#: Tokens allowed for the classification itself. A few enum values need very
#: few; a larger budget would only buy latency.
MAX_EXTRACTION_TOKENS: Final = 128


def default_intent(text: str) -> Intent:
    """The conservative intent used when understanding is unavailable.

    Identical to what the Brain produced before an extractor existed, so a
    failed extraction leaves the turn exactly as it would have been.
    """
    return Intent(
        goal=text.strip()[:MAX_GOAL_LENGTH],
        request_types=(RequestType.CONVERSATION,),
        confidence=Confidence.LOW,
    )


class ModelIntentExtractor:
    """Classifies a request through the model gateway."""

    __slots__ = ("_gateway", "_max_tokens")

    def __init__(self, gateway: ModelGateway, *, max_tokens: int = MAX_EXTRACTION_TOKENS) -> None:
        self._gateway = gateway
        self._max_tokens = max_tokens

    async def extract(self, text: str, context: ExecutionContext) -> Intent:
        """Propose an intent for ``text``.

        Never raises. The caller is mid-turn with a person waiting, so every
        failure resolves to :func:`default_intent` rather than an exception.
        """
        fallback = default_intent(text)
        if not text.strip():
            return fallback

        request = ModelRequest(
            messages=(Message(role="user", content=text),),
            system=EXTRACTION_PROMPT,
            max_tokens=self._max_tokens,
            requires_structured_output=True,
        )

        try:
            document = await self._gateway.structured_output(request, INTENT_SCHEMA)
        except ModelUnavailableError as error:
            log_event(
                logger,
                "intent.extraction_unavailable",
                level=logging.WARNING,
                reason=error.unavailability.reason.value,
            )
            return fallback
        except Exception:
            # An adapter or parsing bug must not cost the person their answer.
            logger.exception("Intent extraction failed; falling back.")
            return fallback

        return _intent_from(document, fallback)


def _intent_from(document: object, fallback: Intent) -> Intent:
    """Build an Intent from untrusted provider output.

    Anything unrecognised is dropped rather than interpreted. A document that
    yields no permitted request type is not a classification, so the fallback
    stands.
    """
    if not isinstance(document, dict):
        return fallback

    request_types = _request_types_from(document.get("request_types"))
    if not request_types:
        return fallback

    return Intent(
        goal=fallback.goal,
        request_types=request_types,
        confidence=_confidence_from(document.get("confidence")),
    )


def _request_types_from(raw: object) -> tuple[RequestType, ...]:
    """Keep the permitted types, in a stable order, without duplicates."""
    if not isinstance(raw, list):
        return ()

    kept: list[RequestType] = []
    for value in raw:
        if not isinstance(value, str):
            continue
        try:
            request_type = RequestType(value.strip().upper())
        except ValueError:
            continue
        if request_type in PERMITTED_REQUEST_TYPES and request_type not in kept:
            kept.append(request_type)
    return tuple(kept)


def _confidence_from(raw: object) -> Confidence:
    """LOW unless the provider clearly said otherwise."""
    if not isinstance(raw, str):
        return Confidence.LOW
    try:
        return Confidence(raw.strip().upper())
    except ValueError:
        return Confidence.LOW


__all__ = [
    "EXTRACTION_PROMPT",
    "INTENT_SCHEMA",
    "PERMITTED_REQUEST_TYPES",
    "ModelIntentExtractor",
    "default_intent",
]
