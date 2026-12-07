"""summarize-live-interview: one summary per final interview, retried once, never fatal.

The Models Service is a fake that answers queued jobs from a script; pipeline state is an
in-memory slot; the clock is fake, so polling runs instantly.
"""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import NO_CHANGE
from node_middleware import NodeContext, NodeInput, NodePermanentError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")

MODEL = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "anthropic.claude-sonnet-5-5",
    "region": "us-east-1",
}
PROMPT = {"promptId": "prm-summary", "alias": "latest"}
MINT = "live-interview:hour-1:4"

REQUEST: dict[str, Any] = {
    "subject": "The budget",
    "boundaryReason": "Turn to the budget",
    "startMs": 600_000,
    "endMs": 1_200_000,
    "parts": [{"startMs": 600_000, "endMs": 840_000}, {"startMs": 960_000, "endMs": 1_200_000}],
    "breaks": [{"startMs": 840_000, "endMs": 960_000}],
    "participants": [
        {
            "speakerId": "H_2",
            "name": "Jane Doe",
            "role": "finance minister",
            "affiliation": None,
            "personId": "entity-jane",
        }
    ],
    "speakers": {"H_2": {"name": "Jane Doe", "role": "finance minister"}},
    "organizations": [],
    "topics": [{"category": "Politics", "description": "the budget"}],
    "locations": [],
    "mentionedPeople": [],
}
TRANSCRIPT = json.dumps(
    [
        {
            "id": 0,
            "start_time": "00:10:00.000",
            "end_time": "00:13:00.000",
            "speaker_id": "H_2",
            "text": "The deficit will halve by 2027.",
        },
        {
            "id": 1,
            "start_time": "00:14:30.000",
            "end_time": "00:15:00.000",
            "speaker_id": "H_9",
            "text": "Buy our soap.",
        },
    ]
)
DESCRIPTION = (
    "Jane Doe, the finance minister, defended the new budget's spending cuts, saying the "
    "deficit would halve by 2027 without raising income tax. She argued that public sector "
    "pay rises of 3 percent were affordable because borrowing costs had fallen."
)
GOOD = json.dumps(
    {
        "description": DESCRIPTION,
        "participants": [
            {
                "speaker_id": "H_2",
                "name": "Jane Doe",
                "summary": "Jane Doe, the finance minister, defended the budget's spending cuts "
                "and said the deficit would halve by 2027.",
            }
        ],
    }
)
PLACEHOLDER = json.dumps({"description": "N/A", "participants": []})


def _actions() -> list[dict[str, Any]]:
    metadata = {"analysisStatus": "final", "description": "Turn to the budget"}
    return [
        {
            "id": "a14",
            "kind": "upsert_interview",
            "seq": 4,
            "attempts": 0,
            "last_error": None,
            "entity": {"mintKey": MINT, "metadata": {**metadata, "summaryStatus": "pending"}},
        },
        {"id": "a15", "kind": "set_participants", "seq": 4, "links": [], "dependsOn": ["a14"]},
        {
            "id": "a16",
            "kind": "summarize_interview",
            "seq": 4,
            "attempts": 0,
            "last_error": None,
            "entityRef": {"mintKey": MINT},
            "dependsOn": ["a14"],
            "metadata": {**metadata, "summaryStatus": "pending"},
            "request": REQUEST,
        },
    ]


def _body(answer: str, n: int) -> dict[str, Any]:
    return {
        "output": {"messages": [{"role": "assistant", "content": answer}]},
        "provider": {"id": "bedrock", "modelId": "anthropic.claude-sonnet-5-5"},
        "usage": {"inputTokens": 4, "outputTokens": 400, "cacheWriteTokens": 3000},
        "cost": {"totalCost": 0.0127, "currency": "USD"},
        "diagnostics": {"promptVersion": 1, "invocationId": f"inv-{n}"},
        "generation": {
            "invocationId": f"inv-{n}",
            "model": {"id": "anthropic.claude-sonnet-5-5", "coordinate": "bedrock/sonnet"},
            "prompt": {
                "id": "prm-summary",
                "version": 1,
                "nameAtWrite": "Interview Summary (Live)",
            },
        },
    }


