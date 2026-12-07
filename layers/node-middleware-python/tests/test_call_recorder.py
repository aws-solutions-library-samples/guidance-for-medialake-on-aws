"""Outbound-call recording: what a node sent and what came back, safely.

Covers the recorder itself (redaction, bounds, the active window), each capture
point (AWS SDK, ctx.http, the Models client), and the middleware persisting
``calls.json`` as the step's ``calls`` document on success and on failure.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from medialake_node_core import call_recorder
from medialake_node_core.http_client import HttpClient
from medialake_node_core.models import ModelsClient
from node_middleware import NodeContext, NodeInput, NodePermanentError, node_handler

from .conftest import INSTANCE_ID, seed_input
from .test_lineage_events import _read_s3_json, _Recorder, recorder  # noqa: F401 — fixture

PRESIGNED = (
    "https://bucket.s3.amazonaws.com/a.mp4?X-Amz-Algorithm=AWS4-HMAC-SHA256"
    "&X-Amz-Credential=AKIA%2F20260101&X-Amz-Signature=deadbeef&X-Amz-Security-Token=tok"
)


@pytest.fixture(autouse=True)
def _clean():
    call_recorder.stop()
    yield
    call_recorder.stop()


# ---------------------------------------------------------------------------
# The recorder
# ---------------------------------------------------------------------------


class _Stream:
    """A read-only stream, like botocore's StreamingBody."""

    def read(self, *_: Any) -> bytes:  # pragma: no cover — must never be called
        raise AssertionError("the recorder read a stream")


class TestRecorder:
    def test_nothing_is_recorded_outside_a_recording(self):
        call_recorder.record(kind="http", target="x", operation="GET")
        assert call_recorder.stop() is None

    def test_a_presigned_url_loses_its_signature_everywhere(self):
        call_recorder.start()
        call_recorder.record(
            kind="models",
            target=PRESIGNED,
            operation="POST /v1/transcribe",
            request={"body": {"audioUrl": PRESIGNED, "nested": [{"u": PRESIGNED}]}},
        )
        doc = json.dumps(call_recorder.stop())
        assert "deadbeef" not in doc and "AKIA" not in doc and "=tok" not in doc
        assert "X-Amz-Signature=REDACTED" in doc
        assert "https://bucket.s3.amazonaws.com/a.mp4" in doc  # still says WHAT was fetched

    def test_resolved_secrets_become_their_reference(self):
        call_recorder.start({"sk-live-123": "secret://OPENAI_KEY"})
        call_recorder.record(
            kind="http", target="https://api", operation="POST", request={"body": "key sk-live-123"}
        )
        doc = json.dumps(call_recorder.stop())
        assert "sk-live-123" not in doc and "secret://OPENAI_KEY" in doc

    def test_credential_keys_are_redacted_whatever_their_value(self):
        call_recorder.start()
        call_recorder.record(
            kind="http",
            target="t",
            operation="POST",
            request={"password": "hunter2", "Authorization": "Bearer x"},
        )
        req = call_recorder.stop()["calls"][0]["request"]
        assert req == {"password": "REDACTED", "Authorization": "REDACTED"}

    def test_a_secrets_manager_payload_is_redacted(self):
        call_recorder.start()
        call_recorder.record(
            kind="aws",
            target="secretsmanager (us-east-1)",
            operation="GetSecretValue",
            response={"Name": "n", "SecretString": '{"apiKey":"k-123456"}', "SecretBinary": b"x"},
        )
        resp = call_recorder.stop()["calls"][0]["response"]
        assert resp == {"Name": "n", "SecretString": "REDACTED", "SecretBinary": "REDACTED"}

    def test_only_allowlisted_headers_are_kept(self):
        kept = call_recorder.headers(
            {
                "Authorization": "AWS4 …",
                "X-Amz-Security-Token": "t",
                "Content-Type": "application/json",
                "x-amzn-RequestId": "r",
            }
        )
        assert kept == {"Content-Type": "application/json", "x-amzn-RequestId": "r"}

    def test_bytes_streams_and_long_strings_are_summarised(self):
        call_recorder.start()
        call_recorder.record(
            kind="aws",
            target="s3",
            operation="PutObject",
            request={
                "Body": b"\x00" * 1000,
                "Long": "x" * (call_recorder.MAX_STRING_CHARS + 10),
                "S": _Stream(),
            },
        )
        req = call_recorder.stop()["calls"][0]["request"]
        assert req["Body"] == "<1000 bytes>"
        assert "truncated" in req["Long"]
        assert req["S"].startswith("<stream")

    def test_calls_beyond_the_cap_are_counted_not_kept(self, monkeypatch):
        monkeypatch.setattr(call_recorder, "MAX_CALLS", 3)
        call_recorder.start()
        for i in range(5):
            call_recorder.record(kind="http", target=f"u{i}", operation="GET")
        doc = call_recorder.stop()
        assert len(doc["calls"]) == 3 and doc["omitted"] == 2 and doc["count"] == 5

    def test_the_kill_switch_turns_recording_off(self, monkeypatch):
        monkeypatch.setenv("MEDIALAKE_RECORD_CALLS", "off")
        call_recorder.start()
        call_recorder.record(kind="http", target="x", operation="GET")
        assert call_recorder.stop() is None

    def test_recording_never_raises(self):
        call_recorder.start()

        class Boom:
            def __str__(self):
                raise RuntimeError("nope")

        call_recorder.record(kind="http", target="x", operation="GET", request={"v": Boom()})
        call_recorder.stop()  # no exception reached the caller


