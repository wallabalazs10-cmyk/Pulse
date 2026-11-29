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
from datetime import datetime
from typing import Final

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

#: English weekday names. Spelled out here rather than taken from ``strftime``,
#: which follows the server's locale.
_WEEKDAYS: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

#: Headings for material the Brain gathered. They label sections rather than
#: instructing the model about them: the material arrives already fenced by
#: ``app.security.injection`` at the port that produced it, and a competing
#: set of instructions here would weaken that fence rather than reinforce it.
_CONTEXT_HEADING = "Conversation context:"
_MEMORY_HEADING = "What you remember about this person:"
_KNOWLEDGE_HEADING = "Looked up just now:"
_CONVERSATION_HEADING = "Excerpts of this person's recent conversations with you:"

#: Said once when something this turn required could not be provided. Only
#: emitted alongside material that *was* gathered -- see
#: :func:`_build_system_prompt` for why.
_UNAVAILABLE_NOTE = (
    "Some of what this turn needed could not be retrieved ({names}). "
    "Answer with what is here and do not imply you saw more."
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
            system=_build_system_prompt(information, context.local_time),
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


def _local_date_line(local_time: datetime | None) -> str | None:
    """The person's own date, or ``None`` when their phone did not report one.

    Date and weekday only, never the clock. This prompt is cached, and a time
    would change it every minute; a date changes it once a day. The offset says
    which day that is for the person, since the server runs in UTC.
    """
    if local_time is None:
        return None
    offset = local_time.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "-" if minutes < 0 else "+"
    hours, rest = divmod(abs(minutes), 60)
    return (
        f"The person's local date: {_WEEKDAYS[local_time.weekday()]}, "
        f"{local_time:%Y-%m-%d} (UTC{sign}{hours:02d}:{rest:02d})."
    )


def _build_system_prompt(
    information: GatheredInformation, local_time: datetime | None = None
) -> str:
    """Pulse's framing, plus whatever the Brain actually gathered.

    Gathered material goes in the system prompt rather than the transcript so
    the message list stays a faithful record of what was said. Inventing a
    user or assistant turn to carry recalled memories would put words in
    someone's mouth, and the next turn's history would replay them as if they
    had been spoken.

    When nothing was gathered the result is :data:`SYSTEM_PROMPT` itself,
    unchanged. That is what keeps this inert until a real port is wired: with
    the null ports the Brain runs with today, every turn takes this path and
    produces exactly the request it produced before.

    ``unavailable`` is reported only when something else *was* gathered. On
    its own it says a capability has not been built yet, which is true of
    every turn today and tells the model nothing it can act on; alongside real
    material it says this answer is working from a partial picture, which it
    can.
    """
    sections: list[str] = []
    date_line = _local_date_line(local_time)

    summary = (information.context_summary or "").strip()
    if summary:
        sections.append(f"{_CONTEXT_HEADING}\n{summary}")

    for heading, items in (
        (_MEMORY_HEADING, information.memories),
        (_KNOWLEDGE_HEADING, information.knowledge),
        (_CONVERSATION_HEADING, information.conversation),
    ):
        kept = [item.strip() for item in items if item and item.strip()]
        if kept:
            body = "\n".join(f"- {item}" for item in kept)
            sections.append(f"{heading}\n{body}")

    if not sections:
        return SYSTEM_PROMPT if date_line is None else f"{SYSTEM_PROMPT}\n\n{date_line}"

    if information.unavailable:
        names = ", ".join(sorted(str(name) for name in information.unavailable))
        sections.append(_UNAVAILABLE_NOTE.format(names=names))

    head = [SYSTEM_PROMPT] if date_line is None else [SYSTEM_PROMPT, date_line]
    return "\n\n".join([*head, *sections])


__all__ = ["SYSTEM_PROMPT", "ModelResponseGenerator"]
