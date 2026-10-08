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
module fills are ``goal``, ``request_types``, ``confidence`` and -- for an
explicit request to remember something -- the ``entities`` that carry what to
remember. Those entities are arguments, never authority: the tool gateway
validates them against the tool's schema and checks the permission itself.

**A failed understanding must not fail the turn.** Every error path -- provider
unavailable, circuit open, malformed JSON, an unrecognised value -- falls back
to the same conservative intent the Brain used before an extractor existed.
Pulse answering a classified-as-conversation message is a small loss; Pulse
refusing to answer because classification failed is a large one.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from app.brain.intent import (
    CALL_ACTION,
    DEVICE_ACTION_KIND,
    DEVICE_APP_KIND,
    DEVICE_CONTACT_KIND,
    DEVICE_NUMBER_KIND,
    DEVICE_TEXT_KIND,
    OPEN_APP_ACTION,
    SEND_MESSAGE_ACTION,
    Confidence,
    Entity,
    ExecutionContext,
    Intent,
    RequestType,
)
from app.memory.repository import MemoryCategory
from app.model_gateway.contracts import Message, ModelRequest
from app.model_gateway.errors import ModelUnavailableError
from app.model_gateway.gateway import ModelGateway
from app.telemetry.logging import log_event

logger = logging.getLogger("pulse-api")

#: Longest goal kept, matching the Brain's own default intent.
MAX_GOAL_LENGTH: Final = 200

#: The only request types this extractor may produce.
#:
#: ``MEMORY_UPDATE`` is the one server write: an explicit request to remember
#: something, which the orchestrator executes through ``memory.save``.
#: ``ACTION`` (M12.2) is the one device action -- opening an app on the
#: phone -- and is kept only when the app was named, so a classification
#: without one cannot end the turn in a confirmation stop. ``AUTOMATION``
#: stays absent until something exists behind it.
#:
#: ``VISION_ANALYSIS`` is absent because vision is out of MVP scope, and
#: ``MIXED`` because it carries no routing information the union of real types
#: does not already carry.
PERMITTED_REQUEST_TYPES: Final[frozenset[RequestType]] = frozenset(
    {
        RequestType.CONVERSATION,
        RequestType.INFORMATION,
        RequestType.MEMORY_RETRIEVAL,
        RequestType.MEMORY_UPDATE,
        RequestType.CLARIFICATION,
        RequestType.SUMMARY,
        RequestType.ACTION,
        RequestType.COMMUNICATION,
    }
)

#: Longest contact name, phone number and message text accepted (M12.3).
MAX_CONTACT_LENGTH: Final = 80
MAX_NUMBER_LENGTH: Final = 32
MAX_MESSAGE_TEXT_LENGTH: Final = 1000

#: Longest app name accepted from the model (the entity kind and the action
#: name live in ``app.brain.intent``, where the orchestrator reads them).
MAX_APP_NAME_LENGTH: Final = 80

#: Entity kind carrying how far back a SUMMARY looks, in whole days (M11).
SUMMARY_WINDOW_KIND: Final = "summary.window_days"

#: Longest window a summary may cover. Bounds cost and latency; decided as
#: "time based, 7 days" for the first version.
MAX_SUMMARY_WINDOW_DAYS: Final = 7

#: Window used when the person named none ("summarise our conversation").
DEFAULT_SUMMARY_WINDOW_DAYS: Final = 1

#: Longest title the memory tool accepts (``memory.save`` schema).
MAX_MEMORY_TITLE_LENGTH: Final = 200

#: Longest summary the memory tool accepts.
MAX_MEMORY_SUMMARY_LENGTH: Final = 4000

#: Entity kinds that carry ``memory.save`` arguments. The ``memory.`` namespace
#: is what the orchestrator maps onto the tool's arguments.
MEMORY_TITLE_KIND: Final = "memory.title"
MEMORY_SUMMARY_KIND: Final = "memory.summary"
MEMORY_CATEGORY_KIND: Final = "memory.category"

