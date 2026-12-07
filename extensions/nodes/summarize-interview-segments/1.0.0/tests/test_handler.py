"""summarize-interview-segments: a description per interview item, never fatal.

The Models Service is a fake that answers queued jobs from a script; the clock is fake, so
polling runs instantly.
"""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput, NodePermanentError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")

MODEL = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "anthropic.claude-sonnet-5-5",
    "region": "us-east-1",
}
PROMPT = {"promptId": "prm-summary", "alias": "latest"}

INTERVIEW: dict[str, Any] = {
    "kind": "interview",
    "start_time": "00:10:00.000",
    "end_time": "00:20:00.000",
    "subject": "The budget",
    "boundary_reason": "Turn to the budget",
    "participants": [
        {
            "speaker_id": "SPEAKER_02",
            "name": "Jane Doe",
            "role": "finance minister",
            "affiliation": "Treasury",
        },
        {"speaker_id": "SPEAKER_00", "name": None, "role": None, "affiliation": None},
    ],
    "topics": [{"category": "Politics", "description": "the budget"}],
    "locations": [{"name": "London", "evidence_sentence_id": 0, "quote": "in London"}],
}
MONOLOGUE: dict[str, Any] = {
    "kind": "monologue",
    "start_time": "00:00:00.000",
    "end_time": "00:10:00.000",
    "subject": "Headlines",
    "boundary_reason": "Opening headlines",
    "participants": [],
}
TRANSCRIPT = json.dumps(
    [
        {
            "start_time": "00:01:00.000",
            "end_time": "00:02:00.000",
            "speaker_id": "SPEAKER_00",
            "text": "Here are the headlines.",
        },
        {
            "start_time": "00:11:00.000",
            "end_time": "00:12:00.000",
            "speaker_id": "SPEAKER_02",
            "text": "The deficit will halve by 2027.",
        },
    ]
)
DESCRIPTION = (
    "Jane Doe, the finance minister, defended the new budget's spending cuts, saying the "
    "deficit would halve by 2027 without raising income tax. She argued that public sector "
    "pay rises of 3 percent were affordable because borrowing costs had fallen."
)
SENTENCE = (
    "Jane Doe, the finance minister, defended the budget's spending cuts and said the "
    "deficit would halve by 2027."
)
GOOD = json.dumps(
    {
        "description": DESCRIPTION,
        "participants": [{"speaker_id": "SPEAKER_02", "name": "Jane Doe", "summary": SENTENCE}],
    }
)
PLACEHOLDER = json.dumps({"description": "N/A", "participants": []})


def _body(answer: str, n: int) -> dict[str, Any]:
    return {
        "output": {"messages": [{"role": "assistant", "content": answer}]},
        "provider": {"id": "bedrock", "modelId": "anthropic.claude-sonnet-5-5"},
        "usage": {"inputTokens": 4, "outputTokens": 400},
        "diagnostics": {"promptVersion": 1, "invocationId": f"inv-{n}"},
        "generation": {
            "invocationId": f"inv-{n}",
            "model": {"id": "anthropic.claude-sonnet-5-5", "coordinate": "bedrock/sonnet"},
            "prompt": {"id": "prm-summary", "version": 1, "nameAtWrite": "Interview Summary"},
        },
    }


class FakeModels:
    """Queued jobs answered from ``answers`` in order, each after one running poll."""

    def __init__(self, answers: list[str], *, status: str = "completed"):
        self.answers = list(answers)
        self.status = status
        self.invocations: list[dict[str, Any]] = []
        self._seen: dict[str, int] = {}

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invocations.append(kwargs)
        return {"jobId": f"job-{len(self.invocations)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        seen = self._seen.get(job_id, 0)
        self._seen[job_id] = seen + 1
        if seen < 1:
            return {"jobId": job_id, "status": "running"}
        if self.status != "completed":
            return {"jobId": job_id, "status": self.status}
        n = int(job_id.split("-")[1])
        return {"jobId": job_id, "status": "completed", "result": _body(self.answers[n - 1], n)}


@pytest.fixture
def clock(monkeypatch):
    state = {"now": 100.0}

    def _sleep(seconds: float) -> None:
        state["now"] += seconds

    monkeypatch.setattr(h, "_sleep", _sleep)
    monkeypatch.setattr(h, "_monotonic", lambda: state["now"])
    return state


def _ctx(models: FakeModels | None, **overrides: Any) -> NodeContext:
    config = {
        "enabled": True,
        "transcript": TRANSCRIPT,
        "prompt": dict(PROMPT),
        "model": dict(MODEL),
        "onlyWhen": {"path": "kind", "equals": ["interview"]},
        **overrides,
    }
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="summarize-interview-segments",
        instance_id="n_summarize",
        version="1.0.1",
        config=config,
        models=models,
        logger=logging.getLogger("summarize-interview-segments-test"),
    )


