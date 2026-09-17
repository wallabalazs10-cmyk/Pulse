"""Model-backed intent extraction (M2).

No network and no model. A fake gateway returns whatever a test scripts, which
is the point: the guarantees being tested are about what Pulse does with
provider output, not about the provider.

The rules under test:

* only the four permitted request types survive, whatever the model says;
* a write type can never be produced, so a turn cannot be diverted into a
  confirmation path that has no implementation behind it;
* nothing the model returns becomes a permission, a capability or a risk level;
* every failure -- unavailable, malformed, unrecognised -- leaves the turn with
  the same intent the Brain used before an extractor existed.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from app.brain.intent import Confidence, ExecutionContext, Intent, RequestType
from app.conversation.extraction import (
    PERMITTED_REQUEST_TYPES,
    ModelIntentExtractor,
    default_intent,
)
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
        return self.document  # type: ignore[return-value]


def context() -> ExecutionContext:
    return ExecutionContext(request_id=uuid4(), user_id=uuid4())


async def _extract(document: Any = None, error: Exception | None = None) -> Intent:
    gateway = FakeGateway(document, error)
    extractor = ModelIntentExtractor(gateway)  # type: ignore[arg-type]
    return await extractor.extract("what did I want to buy?", context())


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
async def test_a_write_type_is_dropped() -> None:
    """A write would stop the turn for a confirmation nothing can complete."""
    intent = await _extract(
        {"request_types": ["MEMORY_UPDATE", "CONVERSATION"], "confidence": "HIGH"}
    )

    assert intent.request_types == (RequestType.CONVERSATION,)
    assert not intent.is_write()


async def test_a_document_of_only_write_types_falls_back() -> None:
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
