"""Extraction -> Intent -> orchestrator: the memory write contract (M7.2).

One test of the seam the two halves of M7.2 meet at. The real extractor
(``ModelIntentExtractor``) turns a scripted structured-output document into an
``Intent``; the real orchestrator consumes that ``Intent`` and runs the write
through a recording tool port; the arguments it produced are validated against
``memory.save``'s real schema. No database, no model, no network.
"""

from __future__ import annotations

from app.brain.intent import Entity, RequestType
from app.brain.orchestrator import BrainOrchestrator, BrainPorts
from app.brain.states import BrainState
from app.conversation.extraction import MEMORY_TITLE_KIND, ModelIntentExtractor
from app.permissions.capabilities import Capability
from app.tools.builtin.memory_save import DEFINITION
from app.tools.validation import validate

from tests.test_brain_orchestrator import FakePermissions, context
from tests.test_brain_write_execution import CountingGenerator, RecordingToolPort, text_of
from tests.test_intent_extraction import FakeGateway

TEXT = "Jegyezd meg, hogy szeretem a teát."
DOCUMENT = {
    "request_types": ["MEMORY_UPDATE"],
    "confidence": "HIGH",
    "memory": {"title": "szeretem a teát", "summary": None, "category": "PREFERENCE"},
}


async def test_an_extracted_memory_request_is_executed_by_the_orchestrator() -> None:
    tools = RecordingToolPort()
    generator = CountingGenerator()
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=ModelIntentExtractor(FakeGateway(DOCUMENT)),  # type: ignore[arg-type]
            tools=tools,
            response=generator,
        ),
    )

    result = await brain.handle(TEXT, context())

    # The extractor's output is the shape Step 2 reads.
    assert result.intent is not None
    assert result.intent.request_types == (RequestType.MEMORY_UPDATE,)
    assert Entity(MEMORY_TITLE_KIND, "szeretem a teát") in result.intent.entities
    assert result.intent.required_permissions == frozenset({Capability.LONG_TERM_MEMORY})

    # The orchestrator executed exactly that, once, and answered from it.
    expected_arguments = {"title": "szeretem a teát", "category": "PREFERENCE"}
    assert tools.executed == [("memory.save", expected_arguments)]
    assert result.final_state is BrainState.COMPLETE
    assert result.user_message == "Saved: szeretem a teát"
    assert text_of(list(result.events)) == "Saved: szeretem a teát"
    assert generator.calls == 0

    # And what it executed is what memory.save's own schema accepts.
    [(_, arguments)] = tools.executed
    assert validate(arguments, DEFINITION.parameters) == arguments


async def test_the_streaming_path_consumes_the_same_intent() -> None:
    tools = RecordingToolPort()
    brain = BrainOrchestrator(
        FakePermissions(granted={Capability.LONG_TERM_MEMORY}),  # type: ignore[arg-type]
        BrainPorts(
            intent_extractor=ModelIntentExtractor(FakeGateway(DOCUMENT)),  # type: ignore[arg-type]
            tools=tools,
        ),
    )

    events = [event async for event in brain.stream(TEXT, context())]

    assert len(tools.executed) == 1
    assert text_of(events) == "Saved: szeretem a teát"