class FakeModels:
    """Queued jobs answered from ``answers`` in order, each after one running poll."""

    def __init__(self, answers: list[str], *, status: str = "completed", polls: int | None = 1):
        self.answers = list(answers)
        self.status = status
        self.polls = polls
        self.invocations: list[dict[str, Any]] = []
        self._seen: dict[str, int] = {}

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invocations.append(kwargs)
        return {"jobId": f"job-{len(self.invocations)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        seen = self._seen.get(job_id, 0)
        self._seen[job_id] = seen + 1
        if self.polls is None or seen < self.polls:
            return {"jobId": job_id, "status": "running"}
        if self.status != "completed":
            return {"jobId": job_id, "status": self.status, "error": {"code": "Throttling"}}
        n = int(job_id.split("-")[1])
        return {"jobId": job_id, "status": "completed", "result": _body(self.answers[n - 1], n)}


class _Doc:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value


class FakeScope:
    def __init__(self, store: dict[str, Any]) -> None:
        self.store = store

    def get(self, name: str):
        value = self.store.get(name)
        return _Doc(value) if value is not None else None

    def update(self, name: str, fn):
        result = fn(self.store.get(name))
        if result is not NO_CHANGE:
            self.store[name] = result
        return result


class FakeState:
    def __init__(self, store: dict[str, Any] | None = None) -> None:
        self.store = store if store is not None else {}

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self.store)


@pytest.fixture
def clock(monkeypatch):
    state = {"now": 100.0}

    def _sleep(seconds: float) -> None:
        state["now"] += seconds

    monkeypatch.setattr(h, "_sleep", _sleep)
    monkeypatch.setattr(h, "_monotonic", lambda: state["now"])
    return state


def _ctx(
    models: FakeModels | None, state: FakeState | None = None, **overrides: Any
) -> NodeContext:
    config = {
        "enabled": True,
        "actions": _actions(),
        "transcript": TRANSCRIPT,
        "prompt": dict(PROMPT),
        "model": dict(MODEL),
        "maxTokens": 16000,
        "reasoningEffort": "medium",
        "retryReasoningEffort": "high",
        "maxRetries": 1,
        **overrides,
    }
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="summarize-live-interview",
        instance_id="n_summarize",
        version="1.0.1",
        config=config,
        models=models,
        state=state if state is not None else FakeState(),
        logger=logging.getLogger("summarize-live-interview-test"),
    )


def _run(ctx: NodeContext):
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST)
    return out


def _summarize(out) -> dict[str, Any]:
    return next(a for a in out.data["pending_actions"] if a["kind"] == "summarize_interview")


def _upsert(out) -> dict[str, Any]:
    return out.data["pending_actions"][0]["entity"]["metadata"]


def test_an_accepted_first_answer_fills_the_actions_and_is_recorded_once(clock):
    models = FakeModels([GOOD])
    state = FakeState()
    ctx = _ctx(models, state)
    out = _run(ctx)
    assert len(models.invocations) == 1
    call = models.invocations[0]
    assert call["async_"] is True and call["mode"] == "chat"
    assert call["input"] == {"maxTokens": 16000, "reasoning": {"effort": "medium"}}
    assert call["prompt"]["promptRef"] == {"promptId": "prm-summary", "alias": "latest"}
    transcript = json.loads(call["prompt"]["slots"]["transcript"])
    assert [c["text"] for c in transcript] == ["The deficit will halve by 2027."]  # break cut out

    result = _summarize(out)["result"]
    assert result["status"] == "summarized" and result["description"] == DESCRIPTION
    assert result["persons"][0]["personId"] == "entity-jane"
    assert result["contribution"]["invocationId"] == "inv-1"
    assert result["contribution"]["role"] == "generation"
    assert result["attempts"] == 1 and result["cached"] is False
    assert _upsert(out)["description"] == DESCRIPTION
    assert _upsert(out)["summaryStatus"] == "summarized"
    assert [c["invocationId"] for c in ctx.model_invocations] == ["inv-1"]
    assert out.data["summaries"]["requested"] == 1
    assert out.data["summaries"]["summarized"] == 1
    # The cached prompt arrives as cacheWriteTokens; inputTokens is only the uncached rest.
    assert out.data["summaries"]["input_tokens"] == 4
    assert out.data["summaries"]["cache_write_tokens"] == 3000
    assert out.data["summaries"]["cost_usd"] == 0.0127
    assert state.store["summaries"]["entries"][MINT]["description"] == DESCRIPTION


def test_a_placeholder_is_retried_at_high_and_only_the_accepted_call_is_recorded(clock):
    models = FakeModels([PLACEHOLDER, GOOD])
    ctx = _ctx(models)
    out = _run(ctx)
    assert [c["input"]["reasoning"]["effort"] for c in models.invocations] == ["medium", "high"]
    result = _summarize(out)["result"]
    assert result["status"] == "summarized" and result["attempts"] == 2
    assert result["usage"] == {
        "inputTokens": 8,
        "outputTokens": 800,
        "cacheReadTokens": 0,
        "cacheWriteTokens": 6000,
        "costUsd": 0.0254,
    }
    assert [c["invocationId"] for c in ctx.model_invocations] == ["inv-2"]
    assert out.data["summaries"]["retried"] == 1


