"""``events_to_messages`` must preserve content blocks, not flatten them to text.

The bug this pins: ``AgentCoreMemorySessionManager`` does not store text. It
JSON-serialises the whole Strands ``SessionMessage`` into the conversational
event's ``text`` field, and ``SessionMessage.message`` is a full Bedrock Converse
message — ``text``, ``toolUse``, ``toolResult``, ``image``. The old parser joined
only the ``text`` blocks and then dropped any message left with no text, which is
exactly the message carrying a tool result. Whole turns vanished from history.

Payloads below are the real shapes taken from the live ``m2_dev_interface_agent``
memory, trimmed. Notably a ``toolResult`` arrives on a **user** message — that is
how Converse represents it — and the tool's own payload is a JSON string nested
inside ``toolResult.content[].text``.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

# The agents Lambda uses bare imports (`from infra.memory_gateway import ...`), so the
# package roots go on the path the way the runtime has them. Same convention as
# tests/agents/unit/conftest.py, inlined here because this is a pure parser test and
# does not need that harness's moto/DynamoDB setup.
_BACKEND = Path(__file__).resolve().parents[3]
for _path in (str(_BACKEND / "src" / "agents" / "api"), str(_BACKEND / "src" / "agents")):
    if _path not in sys.path:
        sys.path.insert(0, _path)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from infra.memory_gateway import MemoryGateway  # noqa: E402

TS = datetime(2026, 9, 1, 17, 52, 17, tzinfo=UTC)


def _event(session_message: dict, role: str, event_id: str = "ev-1") -> dict:
    """One conversational event as the session manager writes it."""
    return {
        "eventId": event_id,
        "eventTimestamp": TS,
        "payload": [
            {
                "conversational": {
                    "role": role.upper(),
                    "content": {"text": json.dumps(session_message)},
                }
            }
        ],
    }


def _session_message(role: str, content: list[dict], message_id: int = 0) -> dict:
    return {
        "message": {"role": role, "content": content},
        "message_id": message_id,
        "created_at": TS.isoformat(),
        "updated_at": TS.isoformat(),
    }


TOOL_RESULT_PAYLOAD = json.dumps(
    {
        "data": {
            "jobId": "b402a167ee366205a659cc42d37180f1",
            "status": "succeeded",
            "mediaOutputs": [
                {
                    "url": "https://example/presigned-and-now-expired",
                    "s3Key": "generated/img.png",
                    "contentType": "image/png",
                }
            ],
        }
    }
)


class TestToolBlocksSurvive:
    def test_a_tool_use_block_is_returned(self):
        event = _event(
            _session_message(
                "assistant",
                [
                    {"text": "Generating that now."},
                    {
                        "toolUse": {
                            "toolUseId": "tooluse_abc",
                            "name": "generate_image",
                            "input": {"prompt": "a lighthouse"},
                        }
                    },
                ],
            ),
            "assistant",
        )
        [message] = MemoryGateway.events_to_messages([event])
        kinds = [next(iter(b)) for b in message["content"]]
        assert kinds == ["text", "toolUse"]
        assert message["content"][1]["toolUse"]["name"] == "generate_image"

    def test_a_tool_only_message_is_not_dropped(self):
        # The one that mattered: no text at all, so the old `if text:` guard skipped
        # it — and it is the message carrying the generated media reference.
        event = _event(
            _session_message(
                "user",
                [
                    {
                        "toolResult": {
                            "status": "success",
                            "toolUseId": "tooluse_abc",
                            "content": [{"text": TOOL_RESULT_PAYLOAD}],
                        }
                    }
                ],
            ),
            "user",
        )
        messages = MemoryGateway.events_to_messages([event])
        assert len(messages) == 1, "a tool-only message must survive"
        assert next(iter(messages[0]["content"][0])) == "toolResult"

    def test_the_media_reference_is_reachable(self):
        # What the card needs: the job id and the s3 key. The presigned url in there
        # is stale by definition, which is why the card re-hydrates from the job.
        event = _event(
            _session_message(
                "user",
                [
                    {
                        "toolResult": {
                            "status": "success",
                            "toolUseId": "t1",
                            "content": [{"text": TOOL_RESULT_PAYLOAD}],
                        }
                    }
                ],
            ),
            "user",
        )
        [message] = MemoryGateway.events_to_messages([event])
        blob = json.dumps(message["content"])
        assert "b402a167ee366205a659cc42d37180f1" in blob
        assert "generated/img.png" in blob


class TestBackwardCompatibility:
    def test_text_is_still_provided_alongside_blocks(self):
        # Callers that only want prose (titles, summaries) must keep working, which
        # is what makes this additive rather than breaking.
        event = _event(
            _session_message("assistant", [{"text": "Hello"}, {"text": "world"}]), "assistant"
        )
        [message] = MemoryGateway.events_to_messages([event])
        assert message["text"] == "Hello world"
        assert len(message["content"]) == 2

    def test_a_plain_text_event_still_parses(self):
        # Events written by create_event carry prose, not a SessionMessage.
        event = {
            "eventId": "ev-2",
            "eventTimestamp": TS,
            "payload": [{"conversational": {"role": "USER", "content": {"text": "just prose"}}}],
        }
        [message] = MemoryGateway.events_to_messages([event])
        assert message["content"] == [{"text": "just prose"}]
        assert message["text"] == "just prose"

    def test_the_role_comes_from_the_session_message(self):
        # The envelope role and the inner role can disagree; the inner one is right.
        event = _event(_session_message("assistant", [{"text": "hi"}]), "user")
        [message] = MemoryGateway.events_to_messages([event])
        assert message["role"] == "assistant"


class TestWhatMustStillBeSkipped:
    def test_agent_state_snapshots_are_not_turns(self):
        # State shares the blob channel with oversized messages. Roughly half the
        # events in a live session are these; surfacing them would put JSON blobs in
        # the transcript.
        event = {
            "eventId": "ev-3",
            "eventTimestamp": TS,
            "payload": [
                {
                    "blob": json.dumps(
                        {
                            "agent_id": "default",
                            "state": {"agui_context": []},
                            "conversation_manager_state": {"__name__": "SlidingWindow"},
                        }
                    )
                }
            ],
        }
        assert MemoryGateway.events_to_messages([event]) == []

    def test_an_oversized_message_blob_is_parsed(self):
        # Above CONVERSATIONAL_MAX_SIZE the manager writes the message as a blob.
        event = {
            "eventId": "ev-4",
            "eventTimestamp": TS,
            "payload": [{"blob": json.dumps(_session_message("assistant", [{"text": "big"}]))}],
        }
        [message] = MemoryGateway.events_to_messages([event])
        assert message["text"] == "big"

    def test_an_empty_message_yields_nothing(self):
        event = _event(_session_message("assistant", []), "assistant")
        assert MemoryGateway.events_to_messages([event]) == []

    def test_unparseable_payloads_do_not_raise(self):
        event = {"eventId": "ev-5", "eventTimestamp": TS, "payload": ["not json", 42, None]}
        assert MemoryGateway.events_to_messages([event]) == []
