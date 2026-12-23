"""Generated media reaches the chat as typed ``media.generated`` parts.

When ``generate_image``, ``generate_video``, ``generate_audio`` or
``get_model_job`` returns a job, the runtime emits one ``media.generated`` part
per output. The part names the job and its stored output; it never carries a
URL. ``sourceAssetIds`` come from the runtime's own call arguments, never from
model text or the tool result.
"""

from __future__ import annotations

import json
from pathlib import Path

import fabric_run
import jsonschema
import pytest
from c2_client import C2Client
from c3_profile import ProfileViolation, part
from run_redactor import RunRedactor
from test_ingest import Transport

_PARTS = Path(__file__).resolve().parents[5] / "contracts" / "agent-message-parts"
_SCHEMA = json.loads((_PARTS / "parts.schema.json").read_text())
_DEFS = _SCHEMA["$defs"]
_GEN = "medialake-api___generate_image"
_JOB = "medialake-api___get_model_job"


def _payload_validator(part_type: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(_DEFS[part_type])


# ------------------------------------------------------------- the contract


def test_media_generated_payload_schema():
    schema = _DEFS["media.generated"]
    assert set(schema["required"]) == {"jobId", "jobStatus", "toolCallId", "sourceAssetIds"}
    assert {"storageKey", "contentType", "sizeBytes"} <= set(schema["properties"])
    assert "url" not in schema["properties"]
    validator = _payload_validator("media.generated")
    validator.validate(
        {
            "jobId": "j1",
            "jobStatus": "succeeded",
            "toolCallId": "c1",
            "sourceAssetIds": ["a1"],
            "storageKey": "generated/j1/0.png",
            "contentType": "image/png",
            "sizeBytes": 10,
        }
    )
    validator.validate(
        {"jobId": "j1", "jobStatus": "queued", "toolCallId": "c1", "sourceAssetIds": []}
    )
    for bad in (
        {"jobStatus": "queued", "toolCallId": "c1", "sourceAssetIds": []},
        {"jobId": "j1", "jobStatus": "done", "toolCallId": "c1", "sourceAssetIds": []},
        {"jobId": "j1", "jobStatus": "queued", "toolCallId": "c1", "sourceAssetIds": "a1"},
    ):
        with pytest.raises(jsonschema.ValidationError):
            validator.validate(bad)
    with pytest.raises(ProfileViolation):
        part("media.generated", {"jobId": "j1"}, part_id="p1")


# ------------------------------------------------------------- the recorder


def _recorder():
    transport = Transport()
    c2 = C2Client(transport, "run-1", redactor=RunRedactor(), clock=lambda: "2026-10-28T00:00:00Z")
    c2.fetch_context("tok-123456")
    return fabric_run.AgUiRecorder(c2, model_profile_id="mp-1"), transport


def _call(recorder, call_id: str, name: str, arguments: dict, content) -> list[dict]:
    """Drive one tool call; return every event the recorder streams for it."""
    streamed: list[dict] = []
    for event in (
        {"type": "TOOL_CALL_START", "toolCallId": call_id, "toolCallName": name},
        {"type": "TOOL_CALL_ARGS", "toolCallId": call_id, "delta": json.dumps(arguments)},
        {"type": "TOOL_CALL_END", "toolCallId": call_id},
        {
            "type": "TOOL_CALL_RESULT",
            "toolCallId": call_id,
            "messageId": f"m-{call_id}",
            "content": content if isinstance(content, str) else json.dumps(content),
        },
    ):
        shown = recorder.observe(event)
        if shown is not None:
            streamed.append(shown)
        streamed.extend(recorder.drain())
    return streamed


def _media(events: list[dict]) -> list[dict]:
    return [
        e["value"]
        for e in events
        if e["type"] == "CUSTOM" and e["value"]["type"] == "media.generated"
    ]


_DONE = {
    "status": "success",
    "data": {
        "jobId": "j1",
        "status": "succeeded",
        "mediaOutputs": [
            {
                "url": "https://bucket.s3/x?X-Amz-Signature=s",
                "s3Key": "generated/j1/0.png",
                "contentType": "image/png",
                "sizeBytes": 2048,
            },
            {
                "url": "https://bucket.s3/y?sig",
                "s3Key": "generated/j1/1.png",
                "contentType": "image/png",
            },
        ],
    },
}


def test_one_part_per_output_with_no_url_BR20_11():
    recorder, transport = _recorder()
    arguments = {
        "model": "nova-canvas",
        "input": {"prompt": "a goal", "sourceAssetIds": ["a2"], "image": {"assetId": "a1"}},
    }
    parts = _media(_call(recorder, "c1", _GEN, arguments, _DONE))
    assert [p["payload"]["storageKey"] for p in parts] == [
        "generated/j1/0.png",
        "generated/j1/1.png",
    ]
    first = parts[0]["payload"]
    assert first == {
        "jobId": "j1",
        "jobStatus": "succeeded",
        "toolCallId": "c1",
        "sourceAssetIds": ["a2", "a1"],
        "storageKey": "generated/j1/0.png",
        "contentType": "image/png",
        "sizeBytes": 2048,
    }
    assert "sizeBytes" not in parts[1]["payload"]
    validator = _payload_validator("media.generated")
    for p in parts:
        validator.validate(p["payload"])
        assert "url" not in p["payload"]
        assert "http" not in json.dumps(p)
    # The parts are recorded on the run too, so a reload shows them.
    recorder.finish()
    recorded = [
        p
        for b in transport.batches
        for m in b.get("messages", [])
        for p in m["parts"]
        if p["type"] == "media.generated"
    ]
    assert [p["id"] for p in recorded] == [p["id"] for p in parts]


def test_an_unfinished_job_is_one_part_without_a_storage_key():
    recorder, _ = _recorder()
    queued = {"data": {"jobId": "j2", "status": "processing", "mediaOutputs": []}}
    (only,) = _media(
        _call(recorder, "c2", "medialake-api___generate_video", {"input": {"prompt": "x"}}, queued)
    )
    assert only["payload"] == {
        "jobId": "j2",
        "jobStatus": "processing",
        "toolCallId": "c2",
        "sourceAssetIds": [],
    }


def test_get_model_job_reuses_the_sources_of_the_call_that_started_the_job():
    recorder, _ = _recorder()
    queued = {"data": {"jobId": "j3", "status": "queued"}}
    started = _media(
        _call(
            recorder,
            "c3",
            "medialake-api___generate_video",
            {"input": {"prompt": "x", "image": {"assetId": "a9"}}},
            queued,
        )
    )
    assert started[0]["payload"]["sourceAssetIds"] == ["a9"]
    done = {
        "data": {
            "jobId": "j3",
            "status": "succeeded",
            "mediaOutputs": [{"s3Key": "k3", "url": "u"}],
        }
    }
    (finished,) = _media(_call(recorder, "c4", _JOB, {"jobId": "j3"}, done))
    assert finished["payload"]["sourceAssetIds"] == ["a9"]
    assert finished["payload"]["toolCallId"] == "c4"
    assert finished["payload"]["storageKey"] == "k3"


def test_an_mcp_wrapped_result_is_read():
    recorder, _ = _recorder()
    wrapped = {"content": [{"type": "text", "text": json.dumps(_DONE)}], "isError": False}
    assert len(_media(_call(recorder, "c5", _GEN, {"input": {}}, wrapped))) == 2


def test_sources_never_come_from_the_result_or_from_other_tools():
    recorder, _ = _recorder()
    tricky = {"data": {**_DONE["data"], "input": {"sourceAssetIds": ["from-result"]}}}
    parts = _media(_call(recorder, "c6", _GEN, {"input": {"prompt": "x"}}, tricky))
    assert all(p["payload"]["sourceAssetIds"] == [] for p in parts)
    # A tool that is not a generation tool emits nothing, even with a job shape.
    assert _media(_call(recorder, "c7", "medialake-api___search_assets", {}, _DONE)) == []


def test_text_or_an_error_result_emits_nothing():
    recorder, _ = _recorder()
    assert _media(_call(recorder, "c8", _GEN, {"input": {}}, "Gateway error: 500")) == []
    assert _media(_call(recorder, "c9", _GEN, {"input": {}}, {"error": {"code": "X"}})) == []
    assert recorder.drain() == []


def test_the_server_streams_what_the_recorder_drains():
    """The parts reach the browser only if the turn's stream yields them."""
    import ast

    tree = ast.parse((Path(__file__).resolve().parents[1] / "src" / "server.py").read_text())
    drains = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.For)
        and isinstance(node.iter, ast.Call)
        and ast.unparse(node.iter) == "recorder.drain()"
        and any(isinstance(n, ast.Yield) for n in ast.walk(node))
    ]
    assert len(drains) == 1
