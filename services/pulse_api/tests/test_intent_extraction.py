"""Model-backed intent extraction (M2).

No network and no model. A fake gateway returns whatever a test scripts, which
is the point: the guarantees being tested are about what Pulse does with
provider output, not about the provider.

The rules under test:

* only the permitted request types survive, whatever the model says;
* the one write type, MEMORY_UPDATE, survives only with a usable title, and
  the unimplemented writes (ACTION, AUTOMATION) never do, so a turn cannot be
  diverted into a confirmation path that has no implementation behind it;
* nothing the model returns becomes a permission, a capability or a risk level;
* every failure -- unavailable, malformed, unrecognised -- leaves the turn with
  the same intent the Brain used before an extractor existed.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import uuid4

import pytest
from app.brain.intent import Confidence, Entity, ExecutionContext, Intent, RequestType
from app.conversation import extraction as extraction_module
from app.conversation.extraction import (
    EXTRACTION_PROMPT,
    INTENT_SCHEMA,
    MAX_EXTRACTION_ATTEMPTS,
    MEMORY_CATEGORY_KIND,
    MEMORY_SUMMARY_KIND,
    MEMORY_TITLE_KIND,
    PERMITTED_REQUEST_TYPES,
    ModelIntentExtractor,
    default_intent,
)
from app.memory.repository import MemoryCategory
from app.model_gateway.contracts import ModelRequest, UnavailableReason
from app.model_gateway.errors import ModelUnavailableError


class FakeGateway:
    """Returns a scripted document, or raises a scripted error."""

    def __init__(self, document: Any = None, error: Exception | None = None) -> None:
        self.document = document
        self.error = error
        self.request: ModelRequest | None = None
        self.schema: dict[str, Any] | None = None
        self.calls = 0

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls += 1
        self.request = request
        self.schema = schema
        if self.error is not None:
            raise self.error
        return cast(dict[str, Any], self.document)


def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4())


async def _extract(
    document: Any = None,
    error: Exception | None = None,
    text: str = "what did I want to buy?",
) -> Intent:
    gateway = FakeGateway(document, error)
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]
    return await extractor.extract(text, context())


def memory_document(
    title: object = "szeretem a teát",
    *,
    summary: object = None,
    category: object = None,
    request_types: list[str] | None = None,
    confidence: str = "HIGH",
) -> dict[str, Any]:
    return {
        "request_types": request_types or ["MEMORY_UPDATE"],
        "confidence": confidence,
        "memory": {"title": title, "summary": summary, "category": category},
    }


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
async def test_a_memory_question_is_classified_as_retrieval() -> None:
    intent = await _extract({"request_types": ["MEMORY_RETRIEVAL"], "confidence": "HIGH"})

    assert intent.request_types == (RequestType.MEMORY_RETRIEVAL,)
    assert intent.confidence is Confidence.HIGH


async def test_an_information_question_is_classified_as_information() -> None:
    intent = await _extract({"request_types": ["INFORMATION"], "confidence": "MEDIUM"})

    assert intent.request_types == (RequestType.INFORMATION,)


async def test_plain_chat_is_classified_as_conversation() -> None:
    intent = await _extract({"request_types": ["CONVERSATION"], "confidence": "HIGH"})

    assert intent.request_types == (RequestType.CONVERSATION,)


async def test_several_types_are_kept_without_duplicates() -> None:
    intent = await _extract(
        {
            "request_types": ["CONVERSATION", "MEMORY_RETRIEVAL", "CONVERSATION"],
            "confidence": "MEDIUM",
        }
    )

    assert intent.request_types == (
        RequestType.CONVERSATION,
        RequestType.MEMORY_RETRIEVAL,
    )


# ---------------------------------------------------------------------------
# The model cannot widen its own authority
# ---------------------------------------------------------------------------
async def test_an_unimplemented_write_type_is_dropped() -> None:
    """ACTION would stop the turn for a confirmation nothing can complete."""
    intent = await _extract({"request_types": ["ACTION", "CONVERSATION"], "confidence": "HIGH"})

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert not intent.is_write()


async def test_a_memory_update_without_a_title_is_dropped() -> None:
    """A request to remember with nothing to remember is not a write."""
    intent = await _extract(
        {"request_types": ["MEMORY_UPDATE", "CONVERSATION"], "confidence": "HIGH"}
    )

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.entities == ()
    assert not intent.is_write()


async def test_a_document_of_only_unimplemented_write_types_falls_back() -> None:
    intent = await _extract({"request_types": ["ACTION", "AUTOMATION"], "confidence": "HIGH"})

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.confidence is Confidence.LOW
    assert not intent.is_write()


async def test_vision_is_dropped() -> None:
    intent = await _extract({"request_types": ["VISION_ANALYSIS"], "confidence": "HIGH"})

    assert intent.request_types == (RequestType.CONVERSATION,)


async def test_the_extractor_proposes_no_permissions_capabilities_or_risk() -> None:
    """Master §7: understanding is not authorization. These fields stay at
    their defaults so the routing table remains the only source."""
    intent = await _extract({"request_types": ["MEMORY_RETRIEVAL"], "confidence": "HIGH"})
    empty = Intent()

    assert intent.required_permissions == empty.required_permissions
    assert intent.required_capabilities == empty.required_capabilities
    assert intent.risk_level is empty.risk_level


async def test_only_permitted_types_are_offered_to_the_provider() -> None:
    gateway = FakeGateway({"request_types": ["CONVERSATION"], "confidence": "LOW"})
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]

    await extractor.extract("hello", context())

    assert gateway.schema is not None
    offered = gateway.schema["properties"]["request_types"]["items"]["enum"]
    assert set(offered) == {str(t) for t in PERMITTED_REQUEST_TYPES}


# ---------------------------------------------------------------------------
# MEMORY_UPDATE: an explicit request to remember, in any language
# ---------------------------------------------------------------------------
async def test_an_explicit_hungarian_memory_request_becomes_a_write() -> None:
    intent = await _extract(
        memory_document("szeretem a teát"), text="Jegyezd meg, hogy szeretem a teát."
    )

    assert intent.request_types == (RequestType.MEMORY_UPDATE,)
    assert intent.is_write()
    assert intent.entities == (Entity(MEMORY_TITLE_KIND, "szeretem a teát"),)
    assert intent.confidence is Confidence.HIGH


async def test_an_explicit_english_memory_request_becomes_a_write() -> None:
    intent = await _extract(memory_document("I prefer tea"), text="Remember that I prefer tea.")

    assert RequestType.MEMORY_UPDATE in intent.request_types
    assert intent.entities == (Entity(MEMORY_TITLE_KIND, "I prefer tea"),)


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("Merk dir, dass ich Tee mag.", "ich mag Tee"),
        ("Souviens-toi que j'aime le thé.", "j'aime le thé"),
        ("Recuerda que me gusta el té.", "me gusta el té"),
    ],
)
async def test_the_contract_is_language_agnostic(text: str, title: str) -> None:
    """The extractor carries whatever title the model returned, in the
    person's language; nothing here matches on words."""
    intent = await _extract(memory_document(title), text=text)

    assert intent.request_types == (RequestType.MEMORY_UPDATE,)
    assert intent.entities == (Entity(MEMORY_TITLE_KIND, title),)


