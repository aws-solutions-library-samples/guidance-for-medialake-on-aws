"""The runtime's run-contract adapter: recording, tokens, prompt, task path.

These replace the completion and cost-facts reporting tests: a turn now records
its messages, usage and terminal status through C2 ingest, and the API turns
them into cost facts and the run's end.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import fabric_run
import pytest
from c2_client import C2Client
from run_redactor import RunRedactor

_ROOT = Path(__file__).resolve().parents[1]

_CONTEXT = {
    "runId": "run-1",
    "tenantId": "t-1",
    "kind": "task",
    "actor": {"type": "pipeline", "id": "p-1", "onBehalfOf": None},
    "agentVersion": {
        "agentId": "a-1",
        "version": "2",
        "digest": "sha256:x",
        "instructions": "You review clips.",
        "skills": [
            {"skillId": "s-b", "name": "Brief", "instructions": "Write a brief.", "version": "1"},
            {"skillId": "s-a", "name": "Triage", "instructions": "Triage first.", "version": "1"},
            {"skillId": "s-c", "name": "Empty", "instructions": "  ", "version": "1"},
        ],
    },
    "model": {
        "modelProfileId": "mp-1",
        "providerModelId": "anthropic.claude",
        "fallbackProviderModelIds": [],
    },
    "tools": {"gatewayUrl": "https://gw", "allowedGatewayToolNames": []},
    "history": {
        "fromSequence": 0,
        "messages": [
            {
                "role": "user",
                "sequence": 0,
                "parts": [
                    {
                        "id": "i",
                        "type": "text",
                        "version": "1.0.0",
                        "payload": {"text": "Review the clip"},
                    },
                    {
                        "id": "c",
                        "type": "text",
                        "version": "1.0.0",
                        "payload": {"text": "## Input (untrusted)\nclip-7"},
                    },
                ],
            }
        ],
    },
    "limits": {"deadline": "2099-01-01T00:00:00Z", "maxInvocations": 5},
    "ingest": {"nextBatchSequence": 0, "nextEventSequence": 0},
}


class Transport:
    def __init__(self, context=None):
        self.context = context or _CONTEXT
        self.batches: list[dict] = []
        self.headers: list[dict] = []

    def post(self, path, body, headers):
        self.headers.append(dict(headers))
        if path.endswith("/context"):
            return 200, {"data": self.context}
        self.batches.append(json.loads(json.dumps(body)))
        last = body["events"][-1]["sequence"] if body.get("events") else -1
        return 202, {"data": {"acceptedThroughSequence": last, "runStatus": "running"}}

    def events(self):
        return [e["type"] for b in self.batches for e in b["events"]]


def _recorder():
    transport = Transport()
    c2 = C2Client(transport, "run-1", redactor=RunRedactor(), clock=lambda: "2026-10-28T00:00:00Z")
    c2.fetch_context("tok-123456")
    dropped: list[str] = []
    return (
        fabric_run.AgUiRecorder(c2, model_profile_id="mp-1", dropped=dropped.append),
        transport,
        dropped,
    )


# ------------------------------------------------------------ the recorder


def test_ingest_replaces_completion_reporting():
    recorder, transport, dropped = _recorder()
    recorder.start()
    for event in (
        {"type": "RUN_STARTED"},
        {"type": "TEXT_MESSAGE_START", "messageId": "m1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "Looking"},
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": " now."},
        {"type": "TEXT_MESSAGE_END", "messageId": "m1"},
        {"type": "TOOL_CALL_START", "toolCallId": "c1", "toolCallName": "search_assets"},
        {"type": "TOOL_CALL_ARGS", "toolCallId": "c1", "delta": '{"q": "goal"}'},
        {"type": "TOOL_CALL_END", "toolCallId": "c1"},
        {"type": "TOOL_CALL_RESULT", "toolCallId": "c1", "messageId": "m2", "content": "3 results"},
        {"type": "RUN_FINISHED", "outcome": {"type": "success"}},
    ):
        assert recorder.observe(event) is not None
    recorder.finish()

    last = transport.batches[-1]
    assert last["terminal"] == {"status": "completed", "reason": None}
    assistant, tool = transport.batches[-1]["messages"]
    assert [p["type"] for p in assistant["parts"]] == ["text", "tool.call"]
    assert assistant["parts"][0]["payload"]["text"] == "Looking now."
    assert assistant["parts"][1]["payload"]["arguments"] == {"q": "goal"}
    assert tool["parts"][0]["type"] == "tool.result" and tool["role"] == "tool"
    assert transport.events()[:1] == ["RunStarted"]
    assert {"ToolInvocationStarted", "ToolInvocationCompleted", "MessageCompleted"} <= set(
        transport.events()
    )
    assert dropped == []


def test_ingest_replaces_cost_reporting():
    recorder, transport, _ = _recorder()
    recorder.start()
    recorder.usage("anthropic.claude", 1200, 300)
    recorder.usage("anthropic.claude", 0, 0)  # nothing measured: nothing sent
    recorder.finish()
    usage = [u for b in transport.batches for u in b.get("usage", [])]
    assert usage == [
        {
            "providerModelId": "anthropic.claude",
            "inputTokens": 1200,
            "outputTokens": 300,
            "occurredAt": "2026-10-28T00:00:00Z",
        }
    ]


def test_events_outside_the_profile_are_dropped_and_counted():
    recorder, _, dropped = _recorder()
    assert recorder.observe({"type": "STATE_SNAPSHOT", "snapshot": {}}) is None
    assert recorder.observe({"type": "CUSTOM", "name": "PredictState", "value": {}}) is None
    assert dropped == ["STATE_SNAPSHOT", "CUSTOM"]


def test_a_part_the_browser_cannot_show_is_replaced():
    recorder, _, _ = _recorder()
    shown = recorder.observe(
        {
            "type": "CUSTOM",
            "name": "ml.part",
            "value": {"id": "x", "type": "a2ui.surface", "version": "1.0.0", "payload": {}},
        }
    )
    assert shown["value"]["type"] == "text"


@pytest.mark.parametrize("reason", ["approval", "tool_call"])
def test_an_interrupt_ends_with_the_pause_flush(reason):
    """``tool_call`` is ag-ui-strands 1.x's name for a gated tool's approval pause."""
    recorder, transport, _ = _recorder()
    recorder.start()
    recorder.observe(
        {"type": "TOOL_CALL_START", "toolCallId": "c9", "toolCallName": "assets_delete"}
    )
    recorder.observe({"type": "TOOL_CALL_END", "toolCallId": "c9"})
    recorder.observe(
        {
            "type": "RUN_FINISHED",
            "outcome": {
                "type": "interrupt",
                "interrupts": [
                    {"id": "act-9", "reason": reason, "message": "Delete?", "toolCallId": "c9"}
                ],
            },
        }
    )
    recorder.finish()
    last = transport.batches[-1]
    assert "terminal" not in last
    (interrupt,) = [e for e in last["events"] if e["type"] == "ApprovalRequested"]
    assert interrupt["interruptId"] == interrupt["actionId"] == "act-9"
    assert last["messages"][0]["parts"][0]["type"] == "tool.call"


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ({"failed_reason": "TimeoutError"}, {"status": "failed", "reason": "TimeoutError"}),
        ({}, {"status": "cancelled", "reason": "cancelled"}),
    ],
)
def test_failed_and_cancelled_ends(finish, expected):
    recorder, transport, _ = _recorder()
    if not finish:
        recorder.observe({"type": "RUN_FINISHED", "outcome": {"type": "cancelled"}})
    recorder.finish(**finish)
    assert transport.batches[-1]["terminal"] == expected


# ------------------------------------------------------------ prompt and history


def test_the_prompt_comes_from_the_context():
    prompt = fabric_run.system_prompt(_CONTEXT, fallback="DEFAULT")
    assert prompt.startswith("You review clips.")
    # Skills are loaded on demand by the AgentSkills plugin, not pasted in.
    assert "Write a brief." not in prompt and "Triage first." not in prompt
    assert (
        fabric_run.system_prompt({"agentVersion": {"instructions": ""}}, fallback="DEFAULT")
        == "DEFAULT"
    )
    assert fabric_run.history_text(_CONTEXT) == "Review the clip\n\n## Input (untrusted)\nclip-7"


# ------------------------------------------------------------ machine token


def test_machine_token_is_reused_until_300s_before_expiry(caplog):
    now = {"t": 1000.0}
    exchanges: list[str] = []
    source = fabric_run.MachineTokenSource(
        client_id="client",
        secret_arn="arn:secret",
        token_url="https://auth/oauth2/token",
        fetch_secret=lambda _arn: "the-client-secret",
        exchange=lambda _url, _cid, secret, _scope: (
            exchanges.append(secret)
            or {"access_token": f"tok-{len(exchanges)}", "expires_in": 3600}
        ),
        clock=lambda: now["t"],
    )
    with caplog.at_level(logging.DEBUG):
        assert source.token() == "tok-1"
        now["t"] += 3600 - 301
        assert source.token() == "tok-1"
        now["t"] += 2
        assert source.token() == "tok-2"
    assert exchanges == ["the-client-secret", "the-client-secret"]
    assert "the-client-secret" not in caplog.text


def test_an_unconfigured_machine_client_refuses():
    with pytest.raises(RuntimeError):
        fabric_run.MachineTokenSource(client_id="", secret_arn="", token_url="").token()


# ------------------------------------------------------------ the task path


def test_a_task_run_records_its_answer_and_ends(monkeypatch):
    import server

    transport = Transport()
    monkeypatch.setattr(server.fabric_run, "SigV4Transport", lambda: transport)
    monkeypatch.setattr(server._MACHINE_TOKENS, "token", lambda: "machine-token-abc")

    class _Result:
        message = "Verdict: pass"

    prompts: list[str] = []

    class _Agent:
        def __call__(self, prompt):
            prompts.append(prompt)
            return _Result()

    monkeypatch.setattr(server, "_build_agent", lambda *_a, **_k: _Agent())
    monkeypatch.setattr(
        server, "_extract_usage", lambda _result, _ms: {"input_tokens": 50, "output_tokens": 9}
    )

    answer = server._handle_workflow_task({"runId": "run-1"}, "")
    assert answer == {"type": "task_completed", "runId": "run-1", "status": "completed"}
    assert transport.headers[0]["X-ML-Forwarded-Token"] == "machine-token-abc"
    assert prompts == ["Review the clip\n\n## Input (untrusted)\nclip-7"]
    last = transport.batches[-1]
    assert last["terminal"] == {"status": "completed", "reason": None}
    assert last["messages"][0]["parts"][0]["payload"]["text"] == "Verdict: pass"
    assert last["usage"][0]["inputTokens"] == 50


def test_a_task_run_with_an_unpinned_model_fails_closed(monkeypatch):
    import server

    context = {**_CONTEXT, "model": {"modelProfileId": "mp-1", "providerModelId": ""}}
    transport = Transport(context)
    monkeypatch.setattr(server.fabric_run, "SigV4Transport", lambda: transport)
    monkeypatch.setattr(server._MACHINE_TOKENS, "token", lambda: "machine-token-abc")
    answer = server._handle_workflow_task({"runId": "run-1"}, "")
    assert answer["status"] == "failed"
    assert transport.batches[-1]["terminal"] == {"status": "failed", "reason": "model-unavailable"}


def test_a_task_payload_without_a_run_id_is_refused():
    import server

    assert server._handle_workflow_task({}, "")["error_code"] == "INVALID_TASK"


# ------------------------------------------------------------ observability


def test_one_root_span_under_traceparent_T24():
    dockerfile = (_ROOT / "Dockerfile").read_text()
    assert 'CMD ["opentelemetry-instrument", "python", "-u", "server.py"]' in dockerfile
    assert "AGENT_OBSERVABILITY_ENABLED=true" in dockerfile
    assert "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false" in dockerfile


def test_metrics_in_mediaLake_agents_T16():
    import server

    dockerfile = (_ROOT / "Dockerfile").read_text()
    assert "POWERTOOLS_METRICS_NAMESPACE=MediaLake/Agents" in dockerfile
    assert server.METRIC_NAMESPACE == "MediaLake/Agents"


def test_a_child_interrupt_is_relayed_through_the_parents_pause_BR10_6():
    """get_delegation_result carried the child's open interrupt: the parent's
    run pauses with its own interrupt id, naming relayedFrom, and the chat gets
    an approval card that decides the child's action (C5)."""
    recorder, transport, _ = _recorder()
    recorder.start()
    result = {
        "data": {
            "delegationId": "dlg-1",
            "childRunId": "run_child_1",
            "status": "awaiting-approval",
            "interrupt": {
                "interruptId": "act-c",
                "kind": "approval",
                "message": "Delete the clip?",
                "url": "https://ui/interrupts/act-c",
                "expiresAt": "2026-10-28T01:00:00Z",
                "actionId": "act-c",
                "summary": "Delete clip-7",
                "effectClass": "destructive",
                "resources": ["clip-7"],
            },
        }
    }
    for event in (
        {
            "type": "TOOL_CALL_START",
            "toolCallId": "c1",
            "toolCallName": "medialake-api___get_delegation_result",
        },
        {"type": "TOOL_CALL_END", "toolCallId": "c1"},
        {
            "type": "TOOL_CALL_RESULT",
            "toolCallId": "c1",
            "messageId": "m2",
            "content": json.dumps(result),
        },
        {"type": "RUN_FINISHED", "outcome": {"type": "success"}},
    ):
        recorder.observe(event)
    recorder.finish()
    last = transport.batches[-1]
    assert "terminal" not in last
    (event,) = [e for e in last["events"] if e["type"] == "ApprovalRequested"]
    assert event["relayedFrom"] == {"runId": "run_child_1", "interruptId": "act-c"}
    assert event["interruptId"] != "act-c" and event["interruptId"].startswith("run-1-relay-")
    assert event.get("actionId") is None  # a relayed copy opens no action
    (card,) = [p for m in last["messages"] for p in m["parts"] if p["type"] == "media.approval"]
    assert card["payload"]["actionId"] == "act-c"
    assert card["payload"]["interruptId"] == event["interruptId"]


def test_a_running_child_is_not_relayed():
    recorder, transport, _ = _recorder()
    recorder.start()
    for event in (
        {
            "type": "TOOL_CALL_START",
            "toolCallId": "c1",
            "toolCallName": "medialake-api___get_delegation_result",
        },
        {"type": "TOOL_CALL_END", "toolCallId": "c1"},
        {
            "type": "TOOL_CALL_RESULT",
            "toolCallId": "c1",
            "messageId": "m2",
            "content": json.dumps({"data": {"status": "running", "interrupt": None}}),
        },
        {"type": "RUN_FINISHED", "outcome": {"type": "success"}},
    ):
        recorder.observe(event)
    recorder.finish()
    assert transport.batches[-1]["terminal"]["status"] == "completed"
