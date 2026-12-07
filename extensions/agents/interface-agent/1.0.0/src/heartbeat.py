"""The chat stream's keepalive (Gap 5;, 4).

A long tool call leaves the AG-UI stream silent, and a proxy or browser can idle
the connection out before the next event. :func:`keepalive` passes a stream's
events through unchanged and, whenever the stream has been silent for
``interval`` seconds, sends a ``CUSTOM`` event named ``medialake.heartbeat``
(a C3 amendment). The heartbeat carries nothing, is not recorded on the run, and
the browser drops it.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

#: under 30 seconds, with room for the first proxy's idle limit.
INTERVAL_SECONDS = 25.0

HEARTBEAT = "medialake.heartbeat"


def heartbeat_event() -> dict[str, Any]:
    return {"type": "CUSTOM", "name": HEARTBEAT, "value": {}}


async def keepalive(
    source: AsyncIterator[dict[str, Any]], *, interval: float = INTERVAL_SECONDS
) -> AsyncIterator[dict[str, Any]]:
    """``source``'s events, with a heartbeat after each ``interval`` of silence."""
    iterator = source.__aiter__()
    pending: asyncio.Task | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(iterator.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield heartbeat_event()
                continue
            task, pending = pending, None
            try:
                event = task.result()
            except StopAsyncIteration:
                return
            yield event
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await pending
