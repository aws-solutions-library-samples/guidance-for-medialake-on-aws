"""MemoryGateway.delete_actor_events tests.

The deprovision eraser deletes every AgentCore Memory event for each of the
tenant's actors. ``delete_actor_events`` enumerates the actor's sessions
(``list_sessions``), then each session's events (``list_events``), and deletes
each (``delete_event``). Exercised with a botocore ``Stubber`` so the exact
request/response shapes are asserted without AWS.
"""

from __future__ import annotations

from datetime import datetime

import boto3
import infra.memory_gateway as mg  # noqa: E402
from botocore.stub import Stubber

_CREATED_AT = datetime(2026, 1, 1)


def _event(actor_id, session_id, event_id, memory_id="memory-abc123"):
    return {
        "memoryId": memory_id,
        "actorId": actor_id,
        "sessionId": session_id,
        "eventId": event_id,
        "eventTimestamp": _CREATED_AT,
        "payload": [],
    }


def _gateway():
    gw = mg.MemoryGateway(memory_id="memory-abc123", region="us-east-1")
    client = boto3.client("bedrock-agentcore", region_name="us-east-1")
    gw._client = client
    return gw, client


def test_delete_actor_events_deletes_every_event(aws):
    gw, client = _gateway()
    actor_id = mg.MemoryGateway.build_actor_id("t-1", "u-1")
    with Stubber(client) as stub:
        # One session for the actor.
        stub.add_response(
            "list_sessions",
            {
                "sessionSummaries": [
                    {"sessionId": "s-1", "actorId": actor_id, "createdAt": _CREATED_AT}
                ]
            },
            {"memoryId": "memory-abc123", "actorId": actor_id, "maxResults": 100},
        )
        # Two events in that session.
        stub.add_response(
            "list_events",
            {"events": [_event(actor_id, "s-1", "e-1"), _event(actor_id, "s-1", "e-2")]},
            {
                "memoryId": "memory-abc123",
                "actorId": actor_id,
                "sessionId": "s-1",
                "includePayloads": False,
                "maxResults": 100,
            },
        )
        stub.add_response(
            "delete_event",
            {"eventId": "e-1"},
            {
                "memoryId": "memory-abc123",
                "actorId": actor_id,
                "sessionId": "s-1",
                "eventId": "e-1",
            },
        )
        stub.add_response(
            "delete_event",
            {"eventId": "e-2"},
            {
                "memoryId": "memory-abc123",
                "actorId": actor_id,
                "sessionId": "s-1",
                "eventId": "e-2",
            },
        )
        deleted = gw.delete_actor_events("t-1", "u-1")
        assert deleted == 2
        stub.assert_no_pending_responses()


def test_delete_actor_events_pages_sessions_and_events(aws):
    gw, client = _gateway()
    actor_id = mg.MemoryGateway.build_actor_id("t-1", "u-1")
    with Stubber(client) as stub:
        stub.add_response(
            "list_sessions",
            {
                "sessionSummaries": [
                    {"sessionId": "s-1", "actorId": actor_id, "createdAt": _CREATED_AT}
                ],
                "nextToken": "n1",
            },
            {"memoryId": "memory-abc123", "actorId": actor_id, "maxResults": 100},
        )
        stub.add_response(
            "list_sessions",
            {
                "sessionSummaries": [
                    {"sessionId": "s-2", "actorId": actor_id, "createdAt": _CREATED_AT}
                ]
            },
            {
                "memoryId": "memory-abc123",
                "actorId": actor_id,
                "maxResults": 100,
                "nextToken": "n1",
            },
        )
        # s-1: one page, one event.
        stub.add_response(
            "list_events",
            {"events": [_event(actor_id, "s-1", "e-1")]},
            {
                "memoryId": "memory-abc123",
                "actorId": actor_id,
                "sessionId": "s-1",
                "includePayloads": False,
                "maxResults": 100,
            },
        )
        stub.add_response(
            "delete_event",
            {"eventId": "e-1"},
            {
                "memoryId": "memory-abc123",
                "actorId": actor_id,
                "sessionId": "s-1",
                "eventId": "e-1",
            },
        )
        # s-2: one event.
        stub.add_response(
            "list_events",
            {"events": [_event(actor_id, "s-2", "e-2")]},
            {
                "memoryId": "memory-abc123",
                "actorId": actor_id,
                "sessionId": "s-2",
                "includePayloads": False,
                "maxResults": 100,
            },
        )
        stub.add_response(
            "delete_event",
            {"eventId": "e-2"},
            {
                "memoryId": "memory-abc123",
                "actorId": actor_id,
                "sessionId": "s-2",
                "eventId": "e-2",
            },
        )
        deleted = gw.delete_actor_events("t-1", "u-1")
        assert deleted == 2
        stub.assert_no_pending_responses()


def test_delete_actor_events_no_memory_id_is_zero(aws):
    gw = mg.MemoryGateway(memory_id="", region="us-east-1")
    assert gw.delete_actor_events("t-1", "u-1") == 0


def test_delete_actor_events_empty_actor(aws):
    gw, client = _gateway()
    actor_id = mg.MemoryGateway.build_actor_id("t-1", "u-9")
    with Stubber(client) as stub:
        stub.add_response(
            "list_sessions",
            {"sessionSummaries": []},
            {"memoryId": "memory-abc123", "actorId": actor_id, "maxResults": 100},
        )
        assert gw.delete_actor_events("t-1", "u-9") == 0
        stub.assert_no_pending_responses()