#: Classification instructions. Short on purpose: this call sits in front of
#: every turn, and its latency is the user's latency.
EXTRACTION_PROMPT: Final = (
    "Classify what the person is asking for. Reply only through the tool.\n\n"
    "CONVERSATION -- chat, greetings, opinions, anything answerable directly.\n"
    "INFORMATION -- facts about the world that may need looking up.\n"
    "MEMORY_RETRIEVAL -- asking about something they told Pulse before, or "
    "about their own life, preferences or past.\n"
    "MEMORY_UPDATE -- the person explicitly asks Pulse to remember, note or "
    "save something for later, in any language. For example: "
    "'Jegyezd meg, hogy szeretem a teát.' / 'Remember that I prefer tea.' / "
    "'Merk dir, dass ich Tee mag.' / 'Souviens-toi que j'aime le thé.' / "
    "'Recuerda que me gusta el té.' "
    "Merely stating or discussing something is NOT a request to remember it: "
    "'Szeretem a teát.', 'Miért szeretem a teát?' and 'Beszéljünk a teáról.' "
    "are CONVERSATION.\n"
    "ACTION -- asking Pulse to open or launch an app on the phone, in any "
    "language: 'Nyisd meg a Spotify-t.' / 'Open WhatsApp.' / 'Starte "
    "YouTube.' Fill action.app with the app's name as the person said it "
    "('Spotify', not 'a Spotify-t').\n"
    "COMMUNICATION -- asking Pulse to call someone or to send them a text "
    "message, in any language: 'Hívd fel anyát.' / 'Call Anna.' / 'Írj "
    "Petinek, hogy késem.' / 'Text Mark that I am on my way.' Fill "
    "communication.kind with 'call' or 'send_message', communication.contact "
    "with the person as named ('anya', 'Anna'), communication.number only "
    "when a phone number was said, and communication.text with the message "
    "in the person's own words, without the request phrase. Never invent a "
    "number or a message.\n"
    "Other requests to do things on the phone are CLARIFICATION for now.\n"
    "SUMMARY -- asking Pulse to summarise, recap or report on what was "
    "discussed with it or what they told it, over some recent period. For "
    "example: 'Mi volt a mai beszélgetésünk lényege?' / 'Summarise my notes "
    "from last week.' / 'Foglald össze, amit a projektről mondtam.' Fill "
    "summary.window_days with how far back they mean, in whole days (today = "
    "1, 'this week' or 'last week' = 7); leave it null when unsaid.\n"
    "CLARIFICATION -- too ambiguous to act on without asking back.\n\n"
    "When MEMORY_UPDATE applies, fill memory.title with the thing to remember "
    "in the person's own words and language, without the request phrase "
    "('szeretem a teát', not 'jegyezd meg, hogy szeretem a teát'). Never "
    "invent or embellish; if the person did not say what to remember, leave "
    "title null. summary is optional and only for detail the person gave. "
    "category is optional; pick one only when it clearly fits.\n\n"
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
        "memory": {
            "type": ["object", "null"],
            "description": "Only for MEMORY_UPDATE: what the person asked to remember.",
            "properties": {
                "title": {
                    "type": ["string", "null"],
                    "minLength": 1,
                    "maxLength": MAX_MEMORY_TITLE_LENGTH,
                    "description": "The thing to remember, in the person's own words.",
                },
                "summary": {
                    "type": ["string", "null"],
                    "maxLength": MAX_MEMORY_SUMMARY_LENGTH,
                    "description": "Optional detail the person gave. Never invented.",
                },
                "category": {
                    "type": ["string", "null"],
                    "enum": [*sorted(category.value for category in MemoryCategory), None],
                },
            },
        },
        "action": {
            "type": ["object", "null"],
            "description": "Only for ACTION: the app the person asked to open.",
            "properties": {
                "app": {
                    "type": ["string", "null"],
                    "minLength": 1,
                    "maxLength": MAX_APP_NAME_LENGTH,
                    "description": "The app's name, as the person said it.",
                },
            },
        },
        "communication": {
            "type": ["object", "null"],
            "description": "Only for COMMUNICATION: whom to call or text, and what.",
            "properties": {
                "kind": {
                    "type": ["string", "null"],
                    "enum": [CALL_ACTION, SEND_MESSAGE_ACTION, None],
                },
                "contact": {
                    "type": ["string", "null"],
                    "maxLength": MAX_CONTACT_LENGTH,
                    "description": "The person, as named. Null when a number was said instead.",
                },
                "number": {
                    "type": ["string", "null"],
                    "maxLength": MAX_NUMBER_LENGTH,
                    "description": "A phone number the person said. Never invented.",
                },
                "text": {
                    "type": ["string", "null"],
                    "maxLength": MAX_MESSAGE_TEXT_LENGTH,
                    "description": "For send_message: the message, in the person's words.",
                },
            },
        },
        "summary": {
            "type": ["object", "null"],
            "description": "Only for SUMMARY: the period the person asked about.",
            "properties": {
                "window_days": {
                    "type": ["integer", "null"],
                    "minimum": 1,
                    "maximum": MAX_SUMMARY_WINDOW_DAYS,
                    "description": "How many days back, counting today as 1.",
                },
            },
        },
    },
    "required": ["request_types", "confidence"],
}

