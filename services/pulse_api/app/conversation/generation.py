"""Model-backed response generation.

The adapter between the Brain's :class:`ResponseGenerator` port and the Model
Gateway. It exists so the Brain can produce an answer without knowing a model
exists: ``app.brain`` imports nothing from ``app.model_gateway``, and this
module is injected at startup.

Provider logic stays where it belongs. This translates Pulse's own types into a
``ModelRequest`` and hands back the gateway's already-normalized Brain events.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence

from app.brain.events import BrainEvent
from app.brain.intent import ExecutionContext, Intent
from app.brain.ports import GatheredInformation
from app.conversation.repository import Turn
from app.model_gateway.contracts import Message, ModelRequest
from app.model_gateway.gateway import ModelGateway

#: Pulse's own framing. Kept short: the system prompt is not the place to
#: re-specify the product, and every extra sentence is tokens on every turn.
SYSTEM_PROMPT = (
    "You are Pulse, a voice-first companion. Answer briefly and directly. "
    "Say plainly when you do not know something rather than guessing. "
    "Never claim to have done something you have not done."
)


class ModelResponseGenerator:
    """Turns an approved intent into streamed Brain events."""

    __slots__ = ("_gateway", "_history", "_max_tokens")

    def __init__(
        self,
        gateway: ModelGateway,
        *,
        history: Sequence[Turn] = (),
        max_tokens: int = 1024,
    ) -> None:
        self._gateway = gateway
        self._history = tuple(history)
        self._max_tokens = max_tokens

    async def generate(
        self,
        intent: Intent,
        context: ExecutionContext,
        information: GatheredInformation,
    ) -> AsyncIterator[BrainEvent]:
        """Stream the reply.

        Failures surface as an ``error`` event and never a
        ``response_completed`` -- the gateway guarantees that, and nothing here
        re-adds a completion.
        """
        request = ModelRequest(
            messages=self._build_messages(intent),
            system=SYSTEM_PROMPT,
            max_tokens=self._max_tokens,
        )
        async for event in self._gateway.stream_events(
            request, context.trace_id, response_mode=intent.response_mode.value
        ):
            yield event

    def _build_messages(self, intent: Intent) -> tuple[Message, ...]:
        """Prior turns plus the current goal, in Pulse's own message shape."""
        messages = [
            Message(role=turn.role, content=turn.content)
            for turn in self._history
            if turn.role in ("user", "assistant") and turn.content.strip()
        ]
        if not messages or messages[-1].role != "user":
            messages.append(Message(role="user", content=intent.goal))
        return tuple(messages)


__all__ = ["SYSTEM_PROMPT", "ModelResponseGenerator"]