@pytest.mark.parametrize(
    "text", ["Szeretem a teát.", "Miért szeretem a teát?", "Beszéljünk a teáról."]
)
async def test_ordinary_conversation_is_not_a_write(text: str) -> None:
    """When the model classifies a statement as conversation, no memory
    entity appears even if it filled the memory object anyway."""
    document = {
        "request_types": ["CONVERSATION"],
        "confidence": "HIGH",
        "memory": {"title": "szeretem a teát", "summary": None, "category": None},
    }

    intent = await _extract(document, text=text)

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.entities == ()
    assert not intent.is_write()


async def test_the_prompt_defines_memory_update_as_explicit_and_multilingual() -> None:
    assert "MEMORY_UPDATE" in EXTRACTION_PROMPT
    for example in (
        "Jegyezd meg, hogy szeretem a teát.",
        "Remember that I prefer tea.",
        "Merk dir, dass ich Tee mag.",
        "Souviens-toi que j'aime le thé.",
        "Recuerda que me gusta el té.",
    ):
        assert example in EXTRACTION_PROMPT
    for counter_example in ("Szeretem a teát.", "Miért szeretem a teát?", "Beszéljünk a teáról."):
        assert counter_example in EXTRACTION_PROMPT
    assert "invent" in EXTRACTION_PROMPT


async def test_a_title_alone_is_enough() -> None:
    intent = await _extract(memory_document("szeretem a teát"))

    assert [e.kind for e in intent.entities] == [MEMORY_TITLE_KIND]


async def test_a_summary_is_carried_with_the_title() -> None:
    intent = await _extract(memory_document("szeretem a teát", summary="főleg zöld teát"))

    assert intent.entities == (
        Entity(MEMORY_TITLE_KIND, "szeretem a teát"),
        Entity(MEMORY_SUMMARY_KIND, "főleg zöld teát"),
    )