#: Tokens allowed for the extraction itself. The classification needs very
#: few; the budget exists for a memory title and summary in the person's own
#: words, and a larger one would only buy latency.
MAX_EXTRACTION_TOKENS: Final = 512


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
    entities: tuple[Entity, ...] = ()
    if RequestType.MEMORY_UPDATE in request_types:
        entities = _memory_entities_from(document.get("memory"))
        if not entities:
            # A request to remember with nothing usable to remember. Rather
            # than invent a title, the turn is answered as whatever else it
            # was -- and as conversation when it was nothing else.
            request_types = tuple(t for t in request_types if t is not RequestType.MEMORY_UPDATE)
    if RequestType.ACTION in request_types:
        app = _app_entity_from(document.get("action"))
        if app is None:
            # An action with no app named: nothing the device could do, so
            # the request is answered as whatever else it was.
            request_types = tuple(t for t in request_types if t is not RequestType.ACTION)
        else:
            entities = (*entities, app)
    if RequestType.COMMUNICATION in request_types:
        communication = _communication_entities_from(document.get("communication"))
        if not communication:
            # Nobody to reach, or a message with no text: nothing the device
            # could confirm, so the request is answered as whatever else it was.
            request_types = tuple(t for t in request_types if t is not RequestType.COMMUNICATION)
        else:
            entities = (*entities, *communication)
    if not request_types:
        return fallback
    if RequestType.SUMMARY in request_types:
        entities = (*entities, *_summary_entities_from(document.get("summary")))

    return Intent(
        goal=fallback.goal,
        request_types=request_types,
        entities=entities,
        confidence=_confidence_from(document.get("confidence")),
    )


def _app_entity_from(raw: object) -> Entity | None:
    """The app to open as an entity, or ``None`` when nothing usable was named."""
    if not isinstance(raw, dict):
        return None
    app = raw.get("app")
    if not isinstance(app, str):
        return None
    app = " ".join(app.split())
    if not app or len(app) > MAX_APP_NAME_LENGTH:
        return None
    return Entity(kind=DEVICE_APP_KIND, value=app)


