"""Gap 5: a keepalive during long tool calls.

Decided 2026-11-07 (4): while a turn's stream is silent (a long tool call), the
runtime sends a CUSTOM event named ``medialake.heartbeat`` every 25 seconds, so
no proxy or browser idles the connection out. It is a C3 amendment: the profile
allows exactly two CUSTOM names, ``ml.part`` and ``medialake.heartbeat``. A
heartbeat carries nothing, is not recorded on the run, and the browser drops it.
"""

from __future__ import annotations

import asyncio
import inspect

import c3_profile
import heartbeat
import pytest


async def _collect(source, interval):
    return [ev async for ev in heartbeat.keepalive(source, interval=interval)]


def test_a_silent_stream_gets_heartbeats():
    async def slow():
        yield {"type": "RUN_STARTED"}
        await asyncio.sleep(0.23)
        yield {"type": "RUN_FINISHED"}

    events = asyncio.run(_collect(slow(), 0.05))
    assert events[0] == {"type": "RUN_STARTED"} and events[-1] == {"type": "RUN_FINISHED"}
    beats = [e for e in events if e.get("name") == "medialake.heartbeat"]
    assert 3 <= len(beats) <= 5
    assert beats[0] == {"type": "CUSTOM", "name": "medialake.heartbeat", "value": {}}


def test_a_busy_stream_gets_none():
    async def quick():
        for i in range(5):
            yield {"type": "TEXT_MESSAGE_CONTENT", "delta": str(i)}

    events = asyncio.run(_collect(quick(), 0.5))
    assert all(e.get("name") != "medialake.heartbeat" for e in events) and len(events) == 5


def test_an_error_in_the_stream_still_raises():
    async def broken():
        yield {"type": "RUN_STARTED"}
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        asyncio.run(_collect(broken(), 0.05))


def test_the_default_interval_is_25_seconds():
    assert heartbeat.INTERVAL_SECONDS == 25.0


def test_c3_allows_the_heartbeat_and_nothing_else_new():
    assert c3_profile.check_event(heartbeat.heartbeat_event())
    with pytest.raises(c3_profile.ProfileViolation):
        c3_profile.check_event({"type": "CUSTOM", "name": "medialake.other", "value": {}})


def test_the_chat_stream_is_kept_alive():
    import server

    assert "keepalive(" in inspect.getsource(server)