async def test_a_category_is_carried_from_the_existing_vocabulary() -> None:
    intent = await _extract(
        memory_document("szeretem a teát", summary="főleg zöld teát", category="preference")
    )

    assert intent.entities == (
        Entity(MEMORY_TITLE_KIND, "szeretem a teát"),
        Entity(MEMORY_SUMMARY_KIND, "főleg zöld teát"),
        Entity(MEMORY_CATEGORY_KIND, MemoryCategory.PREFERENCE.value),
    )


async def test_an_unknown_category_is_dropped_not_invented() -> None:
    intent = await _extract(memory_document("szeretem a teát", category="BEVERAGES"))

    assert intent.entities == (Entity(MEMORY_TITLE_KIND, "szeretem a teát"),)


def _walk(node: object) -> list[dict]:
    """Every schema object below ``node``, ``node`` included."""
    found: list[dict] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found.extend(_walk(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_walk(value))
    return found


#: Keywords the provider's strict mode does not accept.
STRICT_UNSUPPORTED = frozenset(
    {"minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems", "pattern", "format"}
)


def test_the_schema_is_one_strict_mode_accepts() -> None:
    nodes = _walk(INTENT_SCHEMA)

    assert not [key for node in nodes for key in node if key in STRICT_UNSUPPORTED]
    # Nothing nullable, no union types: a field is either given or left out.
    assert all(not isinstance(node.get("type"), list) for node in nodes)
    assert not [node for node in nodes if "enum" in node and None in node["enum"]]
    # Every object is closed.
    objects = [node for node in nodes if node.get("type") == "object"]
    assert objects
    assert all(node.get("additionalProperties") is False for node in objects)


def test_the_schema_requires_only_the_classification() -> None:
    assert INTENT_SCHEMA["required"] == ["request_types", "confidence"]
    optional = [
        (name, field)
        for node in _walk(INTENT_SCHEMA)
        if node.get("type") == "object"
        for name, field in node.get("properties", {}).items()
        if name not in node.get("required", [])
    ]
    # Strict mode allows at most 24 optional parameters in all.
    assert 0 < len(optional) <= 24


def test_the_prompt_asks_for_fields_to_be_left_out_not_nulled() -> None:
    assert "null" not in EXTRACTION_PROMPT.lower()
    assert "leave out" in EXTRACTION_PROMPT.lower()


async def test_the_schema_offers_only_the_existing_categories() -> None:
    offered = INTENT_SCHEMA["properties"]["memory"]["properties"]["category"]["enum"]

    assert set(offered) == {c.value for c in MemoryCategory}


@pytest.mark.parametrize("title", [None, "", "   ", 42, ["szeretem a teát"]])
async def test_a_missing_or_invalid_title_drops_the_write(title: object) -> None:
    """No placeholder is ever manufactured for a title the person did not give."""
    intent = await _extract(memory_document(title, summary="részlet", category="PREFERENCE"))

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.confidence is Confidence.LOW
    assert intent.entities == ()


async def test_a_missing_title_keeps_the_other_classifications() -> None:
    intent = await _extract(
        memory_document(None, request_types=["MEMORY_UPDATE", "MEMORY_RETRIEVAL"])
    )

    assert intent.request_types == (RequestType.MEMORY_RETRIEVAL,)
    assert intent.entities == ()
    assert intent.confidence is Confidence.HIGH


async def test_a_memory_object_that_is_not_an_object_drops_the_write() -> None:
    document = {"request_types": ["MEMORY_UPDATE"], "confidence": "HIGH", "memory": "tea"}

    intent = await _extract(document)

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.entities == ()


async def test_an_over_long_title_is_refused_not_truncated() -> None:
    """A cut title can say something the person did not (memory.save's own
    limit is 200); the write is dropped instead."""
    intent = await _extract(memory_document("x" * 201))

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.entities == ()


async def test_a_title_at_the_limit_is_kept_verbatim() -> None:
    intent = await _extract(memory_document("x" * 200))

    assert intent.entities == (Entity(MEMORY_TITLE_KIND, "x" * 200),)


async def test_a_title_is_stripped_but_not_rewritten() -> None:
    intent = await _extract(memory_document("  szeretem a teát  "))

    assert intent.entities == (Entity(MEMORY_TITLE_KIND, "szeretem a teát"),)


async def test_an_over_long_summary_is_dropped_but_the_title_kept() -> None:
    intent = await _extract(memory_document("szeretem a teát", summary="y" * 4001))

    assert intent.entities == (Entity(MEMORY_TITLE_KIND, "szeretem a teát"),)


async def test_automation_remains_excluded_and_a_bare_action_is_dropped() -> None:
    """M12.2 admits ACTION only with an app named (see test_device_action.py);
    a bare ACTION next to a memory write is dropped exactly as before."""
    assert RequestType.ACTION in PERMITTED_REQUEST_TYPES
    assert RequestType.AUTOMATION not in PERMITTED_REQUEST_TYPES
    assert RequestType.VISION_ANALYSIS not in PERMITTED_REQUEST_TYPES
    assert RequestType.MEMORY_UPDATE in PERMITTED_REQUEST_TYPES

    intent = await _extract(memory_document("x", request_types=["MEMORY_UPDATE", "ACTION"]))

    assert intent.request_types == (RequestType.MEMORY_UPDATE,)


async def test_a_memory_write_still_proposes_no_authority() -> None:
    """Master §7 holds for the write too: the entities are arguments, and the
    permission, capability and risk still come from the routing table."""
    intent = await _extract(memory_document("szeretem a teát"))
    empty = Intent()

    assert intent.required_permissions == empty.required_permissions
    assert intent.required_capabilities == empty.required_capabilities
    assert intent.risk_level is empty.risk_level


# ---------------------------------------------------------------------------
# Failure is never the turn's failure
# ---------------------------------------------------------------------------
async def test_an_unavailable_provider_falls_back() -> None:
    intent = await _extract(
        error=ModelUnavailableError.of(UnavailableReason.NOT_CONFIGURED, "no key", retryable=False)
    )

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.confidence is Confidence.LOW
    assert intent.goal == "what did I want to buy?"


async def test_an_unexpected_error_falls_back() -> None:
    intent = await _extract(error=RuntimeError("adapter exploded"))

    assert intent.request_types == (RequestType.CONVERSATION,)


async def test_a_non_dict_document_falls_back() -> None:
    assert (await _extract(["not", "a", "dict"])).request_types == (RequestType.CONVERSATION,)


async def test_a_document_without_request_types_falls_back() -> None:
    assert (await _extract({"confidence": "HIGH"})).request_types == (RequestType.CONVERSATION,)


async def test_unrecognised_values_are_dropped() -> None:
    intent = await _extract(
        {"request_types": ["NONSENSE", 7, None, "MEMORY_RETRIEVAL"], "confidence": "?"}
    )

    assert intent.request_types == (RequestType.MEMORY_RETRIEVAL,)
    assert intent.confidence is Confidence.LOW


async def test_an_unrecognised_confidence_is_low() -> None:
    intent = await _extract({"request_types": ["CONVERSATION"], "confidence": "VERY SURE"})

    assert intent.confidence is Confidence.LOW


async def test_blank_input_never_reaches_the_provider() -> None:
    gateway = FakeGateway({"request_types": ["CONVERSATION"], "confidence": "HIGH"})
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]

    intent = await extractor.extract("   ", context())

    assert gateway.calls == 0
    assert intent.request_types == (RequestType.CONVERSATION,)