class TestFilters:
    @staticmethod
    def _drop_text(entry: dict[str, Any]) -> dict[str, Any]:
        response = entry.get("response")
        if isinstance(response, dict) and "text" in response:
            entry["response"] = {**response, "text": "<omitted>"}
        return entry

    def test_a_filter_rewrites_calls_recorded_before_and_after_it(self):
        call_recorder.start()
        call_recorder.record(kind="aws", target="t", operation="A", response={"text": "EARLY"})
        call_recorder.add_filter(self._drop_text)
        call_recorder.record(kind="aws", target="t", operation="B", response={"text": "LATE"})
        doc = call_recorder.stop()
        assert [c["operation"] for c in doc["calls"]] == ["A", "B"]
        assert [c["response"]["text"] for c in doc["calls"]] == ["<omitted>", "<omitted>"]

    def test_a_failing_filter_drops_the_request_and_response(self):
        def boom(_entry):
            raise RuntimeError("nope")

        call_recorder.start()
        call_recorder.add_filter(boom)
        call_recorder.add_filter(lambda _entry: None)  # not a dict: dropped as well
        call_recorder.record(
            kind="aws", target="t", operation="A", request={"q": "SECRET"}, response="SECRET"
        )
        (call,) = call_recorder.stop()["calls"]
        assert call["operation"] == "A" and "SECRET" not in json.dumps(call)

    def test_a_filter_outside_a_recording_is_a_no_op(self):
        call_recorder.add_filter(self._drop_text)
        call_recorder.start()
        call_recorder.record(kind="aws", target="t", operation="A", response={"text": "KEPT"})
        assert call_recorder.stop()["calls"][0]["response"]["text"] == "KEPT"


# ---------------------------------------------------------------------------
# Capture points
# ---------------------------------------------------------------------------


class TestAwsSdkCapture:
    def test_every_sdk_call_in_the_window_is_recorded_with_its_response(self, s3_client):
        from .conftest import CONTENT_BUCKET

        call_recorder.start()
        s3 = boto3.client("s3", region_name="us-east-1")  # a client made INSIDE the window
        s3.put_object(Bucket=CONTENT_BUCKET, Key="k.txt", Body=b"hello")
        s3_client.head_object(Bucket=CONTENT_BUCKET, Key="k.txt")  # a client made BEFORE it
        with pytest.raises(Exception):
            s3.head_object(Bucket=CONTENT_BUCKET, Key="missing")
        calls = call_recorder.stop()["calls"]
        ops = [(c["kind"], c["operation"]) for c in calls]
        assert ops == [("aws", "PutObject"), ("aws", "HeadObject"), ("aws", "HeadObject")]
        assert calls[0]["request"]["Body"] == "<5 bytes>"
        assert calls[1]["status"] == 200 and calls[1]["response"]["ContentLength"] == 5
        assert calls[2]["status"] == 404 and "error" in calls[2]

    def test_sdk_calls_outside_the_window_are_not_recorded(self, s3_client):
        from .conftest import CONTENT_BUCKET

        call_recorder.install_boto_hook()
        s3_client.list_objects_v2(Bucket=CONTENT_BUCKET)
        call_recorder.start()
        assert call_recorder.stop()["calls"] == []


