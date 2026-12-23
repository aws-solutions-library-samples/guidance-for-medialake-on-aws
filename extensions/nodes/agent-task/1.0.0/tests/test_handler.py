"""agent-task: the task start, the runtime invoke, and the recorded calls.

The node sends TaskRunRequest to POST /agents/tasks signed for execute-api, with
Idempotency-Key pipeline-{executionId}-{nodeRunId}; then invokes the runtime the
answer names, signed for bedrock-agentcore with no Media Lake headers, with the
payload {runId} only. Both are single attempts, because both start work.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import handler
import pytest
from medialake_node_core import call_recorder
from medialake_node_core.http_client import HttpClient

RUNTIME_ARN = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/m2_dev_workflow_agent"
SESSION = "s" * 40

CTX = {
    "tenant_id": "t-1",
    "execution_id": "exec-1",
    "execution_arn": "arn:aws:states:us-east-1:123456789012:execution:m2-dev-p-1:exec-1",
    "instance_id": "n_agent",
    "pipeline_id": "p-1",
    "data_bucket": "data-bucket",
    "execution_prefix": "executions/t-1/p-1/exec-1/",
    "correlation_id": "corr-1",
    "config": {"agent_reference": "agent-1", "task_prompt": "Summarise this."},
}


class _Resp:
    def __init__(self, status: int, body: dict[str, Any]):
        self.status_code = status
        self._body = body
        self.headers = {"Content-Type": "application/json"}
        self.content = json.dumps(body).encode()

    def json(self) -> dict[str, Any]:
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            err = RuntimeError(f"HTTP {self.status_code}")
            err.response = self  # type: ignore[attr-defined]
            raise err


class _Creds:
    access_key = "AKIDEXAMPLE"
    secret_key = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
    token = None


def _start(status: str = "starting", **extra) -> _Resp:
    return _Resp(
        201,
        {
            "data": {
                "runId": "run-1",
                "status": status,
                "runtimeArn": RUNTIME_ARN,
                "qualifier": "live",
                "runtimeSessionId": SESSION,
                **extra,
            }
        },
    )


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(handler, "API_ENDPOINT", "https://api.example/v1")
    # The shared client signs only for a Media Lake host; a deployed node's base
    # comes from MODELS_SERVICE_URL, so the fake base is named the same way.
    monkeypatch.setenv("MODELS_SERVICE_URL", "https://api.example/v1")
    call_recorder.stop()
    yield
    call_recorder.stop()


def _client(monkeypatch, answers: list[_Resp]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_send(self, requests, method, url, data, headers, retry_on, kwargs):
        calls.append(
            {
                "method": method,
                "url": url,
                "data": data,
                "headers": dict(headers),
                "retry_on": retry_on,
            }
        )
        resp = answers.pop(0)
        call_recorder.record(kind="http", target=url, operation=method, status=resp.status_code)
        return resp

    monkeypatch.setattr(HttpClient, "_send", fake_send)
    monkeypatch.setattr(HttpClient, "_get_credentials", lambda self: _Creds())
    return calls


def _run(monkeypatch) -> tuple[dict, MagicMock, MagicMock]:
    s3, sfn = MagicMock(), MagicMock()
    monkeypatch.setattr(handler.boto3, "client", lambda name, **kw: s3)
    monkeypatch.setattr(handler, "sfn_client", sfn)
    out = handler.handler({"context": CTX, "taskToken": "tok"}, MagicMock())
    return out, s3, sfn


def _lower(headers: dict[str, str]) -> dict[str, str]:
    return {k.lower(): v for k, v in headers.items()}


def test_task_start_is_a_signed_single_attempt_with_the_idempotency_key(monkeypatch):
    sent = _client(monkeypatch, [_start(), _Resp(202, {})])
    out, _, _ = _run(monkeypatch)
    assert out == {"status": "dispatched", "runId": "run-1"}

    start = sent[0]
    assert start["method"] == "POST"
    assert start["url"] == "https://api.example/v1/agents/tasks"
    h = _lower(start["headers"])
    assert "/execute-api/aws4_request" in h["authorization"]
    assert h["idempotency-key"] == "pipeline-exec-1-n_agent"
    assert h["x-tenant-id"] == "t-1"
    assert start["retry_on"] == frozenset()
    body = json.loads(start["data"])
    assert body["agentRef"] == {"agentId": "agent-1"}
    assert body["taskToken"] == "tok"
    assert body["taskInstructions"] == "Summarise this."


def test_runtime_invoke_names_only_the_run(monkeypatch):
    sent = _client(monkeypatch, [_start(), _Resp(202, {})])
    _run(monkeypatch)
    invoke = sent[1]
    assert invoke["url"].startswith("https://bedrock-agentcore.")
    assert "qualifier=live" in invoke["url"]
    h = _lower(invoke["headers"])
    assert "/bedrock-agentcore/aws4_request" in h["authorization"]
    assert h["x-amzn-bedrock-agentcore-runtime-session-id"] == SESSION
    assert not h.keys() & {"x-source-service", "x-tenant-id", "x-correlation-id"}
    assert invoke["retry_on"] == frozenset()
    # C8: the payload is { runId } and nothing else; the token stays on the run.
    assert json.loads(invoke["data"]) == {"runId": "run-1"}


def test_a_high_cost_start_does_not_invoke_the_runtime(monkeypatch):
    sent = _client(monkeypatch, [_start("awaiting-approval", approvalActionId="act-1")])
    out, _, sfn = _run(monkeypatch)
    assert out == {"status": "awaiting-approval", "runId": "run-1"}
    assert len(sent) == 1
    sfn.send_task_failure.assert_not_called()


@pytest.mark.parametrize("status", [403, 422, 503])
def test_a_refused_start_fails_the_step_and_reraises(monkeypatch, status):
    _client(monkeypatch, [_Resp(status, {"error": {"code": "X", "message": "no"}})])
    s3, sfn = MagicMock(), MagicMock()
    monkeypatch.setattr(handler.boto3, "client", lambda name, **kw: s3)
    monkeypatch.setattr(handler, "sfn_client", sfn)
    with pytest.raises(handler.TaskStartRefused, match=str(status)):
        handler.handler({"context": CTX, "taskToken": "tok"}, MagicMock())
    kwargs = sfn.send_task_failure.call_args.kwargs
    assert kwargs["taskToken"] == "tok"
    assert kwargs["error"] == "AgentTaskStartRefused"


def test_a_failed_runtime_invoke_fails_the_step(monkeypatch):
    _client(monkeypatch, [_start(), _Resp(500, {})])
    s3, sfn = MagicMock(), MagicMock()
    monkeypatch.setattr(handler.boto3, "client", lambda name, **kw: s3)
    monkeypatch.setattr(handler, "sfn_client", sfn)
    with pytest.raises(RuntimeError, match="HTTP 500"):
        handler.handler({"context": CTX, "taskToken": "tok"}, MagicMock())
    assert sfn.send_task_failure.call_args.kwargs["error"] == "RuntimeInvocationFailed"


def test_a_misconfigured_node_fails_the_step_without_calling_out(monkeypatch):
    sent = _client(monkeypatch, [])
    sfn = MagicMock()
    monkeypatch.setattr(handler.boto3, "client", lambda name, **kw: MagicMock())
    monkeypatch.setattr(handler, "sfn_client", sfn)
    ctx = {**CTX, "config": {"task_prompt": "x"}}
    with pytest.raises(ValueError, match="agent_reference"):
        handler.handler({"context": ctx, "taskToken": "tok"}, MagicMock())
    assert sent == []
    assert sfn.send_task_failure.call_args.kwargs["error"] == "AgentTaskError"


def test_the_calls_are_recorded_to_calls_json_under_the_node_prefix(monkeypatch):
    _client(monkeypatch, [_start(), _Resp(202, {})])
    _, s3, _ = _run(monkeypatch)
    put = s3.put_object.call_args.kwargs
    assert put["Bucket"] == "data-bucket"
    assert put["Key"] == "executions/t-1/p-1/exec-1/nodes/n_agent/calls.json"
    doc = json.loads(put["Body"])
    assert doc["schema"] == call_recorder.SCHEMA
    assert [c["status"] for c in doc["calls"]] == [201, 202]
    assert call_recorder.is_recording() is False


class TestThePromptServiceCompile:
    """The prompt is bound by range, label or exact version and compiled with
    `variables` (Prompt Service v3); `alias` and `slots` are gone."""

    def _compile(self, monkeypatch, reference, context=None):
        import handler as handler_module

        calls: list[tuple[str, dict]] = []

        def fake_post(url, body, tenant_id="", timeout=30, headers=None):
            calls.append((url, body))
            return {"data": {"version": "1.4.0", "ir": {"messages": [{"role": "system", "parts": [{"type": "text", "text": "Do the task."}]}]}}}

        monkeypatch.setattr(handler_module, "_signed_post", fake_post)
        monkeypatch.setattr(handler_module, "_api_base", lambda: "https://api.example")
        text = handler_module._resolve_task_prompt(
            {"task_prompt_source": "prompt_service", "prompt_reference": reference},
            {"tenant_id": "t-1", "variables": {"brief": "x"}, **(context or {})},
        )
        return text, calls

    def test_the_current_major_is_the_default_binding(self, monkeypatch):
        text, calls = self._compile(monkeypatch, {"promptId": "review-task"})
        assert text == "[system]\nDo the task."
        (url, body), = calls
        assert url == "https://api.example/prompts/review-task/compile"
        assert body == {"variables": {"brief": "x"}, "range": "^1"}

    def test_a_label_or_version_is_passed_through_and_a_bare_string_still_works(self, monkeypatch):
        _, calls = self._compile(monkeypatch, {"promptId": "p", "label": "production"})
        assert calls[0][1] == {"variables": {"brief": "x"}, "label": "production"}
        _, calls = self._compile(monkeypatch, {"promptId": "p", "version": "2.0.1"})
        assert calls[0][1] == {"variables": {"brief": "x"}, "version": "2.0.1"}
        _, calls = self._compile(monkeypatch, "p")
        assert calls[0][1] == {"variables": {"brief": "x"}, "range": "^1"}
        assert "slots" not in calls[0][1] and "alias" not in calls[0][1]