# ---------------------------------------------------------------------------
# The request put to the provider
# ---------------------------------------------------------------------------
async def test_the_request_carries_the_text_and_asks_for_structure() -> None:
    gateway = FakeGateway({"request_types": ["CONVERSATION"], "confidence": "LOW"})
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]

    await extractor.extract("mit akartam venni?", context())

    assert gateway.request is not None
    assert gateway.request.requires_structured_output is True
    assert [m.content for m in gateway.request.messages] == ["mit akartam venni?"]


async def test_the_goal_matches_the_brain_default() -> None:
    """The fallback and a successful extraction must agree on the goal, so a
    failed classification changes only the classification."""
    text = "x" * 500
    gateway = FakeGateway({"request_types": ["CONVERSATION"], "confidence": "HIGH"})
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]

    intent = await extractor.extract(text, context())

    assert intent.goal == default_intent(text).goal
    assert len(intent.goal) == 200


# ---------------------------------------------------------------------------
# A model answer with the wrong shape: unwrap what is plainly there, ask once
# more otherwise, never guess
# ---------------------------------------------------------------------------
class SequenceGateway:
    """Returns the scripted answers one after another (an Exception is raised)."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls = 0

    async def structured_output(
        self, request: ModelRequest, schema: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls += 1
        answer = self.answers[min(self.calls, len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return cast(dict[str, Any], answer)


GOOD_MESSAGE_ANSWER: dict[str, Any] = {
    "request_types": ["COMMUNICATION"],
    "confidence": "HIGH",
    "communication": {
        "kind": "send_message",
        "contact": "anyukám",
        "number": None,
        "text": "vasárnap otthon leszek",
    },
}


async def _ask(gateway: SequenceGateway) -> Intent:
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]
    return await extractor.extract("Üzenj az anyukámnak, hogy vasárnap otthon leszek", context())


async def test_a_clean_answer_costs_exactly_one_call() -> None:
    gateway = SequenceGateway(GOOD_MESSAGE_ANSWER)

    intent = await _ask(gateway)

    assert intent.request_types == (RequestType.COMMUNICATION,)
    assert gateway.calls == 1


async def test_an_answer_wrapped_one_level_down_is_unwrapped_without_a_second_call() -> None:
    gateway = SequenceGateway({"action": GOOD_MESSAGE_ANSWER})

    intent = await _ask(gateway)

    assert intent.request_types == (RequestType.COMMUNICATION,)
    assert Entity("device.contact", "anyukám") in intent.entities
    assert gateway.calls == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"action": "request_types"},
        {},
        {"request_types": []},
        {"request_types": ["VISION_ANALYSIS"]},
        "not an object",
        None,
    ],
)
async def test_an_unusable_answer_is_asked_again_once(bad: Any) -> None:
    gateway = SequenceGateway(bad, GOOD_MESSAGE_ANSWER)

    intent = await _ask(gateway)

    assert intent.request_types == (RequestType.COMMUNICATION,)
    assert gateway.calls == 2


async def test_two_unusable_answers_leave_the_default_and_stop_asking() -> None:
    gateway = SequenceGateway({"action": "request_types"})

    intent = await _ask(gateway)

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert intent.entities == ()
    assert gateway.calls == MAX_EXTRACTION_ATTEMPTS == 2


async def test_two_wrapped_candidates_are_not_chosen_between() -> None:
    both = {"action": GOOD_MESSAGE_ANSWER, "other": GOOD_MESSAGE_ANSWER}
    gateway = SequenceGateway(both)

    intent = await _ask(gateway)

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert gateway.calls == 2


async def test_an_unavailable_model_is_not_asked_again() -> None:
    error = ModelUnavailableError.of(UnavailableReason.TIMEOUT, "slow", retryable=True)
    gateway = SequenceGateway(error, GOOD_MESSAGE_ANSWER)

    intent = await _ask(gateway)

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert gateway.calls == 1


async def test_a_failure_on_the_second_ask_still_leaves_the_default() -> None:
    error = ModelUnavailableError.of(UnavailableReason.TIMEOUT, "slow", retryable=True)
    gateway = SequenceGateway({"action": "request_types"}, error)

    intent = await _ask(gateway)

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert gateway.calls == 2


async def test_malformed_and_recovered_answers_are_counted_without_their_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    def record(_logger: object, name: str, **fields: Any) -> None:
        events.append((name, fields))

    monkeypatch.setattr(extraction_module, "log_event", record)

    await _ask(SequenceGateway({"action": "request_types"}, GOOD_MESSAGE_ANSWER))

    assert [name for name, _ in events] == [
        "intent.extraction_malformed",
        "intent.extraction_recovered",
    ]
    assert events[0][1].get("count") == 1
    assert events[1][1].get("count") == 2
    for _, fields in events:
        assert set(fields) <= {"count", "level"}


# ---------------------------------------------------------------------------
# An app the model could not name
# ---------------------------------------------------------------------------
def _open_app(app: Any) -> Intent:
    document = {
        "request_types": ["ACTION", "CONVERSATION"],
        "confidence": "HIGH",
        "action": {"app": app},
    }
    return extraction_module._intent_from(document, default_intent("x"))


@pytest.mark.parametrize(
    "placeholder",
    [
        "<UNKNOWN>",
        "<unknown>",
        "<anything at all>",
        "unknown",
        "UNKNOWN",
        "None",
        "null",
        "N/A",
        "n/a",
        "[none]",
        "(unknown)",
        " ismeretlen ",
        "nincs",
        "undefined",
    ],
)
def test_a_placeholder_is_not_an_app_to_open(placeholder: str) -> None:
    """"I don't know" in the app field must ask which app, not open one called that."""
    intent = _open_app(placeholder)

    assert RequestType.ACTION not in intent.request_types
    assert all(entity.kind != "device.app" for entity in intent.entities)


@pytest.mark.parametrize("name", ["Maps", "Térkép", "Google Maps", "Notes", "Unknown Pleasures"])
def test_a_real_app_name_still_opens(name: str) -> None:
    intent = _open_app(name)

    assert RequestType.ACTION in intent.request_types
    assert Entity("device.app", name) in intent.entities