class TestHttpCapture:
    def test_ctx_http_records_each_attempt(self, monkeypatch):
        import requests

        responses = [
            MagicMock(status_code=503, headers={"Retry-After": "1"}, content=b'{"error":"busy"}'),
            MagicMock(
                status_code=200,
                headers={"Content-Type": "application/json"},
                content=b'{"ok":true}',
            ),
        ]
        monkeypatch.setattr(requests, "request", lambda *a, **k: responses.pop(0))
        # A signed call must name a Media Lake host (http_client's signing guard).
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://svc.example/v1")
        client = HttpClient(correlation_id="c-1", max_retries=1)
        monkeypatch.setattr(client, "_sleep", lambda s: None)
        monkeypatch.setattr(
            client, "_sign_headers", lambda m, u, d, h, **kw: {**h, "Authorization": "AWS4 secret"}
        )
        call_recorder.start()
        client.post("https://svc.example/v1/things", json={"a": 1})
        calls = call_recorder.stop()["calls"]
        assert [c["status"] for c in calls] == [503, 200]
        assert calls[1]["request"]["body"] == {"a": 1} and calls[1]["response"]["body"] == {
            "ok": True
        }
        assert "Authorization" not in calls[1]["request"]["headers"]


class TestModelsCapture:
    def test_a_model_call_records_the_request_sent_and_the_answer(self):
        resp = MagicMock(
            status_code=200, headers={}, json=lambda: {"data": {"jobId": "j1"}, "meta": {}}
        )
        client = ModelsClient(
            base_url="https://models.example",
            tenant_id="t",
            correlation_id="c",
            request_fn=lambda *a, **k: resp,
        )
        client._signed_headers = lambda *a, **k: {
            "Authorization": "AWS4 x",
            "Content-Type": "application/json",
        }
        call_recorder.start()
        client._request(
            "POST", "/v1/invoke", {"model": "fal/fal-ai/wizper", "input": {"audioUrl": PRESIGNED}}
        )
        [call] = call_recorder.stop()["calls"]
        assert call["kind"] == "models" and call["operation"] == "POST /v1/invoke"
        assert call["request"]["body"]["model"] == "fal/fal-ai/wizper"
        assert "deadbeef" not in json.dumps(call)
        assert call["response"]["body"]["data"]["jobId"] == "j1"
        assert call["request"]["headers"] == {"Content-Type": "application/json"}


# ---------------------------------------------------------------------------
# The middleware persists calls.json
# ---------------------------------------------------------------------------


class TestPersisted:
    def test_calls_json_is_written_and_reported_on_success(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,  # noqa: F811
    ) -> None:
        from .conftest import CONTENT_BUCKET

        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            boto3.client("s3", region_name="us-east-1").list_objects_v2(Bucket=CONTENT_BUCKET)
            return {}

        execute(base_event, lambda_context)
        uri = (recorder.completed[0].document_uris or {})["calls"]
        assert uri.endswith(f"nodes/{INSTANCE_ID}/calls.json")
        doc = _read_s3_json(s3_client, uri)
        assert doc["schema"] == call_recorder.SCHEMA
        # Only the handler's call — none of the middleware's own reads/writes.
        assert [c["operation"] for c in doc["calls"]] == ["ListObjectsV2"]

    def test_calls_json_is_written_on_failure_too(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,  # noqa: F811
    ) -> None:
        from .conftest import CONTENT_BUCKET

        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            boto3.client("s3", region_name="us-east-1").list_objects_v2(Bucket=CONTENT_BUCKET)
            raise NodePermanentError("the model said no")

        with pytest.raises(Exception):
            execute(base_event, lambda_context)
        assert "calls" in (recorder.completed[0].document_uris or {})

    def test_no_calls_means_no_document(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,  # noqa: F811
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)
        assert "calls" not in (recorder.completed[0].document_uris or {})


@pytest.mark.parametrize("key", ["task_token", "taskToken", "TaskToken"])
def test_a_step_functions_task_token_is_redacted(key: str) -> None:
    """Seen live: wait-for-callback's pending-jobs PutItem put the token in calls.json."""
    item = {
        "TableName": "pending-jobs",
        "Item": {"PK": {"S": "TENANT#t"}, key: {"S": "AQCkAAAAKgAAAAMtoken"}},
    }
    out = call_recorder.sanitize(item)
    assert out["Item"][key] == "REDACTED"
    assert out["Item"]["PK"] == {"S": "TENANT#t"}
    assert "AQCkAAAAKgAAAAMtoken" not in json.dumps(out)
