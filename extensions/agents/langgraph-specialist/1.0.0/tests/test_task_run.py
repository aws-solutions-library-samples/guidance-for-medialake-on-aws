"""One IAM-inbound run on the LangGraph runtime.

The same behaviour as the Strands task path (``interface-agent/1.0.0/src/server.py``
``_handle_workflow_task``): ``{ runId }`` in, the machine token opens the C2 context,
the version's instructions run over the task with the pinned model, and the answer,
usage and terminal status go back through C2.

The graph is the real LangGraph ``StateGraph``; only the Bedrock call is a fake.
"""

from __future__ import annotations

import copy

import pytest
from conftest import BATCH, CONTEXT, FakeTransport

pytest.importorskip("langgraph")

import task_run  # noqa: E402


class FakeModel:
    """Converse stand-in: records each call, answers in turn."""

    def __init__(self, answers=None):
        self.calls: list[dict] = []
        self._answers = list(answers or [])

    def __call__(self, *, model_id, system, messages):
        self.calls.append({"model_id": model_id, "system": system, "messages": messages})
        if self._answers:
            answer = self._answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return {"text": "Three clips of one match.", "input_tokens": 12, "output_tokens": 5}


class Throttled(Exception):
    code = "ThrottlingException"


class Denied(Exception):
    code = "AccessDeniedException"


def _run(transport=None, model=None, *, token="tok-1", payload=None):
    transport = transport or FakeTransport()
    model = model or FakeModel()
    out = task_run.handle(
        payload if payload is not None else {"runId": "run-1"},
        transport=transport,
        token=lambda: token,
        model=model,
    )
    return out, transport, model


def test_a_run_completes_and_records_answer_usage_and_terminal():
    out, transport, model = _run()
    assert out == {"type": "task_completed", "runId": "run-1", "status": "completed"}
    events = [e["type"] for e in transport.events()]
    assert events[0] == "RunStarted"
    assert "MessageCompleted" in events
    last = transport.batches()[-1][0]
    assert last["terminal"] == {"status": "completed", "reason": None}
    assert last["messages"][-1]["role"] == "assistant"
    assert last["messages"][-1]["parts"][0]["payload"]["text"] == "Three clips of one match."
    assert [(u["providerModelId"], u["inputTokens"], u["outputTokens"]) for u in last["usage"]] == [
        ("anthropic.claude", 12, 5)
    ]
    for body, _ in transport.batches():
        BATCH.validate(body)


def test_the_model_gets_the_version_instructions_and_the_task():
    _, _, model = _run()
    (call,) = model.calls
    assert call["model_id"] == "anthropic.claude"
    assert call["system"] == "Summarise the task in one sentence."
    assert call["messages"] == [{"role": "user", "text": "Summarise: three clips of a match."}]


def test_the_context_is_fetched_with_the_machine_token():
    _, transport, _ = _run(token="machine-token-xyz")
    path, _, headers = transport.calls[0]
    assert path == "/agents/runs/run-1/context"
    assert headers == {"X-ML-Forwarded-Token": "machine-token-xyz"}


def test_the_token_never_reaches_a_recorded_batch():
    secret = "machine-token-xyz"
    model = FakeModel([{"text": f"leaked {secret}", "input_tokens": 1, "output_tokens": 1}])
    _, transport, _ = _run(model=model, token=secret)
    for body, _ in transport.batches():
        assert secret not in str(body)


def test_a_throttled_primary_falls_back_to_the_pinned_fallback():
    model = FakeModel([Throttled(), {"text": "ok", "input_tokens": 1, "output_tokens": 1}])
    out, _, model = _run(model=model)
    assert out["status"] == "completed"
    assert [c["model_id"] for c in model.calls] == ["anthropic.claude", "anthropic.claude-fallback"]


def test_a_non_retryable_model_error_fails_the_run_without_fallback():
    model = FakeModel([Denied()])
    out, transport, model = _run(model=model)
    assert out["status"] == "failed"
    assert len(model.calls) == 1
    assert transport.batches()[-1][0]["terminal"] == {"status": "failed", "reason": "Denied"}


def test_a_model_outside_the_pinned_profile_is_refused():
    ctx = copy.deepcopy(CONTEXT)
    ctx["model"] = {"modelProfileId": "mp-1", "providerModelId": "", "fallbackProviderModelIds": []}
    out, transport, model = _run(transport=FakeTransport(context=ctx))
    assert out["status"] == "failed"
    assert model.calls == []
    assert transport.batches()[-1][0]["terminal"]["reason"] == "model-unavailable"


def test_a_run_cancelled_before_the_model_runs_never_calls_it():
    transport = FakeTransport(
        [
            (200, {"data": CONTEXT}),
            (202, {"data": {"acceptedThroughSequence": 7, "runStatus": "cancelled"}}),
        ]
    )
    out, transport, model = _run(transport=transport)
    assert out["status"] == "cancelled"
    assert model.calls == []
    # Nothing more is posted once the API said cancelled.
    assert len(transport.batches()) == 1


def test_a_missing_run_id_is_refused_without_a_call():
    out, transport, model = _run(payload={})
    assert out == {"type": "error", "error_code": "INVALID_TASK", "message": "No runId"}
    assert transport.calls == [] and model.calls == []


def test_a_context_that_cannot_be_fetched_ends_quietly():
    transport = FakeTransport([(503, {"error": {"code": "RUN_NOT_OPEN"}})] * 6)
    out, _, model = _run(transport=transport)
    assert out["error_code"] == "CONTEXT_UNAVAILABLE"
    assert model.calls == []


def test_an_empty_task_still_asks_for_completion():
    ctx = copy.deepcopy(CONTEXT)
    ctx["history"] = {"fromSequence": 0, "messages": []}
    _, _, model = _run(transport=FakeTransport(context=ctx))
    assert model.calls[0]["messages"] == [{"role": "user", "text": "Complete the task."}]


def test_the_graph_is_a_langgraph_state_graph():
    from langgraph.graph.state import CompiledStateGraph

    graph = task_run.build_graph(FakeModel(), allowed=["anthropic.claude"])
    assert isinstance(graph, CompiledStateGraph)
    state = graph.invoke({"system": "s", "messages": [{"role": "user", "text": "t"}]})
    assert state["answer"] == "Three clips of one match."
    assert state["model_id"] == "anthropic.claude"