def _communication_entities_from(raw: object) -> tuple[Entity, ...]:
    """Call / message entities, or nothing when the request is not actionable.

    Actionable means: a known kind, someone to reach (a contact name or a
    number that looks like one), and -- for a message -- its text. Each value
    is whitespace-normalised and bounded; anything else is dropped whole
    rather than partially, because a half-filled call is a wrong call.
    """
    if not isinstance(raw, dict):
        return ()
    kind = raw.get("kind")
    if kind not in (CALL_ACTION, SEND_MESSAGE_ACTION):
        return ()
    contact = _bounded_text(raw.get("contact"), MAX_CONTACT_LENGTH)
    number = _bounded_text(raw.get("number"), MAX_NUMBER_LENGTH)
    if number is not None and not _looks_like_number(number):
        number = None
    if contact is None and number is None:
        return ()
    text = _bounded_text(raw.get("text"), MAX_MESSAGE_TEXT_LENGTH)
    if kind == SEND_MESSAGE_ACTION and text is None:
        return ()
    entities = [Entity(kind=DEVICE_ACTION_KIND, value=kind)]
    if contact is not None:
        entities.append(Entity(kind=DEVICE_CONTACT_KIND, value=contact))
    if number is not None:
        entities.append(Entity(kind=DEVICE_NUMBER_KIND, value=number))
    if kind == SEND_MESSAGE_ACTION and text is not None:
        entities.append(Entity(kind=DEVICE_TEXT_KIND, value=text))
    return tuple(entities)


def _looks_like_number(value: str) -> bool:
    """Digits, with the usual separators and an optional leading plus."""
    digits = [c for c in value if c.isdigit()]
    allowed = set("0123456789 +-()./")
    return len(digits) >= 3 and set(value) <= allowed


def _summary_entities_from(raw: object) -> tuple[Entity, ...]:
    """The summary window as an entity, clamped to the permitted range.

    Absent, malformed or out-of-range input yields no entity; the port then
    uses :data:`DEFAULT_SUMMARY_WINDOW_DAYS`. A bool is rejected explicitly
    because it is an ``int`` to Python but not a number of days.
    """
    if not isinstance(raw, dict):
        return ()
    days = raw.get("window_days")
    if isinstance(days, bool) or not isinstance(days, int):
        return ()
    if not 1 <= days <= MAX_SUMMARY_WINDOW_DAYS:
        return ()
    return (Entity(kind=SUMMARY_WINDOW_KIND, value=str(days)),)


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


def _memory_entities_from(raw: object) -> tuple[Entity, ...]:
    """Entities carrying ``memory.save`` arguments, or nothing.

    Nothing unless there is a usable title: a non-empty string within the
    tool's limit. An over-long title is refused rather than truncated, because
    a cut title can say something the person did not. Summary and category
    are kept only when valid, and never substitute for a missing title.
    """
    if not isinstance(raw, dict):
        return ()
    title = _bounded_text(raw.get("title"), MAX_MEMORY_TITLE_LENGTH)
    if title is None:
        return ()
    entities = [Entity(MEMORY_TITLE_KIND, title)]
    summary = _bounded_text(raw.get("summary"), MAX_MEMORY_SUMMARY_LENGTH)
    if summary is not None:
        entities.append(Entity(MEMORY_SUMMARY_KIND, summary))
    category = _category_from(raw.get("category"))
    if category is not None:
        entities.append(Entity(MEMORY_CATEGORY_KIND, category.value))
    return tuple(entities)


def _bounded_text(raw: object, limit: int) -> str | None:
    """``raw`` stripped, if it is a non-empty string no longer than ``limit``."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > limit:
        return None
    return text


def _category_from(raw: object) -> MemoryCategory | None:
    if not isinstance(raw, str):
        return None
    try:
        return MemoryCategory(raw.strip().upper())
    except ValueError:
        return None


def _confidence_from(raw: object) -> Confidence:
    """LOW unless the provider clearly said otherwise."""
    if not isinstance(raw, str):
        return Confidence.LOW
    try:
        return Confidence(raw.strip().upper())
    except ValueError:
        return Confidence.LOW


__all__ = [
    "DEFAULT_SUMMARY_WINDOW_DAYS",
    "DEVICE_APP_KIND",
    "EXTRACTION_PROMPT",
    "INTENT_SCHEMA",
    "MAX_SUMMARY_WINDOW_DAYS",
    "MEMORY_CATEGORY_KIND",
    "MEMORY_SUMMARY_KIND",
    "MEMORY_TITLE_KIND",
    "OPEN_APP_ACTION",
    "PERMITTED_REQUEST_TYPES",
    "SUMMARY_WINDOW_KIND",
    "ModelIntentExtractor",
    "default_intent",
]