def _run(ctx: NodeContext, data: dict[str, Any] | None = None):
    payload = data if data is not None else {"items": [MONOLOGUE, INTERVIEW], "topics": []}
    out = h.handler.__wrapped__(ctx, NodeInput(data=payload))
    assert_output_matches_manifest(out.data, MANIFEST)
    return out


def test_an_accepted_answer_describes_the_interview_and_its_named_participant(clock):
    models = FakeModels([GOOD])
    ctx = _ctx(models)
    out = _run(ctx)
    assert len(models.invocations) == 1  # the monologue is not an interview
    cues = json.loads(models.invocations[0]["prompt"]["slots"]["transcript"])
    assert [c["text"] for c in cues] == ["The deficit will halve by 2027."]
    assert cues[0]["speaker"] == "Jane Doe (finance minister, Treasury)"

    monologue, interview = out.data["items"]
    assert monologue == MONOLOGUE
    assert interview["description"] == DESCRIPTION
    assert interview["summary_status"] == "summarized"
    assert "summary_reason" not in interview
    named, unnamed = interview["participants"]
    assert named["description"] == SENTENCE
    assert "description" not in unnamed
    assert out.data["topics"] == []  # every other key passes through
    assert out.data["summaries"] == {"requested": 1, "summarized": 1, "skipped": 0}
    assert [c["invocationId"] for c in ctx.model_invocations] == ["inv-1"]


def test_a_rejected_answer_is_retried_then_keeps_the_short_line_and_stated_role(clock):
    models = FakeModels([PLACEHOLDER, PLACEHOLDER])
    ctx = _ctx(models, maxRetries=1)
    out = _run(ctx)
    assert len(models.invocations) == 2
    assert models.invocations[1]["input"]["reasoning"] == {"effort": "high"}
    interview = out.data["items"][1]
    assert interview["description"] == "Turn to the budget"
    assert interview["summary_status"] == "skipped"
    assert interview["summary_reason"] == "summary_rejected"
    assert interview["participants"][0]["description"] == "finance minister, Treasury"
    assert ctx.model_invocations == []


FIVE_SENTENCES = json.dumps(
    {
        "description": DESCRIPTION + " Opposition MPs called the plan unrealistic. "
        "Business groups welcomed the tax freeze. "
        "The Treasury will publish its forecasts next week.",
        "participants": [{"speaker_id": "SPEAKER_02", "name": "Jane Doe", "summary": SENTENCE}],
    }
)


def test_one_sentence_too_many_on_the_last_attempt_is_cut_to_the_limit(clock):
    """1.0.1: the cut answer is still the summary; the boundary label would be worse."""
    models = FakeModels([FIVE_SENTENCES, FIVE_SENTENCES])
    out = _run(_ctx(models, maxRetries=1))
    assert len(models.invocations) == 2  # the retry is still asked for first
    interview = out.data["items"][1]
    assert interview["summary_status"] == "summarized"
    assert interview["description"].startswith(DESCRIPTION)
    assert "next week" not in interview["description"]
    assert interview["participants"][0]["description"] == SENTENCE


def test_a_failed_job_is_skipped_and_never_fails_the_run(clock):
    out = _run(_ctx(FakeModels([GOOD], status="failed")))
    interview = out.data["items"][1]
    assert interview["summary_status"] == "skipped"
    assert interview["summary_reason"] == "model_error"


def test_an_interview_with_no_cue_is_skipped_without_a_call(clock):
    models = FakeModels([GOOD])
    out = _run(_ctx(models, transcript="[]"))
    assert models.invocations == []
    assert out.data["items"][1]["summary_reason"] == "transcript_unavailable"


def test_disabled_makes_no_call(clock):
    models = FakeModels([GOOD])
    out = _run(_ctx(models, enabled=False))
    assert models.invocations == []
    assert out.data["items"][1]["summary_reason"] == "disabled"
    assert out.data["items"][1]["description"] == "Turn to the budget"


def test_a_missing_item_list_is_a_configuration_error(clock):
    with pytest.raises(NodePermanentError):
        _run(_ctx(FakeModels([GOOD])), data={"segments": []})


def test_the_handler_calls_no_provider_sdk():
    source = (pathlib.Path(h.__file__)).read_text(encoding="utf-8")
    assert "boto3" not in source and "bedrock" not in source.lower()
