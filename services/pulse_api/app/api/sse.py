"""Server-sent event encoding.

The transport half of the streaming contract. The events themselves are defined
in ``app.brain.events`` and produced by the Brain; this module only writes them
down. TASK 09 will write the same events over WebSocket, and neither transport
invents one.

Format per event:

    event: text_delta
    data: {"trace_id": "...", "text": "hello"}

The named ``event:`` field lets a browser ``EventSource`` dispatch by type
without parsing the body first.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from app.brain.events import BrainEvent

#: Sent periodically so proxies do not close an idle connection. A comment line
#: is ignored by every SSE client, which is exactly what a keep-alive should be.
KEEPALIVE = ": keep-alive\n\n"

SSE_MEDIA_TYPE = "text/event-stream"

#: Headers that stop intermediaries buffering or caching a live stream.
SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def encode(event: BrainEvent) -> str:
    """Render one event as an SSE frame."""
    payload = {"trace_id": event.trace_id, **event.payload}
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return f"event: {event.type.value}\ndata: {body}\n\n"


async def encode_stream(events: AsyncIterator[BrainEvent]) -> AsyncIterator[str]:
    """Encode a stream of events as SSE frames."""
    async for event in events:
        yield encode(event)


__all__ = ["KEEPALIVE", "SSE_HEADERS", "SSE_MEDIA_TYPE", "encode", "encode_stream"]