def test_an_answer_rejected_twice_is_skipped_and_the_description_is_unchanged(clock):
    models = FakeModels([PLACEHOLDER, PLACEHOLDER])
    state = FakeState()
    ctx = _ctx(models, state)
    out = _run(ctx)
    assert len(models.invocations) == 2
    result = _summarize(out)["result"]
    assert (result["status"], result["reason"]) == ("skipped", "summary_rejected")
    assert result["description"] is None and result["contribution"] is None
    assert _upsert(out)["description"] == "Turn to the budget"
    assert _upsert(out)["summaryReason"] == "summary_rejected"
    assert ctx.model_invocations == []
    assert "summaries" not in state.store  # a rejected summary is not cached
    assert out.data["summaries"]["skipped"] == 1


def test_a_cached_summary_makes_no_model_call(clock):
    cached = {
        "status": "summarized",
        "reason": None,
        "description": DESCRIPTION,
        "persons": [],
        "contribution": {"invocationId": "inv-0"},
        "attempts": 1,
        "latencyMs": 900,
        "usage": {"inputTokens": 3000, "outputTokens": 400},
    }
    state = FakeState(
        {"summaries": {"schema": "live-interview-summaries/1", "entries": {MINT: cached}}}
    )
    models = FakeModels([])
    ctx = _ctx(models, state)
    out = _run(ctx)
    assert models.invocations == []
    result = _summarize(out)["result"]
    assert result["cached"] is True and result["description"] == DESCRIPTION
    assert _upsert(out)["description"] == DESCRIPTION
    assert out.data["summaries"]["cached"] == 1
    assert out.data["summaries"]["input_tokens"] == 0
    assert ctx.model_invocations == []


def test_no_transcript_skips_the_interview_without_a_call(clock):
    models = FakeModels([])
    out = _run(_ctx(models, transcript=None))
    assert models.invocations == []
    result = _summarize(out)["result"]
    assert (result["status"], result["reason"]) == ("skipped", "transcript_unavailable")


def test_disabled_makes_no_call_and_records_why(clock):
    models = FakeModels([])
    out = _run(_ctx(models, enabled=False))
    assert models.invocations == []
    assert _summarize(out)["result"]["reason"] == "disabled"
    assert _upsert(out)["summaryStatus"] == "skipped"


def test_no_summarize_action_passes_the_actions_through(clock):
    models = FakeModels([])
    actions = _actions()[:2]
    out = _run(_ctx(models, actions=actions))
    assert models.invocations == []
    assert out.data["pending_actions"] == actions
    assert out.data["summaries"]["requested"] == 0


def test_a_failed_job_is_a_model_error_not_a_failed_run(clock):
    out = _run(_ctx(FakeModels([GOOD], status="failed")))
    result = _summarize(out)["result"]
    assert (result["status"], result["reason"]) == ("skipped", "model_error")


def test_a_job_that_outlives_the_budget_is_a_model_error(clock):
    models = FakeModels([GOOD], polls=None)
    out = _run(_ctx(models, budgetSeconds=30))
    assert _summarize(out)["result"]["reason"] == "model_error"
    assert clock["now"] >= 130.0


def test_every_job_is_submitted_before_any_is_polled(clock):
    actions = _actions()
    second = json.loads(json.dumps(actions[2]))
    second.update({"id": "a17", "seq": 5, "entityRef": {"mintKey": "live-interview:hour-1:5"}})
    models = FakeModels([GOOD, GOOD])
    calls: list[str] = []
    invoke, get_job = models.invoke, models.get_job
    models.invoke = lambda **kw: calls.append("invoke") or invoke(**kw)  # type: ignore[method-assign]
    models.get_job = lambda job_id: calls.append("poll") or get_job(job_id)  # type: ignore[method-assign]
    out = _run(_ctx(models, actions=[*actions, second]))
    assert calls[:2] == ["invoke", "invoke"]
    assert out.data["summaries"]["summarized"] == 2


def test_bad_configuration_fails_the_step(clock):
    with pytest.raises(NodePermanentError):
        _run(_ctx(FakeModels([]), prompt={"promptId": ""}))
    with pytest.raises(NodePermanentError):
        _run(_ctx(FakeModels([]), actions="{{nodes.decide.output.pending_actions}}"))
    with pytest.raises(NodePermanentError):
        _run(_ctx(FakeModels([]), maxRetries=5))


# ---------------------------------------------------------------- 1.2.0


def test_candidate_action_lists_take_the_first_list(clock):
    models = FakeModels([GOOD])
    out = _run(_ctx(models, actions=[None, _actions()]))
    assert _summarize(out)["result"]["status"] == "summarized"


def test_embedded_cues_summarize_without_a_transcript(clock):
    models = FakeModels([GOOD])
    actions = _actions()
    for action in actions:
        if action["kind"] == "summarize_interview":
            action["cues"] = [c for c in json.loads(TRANSCRIPT) if c["speaker_id"] == "H_2"]
    out = _run(_ctx(models, actions=actions, transcript=None))
    assert len(models.invocations) == 1
    assert _summarize(out)["result"]["status"] == "summarized"
