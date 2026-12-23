"""guard-partition-output: reject a placeholder partition, retry it, then fail.

The Models Service is a fake that records every submission and answers queued jobs from
a script; the clock is fake, so a retry's polling runs instantly.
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
PROMPT = {"promptId": "prm-dialogue", "range": "^1"}
CUES = json.dumps(
    [
        {"start_time": "00:00:00.000", "end_time": "00:20:00.000", "text": "a"},
        {"start_time": "00:20:00.000", "end_time": "00:40:00.000", "text": "b"},
        {"start_time": "00:40:00.000", "end_time": "01:00:00.000", "text": "c"},
    ]
)
SLOTS = {
    "transcript": CUES,
    "chunk_start_time": "00:00:00.000",
    "chunk_end_time": "01:00:00.000",
    "total_duration": "01:00:00.000",
    "transcript_duration": "01:00:00.000",
}


def _segment(start: str, end: str, **overrides: Any) -> dict[str, Any]:
    return {
        "start_time": start,
        "end_time": end,
        "subject": "An interview",
        "kind": "interview",
        "boundary_reason": "speaker change",
        "participants": [],
        "mentioned_people": [],
        "topics": [],
        "locations": [],
        **overrides,
    }


#: The hour-09 answer: one segment, "x" in every free-text field.
PLACEHOLDER = json.dumps(
    {
        "segments": [
            {
                "start_time": "x",
                "end_time": "x",
                "subject": "x",
                "kind": "interview",
                "boundary_reason": "x",
                "participants": [],
                "mentioned_people": [],
                "topics": [],
                "locations": [],
            }
        ]
    }
)
GOOD = json.dumps(
    {
        "segments": [
            _segment("00:00:00.000", "00:30:00.000"),
            _segment("00:30:00.000", "01:00:00.000", kind="monologue"),
        ]
    }
)


def _upstream(analysis: str) -> dict[str, Any]:
    """The collect step's output, as analyze-text 1.2.3 emits it."""
    return {
        "analysis": analysis,
        "provider": {"id": "bedrock", "modelId": "anthropic.claude-sonnet-5-5"},
        "usage": {"inputTokens": 9000, "outputTokens": 93},
        "prompt_id": "prm-dialogue",
        "prompt_diagnostics": {"promptVersion": 1},
        "job_id": "job-0",
        "async": True,
    }


def _body(analysis: str, n: int) -> dict[str, Any]:
    return {
        "output": {"messages": [{"role": "assistant", "content": analysis}]},
        "provider": {"id": "bedrock", "modelId": "anthropic.claude-sonnet-5-5"},
        "usage": {"inputTokens": 9000, "outputTokens": 1200},
        "diagnostics": {"promptVersion": 1, "invocationId": f"inv-{n}"},
    }


class FakeModels:
    """Queued jobs answered from ``answers`` in order; each job reports ``polls`` running
    states before it finishes (``None`` for a job that never finishes)."""

    def __init__(self, answers: list[str], *, polls: int | None = 1, status: str = "completed"):
        self.answers = list(answers)
        self.polls = polls
        self.status = status
        self.invocations: list[dict[str, Any]] = []
        self.gets: list[str] = []
        self._seen: dict[str, int] = {}

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invocations.append(kwargs)
        return {"jobId": f"job-{len(self.invocations)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.gets.append(job_id)
        seen = self._seen.get(job_id, 0)
        self._seen[job_id] = seen + 1
        if self.polls is None or seen < self.polls:
            return {"jobId": job_id, "status": "running"}
        if self.status != "completed":
            return {
                "jobId": job_id,
                "status": self.status,
                "error": {"code": "ThrottlingException", "message": "slow down"},
            }
        n = int(job_id.split("-")[1])
        return {"jobId": job_id, "status": "completed", "result": _body(self.answers[n - 1], n)}


@pytest.fixture
def clock(monkeypatch):
    state = {"now": 100.0, "sleeps": []}

    def _sleep(seconds: float) -> None:
        state["sleeps"].append(seconds)
        state["now"] += seconds

    monkeypatch.setattr(h, "_sleep", _sleep)
    monkeypatch.setattr(h, "_monotonic", lambda: state["now"])
    return state


def _ctx(models: FakeModels | None, **overrides: Any) -> NodeContext:
    config = {
        "retryOnDegenerate": True,
        "maxRetries": 2,
        "minCoverageFraction": 0.5,
        "cues": CUES,
        "prompt": dict(PROMPT),
        "model": dict(MODEL),
        "variables": dict(SLOTS),
        "maxTokens": 40000,
        "reasoningEffort": "low",
        **overrides,
    }
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="guard-partition-output",
        instance_id="n_partition_guard",
        version="1.1.0",
        config=config,
        models=models,
        logger=logging.getLogger("guard-partition-output-test"),
    )


def _run(ctx: NodeContext, analysis: str):
    out = h.handler.__wrapped__(ctx, NodeInput(data=_upstream(analysis)))
    assert_output_matches_manifest(out.data, MANIFEST)
    return out


# ---------------------------------------------------------------- the check


def test_the_hour_09_placeholder_is_degenerate():
    assert h.degenerate_reasons(PLACEHOLDER, CUES, 0.5) == ["unparseable_time"]


@pytest.mark.parametrize(
    ("analysis", "reason"),
    [
        (json.dumps({"segments": []}), "segments_empty"),
        (json.dumps({"other": []}), "segments_missing"),
        (json.dumps({"segments": "none"}), "segments_missing"),
        ("not json", "not_a_json_object"),
        (json.dumps([1, 2]), "not_a_json_object"),
        (json.dumps({"segments": [_segment("00:10:00", "nope")]}), "unparseable_time"),
        (
            json.dumps({"segments": [_segment("00:40:00", "00:10:00"), _segment("0", "3600")]}),
            "end_not_after_start",
        ),
        (json.dumps({"segments": [_segment("00:00:00", "00:10:00")]}), "low_coverage"),
    ],
)
def test_degenerate_shapes_are_named(analysis, reason):
    assert reason in h.degenerate_reasons(analysis, CUES, 0.5)


def test_a_good_partition_has_no_reasons_and_overlaps_are_not_double_counted():
    assert h.degenerate_reasons(GOOD, CUES, 0.5) == []
    overlapping = json.dumps(
        {"segments": [_segment("00:00:00", "00:20:00"), _segment("00:05:00", "00:25:00")]}
    )
    assert h.degenerate_reasons(overlapping, CUES, 0.5) == ["low_coverage"]
    assert h.degenerate_reasons(overlapping, CUES, 0.4) == []


def test_a_stretch_with_no_cue_is_not_counted_against_the_answer():
    """1.3.1: a live window's cues (look-back included) held a 67 s silent gap. The
    answer covered every cue, and 1.3.0 measured 0.47 of the first-to-last span."""
    cues = json.dumps(
        [
            {"start_time": "00:55:51.803", "end_time": "00:56:00.000", "text": "a"},
            {"start_time": "00:56:00.202", "end_time": "00:56:05.812", "text": "b"},
            {"start_time": "00:57:13.603", "end_time": "00:57:36.973", "text": "c"},
            {"start_time": "00:57:36.973", "end_time": "00:58:00.000", "text": "d"},
        ]
    )
    answer = json.dumps(
        {
            "segments": [
                _segment("00:55:51.803", "00:56:05.812", kind="monologue"),
                _segment("00:57:13.603", "00:58:00.000", kind="ad_break"),
            ]
        }
    )
    assert h.degenerate_reasons(answer, cues, 0.5) == []
    assert h.coverage_fraction(answer, cues) == pytest.approx(1.0)
    # Leaving the second stretch of speech out is still low coverage.
    first_only = json.dumps({"segments": [_segment("00:55:51.803", "00:56:05.812")]})
    assert h.degenerate_reasons(first_only, cues, 0.5) == ["low_coverage"]


def test_coverage_off_or_unreadable_cues_skip_the_coverage_check():
    short = json.dumps({"segments": [_segment("00:00:00", "00:01:00")]})
    assert h.degenerate_reasons(short, CUES, 0) == []
    assert h.degenerate_reasons(short, "[]", 0.5) == []


# ---------------------------------------------------------------- the step


def test_a_good_partition_passes_through_without_a_model_call(clock):
    models = FakeModels([])
    out = _run(_ctx(models), GOOD)
    assert models.invocations == [] and models.gets == []
    assert out.data["analysis"] == GOOD
    assert out.data["job_id"] == "job-0" and out.data["async"] is True
    assert out.data["prompt_id"] == "prm-dialogue"
    assert out.data["usage"] == {"inputTokens": 9000, "outputTokens": 93}
    assert out.data["prompt_diagnostics"] == {"promptVersion": 1}
    assert out.data["attempts"] == 1 and out.data["retried"] is False
    assert out.data["degenerate_reasons"] == []
    assert out.data["attempt_efforts"] == ["low"]


def test_a_placeholder_then_a_good_retry_succeeds_on_the_second_attempt(clock):
    models = FakeModels([GOOD])
    ctx = _ctx(models)
    out = _run(ctx, PLACEHOLDER)
    assert out.data["attempts"] == 2 and out.data["retried"] is True
    assert out.data["analysis"] == GOOD
    assert out.data["job_id"] == "job-1" and out.data["async"] is True
    assert out.data["usage"] == {"inputTokens": 9000, "outputTokens": 1200}
    assert out.data["degenerate_reasons"] == [{"attempt": 1, "reasons": ["unparseable_time"]}]
    assert models.gets == ["job-1", "job-1"]
    assert clock["sleeps"] == [h.POLL_SECONDS]
    assert len(ctx.model_invocations) == 1


def test_every_retry_resubmits_the_partition_request_and_only_the_kept_one_is_recorded(clock):
    models = FakeModels([PLACEHOLDER, GOOD])
    ctx = _ctx(models)
    out = _run(ctx, PLACEHOLDER)
    assert out.data["attempts"] == 3
    assert len(models.invocations) == 2
    for call in models.invocations:
        assert call["model"] == MODEL
        assert call["mode"] == "chat"
        assert call["async_"] is True
        assert call["input"] == {"maxTokens": 40000, "reasoning": {"effort": "low"}}
        assert call["prompt"] == {
            "type": "prompt_service",
            "promptRef": {"promptId": "prm-dialogue", "range": "^1"},
            "variables": SLOTS,
        }
        assert call["metadata"]["instanceId"] == "n_partition_guard"
    assert models.invocations[0] == models.invocations[1]
    # The placeholder retry (inv-1) is not credited; the answer kept came from inv-2.
    assert [c["invocationId"] for c in ctx.model_invocations] == ["inv-2"]


def test_a_failed_run_records_no_invocation(clock):
    models = FakeModels([PLACEHOLDER, PLACEHOLDER])
    ctx = _ctx(models)
    with pytest.raises(NodePermanentError):
        _run(ctx, PLACEHOLDER)
    assert ctx.model_invocations == []


def test_retries_exhausted_fail_the_step(clock):
    models = FakeModels([PLACEHOLDER, PLACEHOLDER])
    with pytest.raises(NodePermanentError, match=r"degenerate \(unparseable_time\) after 3"):
        _run(_ctx(models), PLACEHOLDER)
    assert len(models.invocations) == 2


def test_retry_off_fails_at_once_without_a_model_call(clock):
    models = FakeModels([GOOD])
    with pytest.raises(NodePermanentError, match="retry is off"):
        _run(_ctx(models, retryOnDegenerate=False), PLACEHOLDER)
    assert models.invocations == []


def test_zero_retries_fails_at_once(clock):
    models = FakeModels([GOOD])
    with pytest.raises(NodePermanentError, match="after 1 attempt"):
        _run(_ctx(models, maxRetries=0), json.dumps({"segments": []}))
    assert models.invocations == []


def test_a_retried_job_that_does_not_finish_in_time_fails(clock):
    models = FakeModels([GOOD], polls=None)
    with pytest.raises(NodePermanentError, match="did not finish"):
        _run(_ctx(models), PLACEHOLDER)
    assert sum(clock["sleeps"]) == pytest.approx(h.RETRY_BUDGET_SECONDS)


def test_a_retried_job_that_fails_fails_the_step(clock):
    models = FakeModels([GOOD], status="failed")
    with pytest.raises(NodePermanentError, match="finished as 'failed'"):
        _run(_ctx(models), PLACEHOLDER)


@pytest.mark.parametrize(
    "overrides",
    [
        {"maxRetries": 4},
        {"maxRetries": -1},
        {"minCoverageFraction": 2},
        {"retryOnDegenerate": "maybe"},
    ],
)
def test_out_of_range_settings_are_refused(clock, overrides):
    with pytest.raises(NodePermanentError):
        _run(_ctx(FakeModels([]), **overrides), GOOD)


def test_an_unresolved_slot_is_refused_before_a_retry(clock):
    models = FakeModels([GOOD])
    slots = {**SLOTS, "transcript": "{{nodes.load_output.output.transcript}}"}
    with pytest.raises(NodePermanentError, match="unresolved"):
        _run(_ctx(models, variables=slots), PLACEHOLDER)
    assert models.invocations == []


# ---------------------------------------------------------------- retry effort (1.1.0)


def test_retries_are_sent_at_the_retry_effort_and_the_first_effort_is_reported(clock):
    models = FakeModels([PLACEHOLDER, GOOD])
    out = _run(_ctx(models, retryReasoningEffort="high"), PLACEHOLDER)
    assert [c["input"] for c in models.invocations] == [
        {"maxTokens": 40000, "reasoning": {"effort": "high"}},
        {"maxTokens": 40000, "reasoning": {"effort": "high"}},
    ]
    assert out.data["attempt_efforts"] == ["low", "high", "high"]


@pytest.mark.parametrize("value", [None, "", "same"])
def test_same_or_unset_retry_effort_repeats_the_first_request(clock, value):
    models = FakeModels([GOOD])
    out = _run(_ctx(models, retryReasoningEffort=value), PLACEHOLDER)
    assert models.invocations[0]["input"] == {"maxTokens": 40000, "reasoning": {"effort": "low"}}
    assert out.data["attempt_efforts"] == ["low", "low"]


def test_a_retry_effort_of_none_sends_no_reasoning_setting(clock):
    models = FakeModels([GOOD])
    _run(_ctx(models, retryReasoningEffort="none"), PLACEHOLDER)
    assert models.invocations[0]["input"] == {"maxTokens": 40000}


@pytest.mark.parametrize("overrides", [{"retryReasoningEffort": "max"}, {"reasoningEffort": "x"}])
def test_an_unknown_effort_is_refused(clock, overrides):
    with pytest.raises(NodePermanentError, match="must be one of"):
        _run(_ctx(FakeModels([]), **overrides), GOOD)


# ---------------------------------------------------------------- 1.2.0 raced retry


def test_raced_efforts_submit_both_at_once_and_keep_the_first_usable_answer(clock):
    models = FakeModels([PLACEHOLDER, GOOD])
    ctx = _ctx(models, retryReasoningEffort="medium,high")
    out = _run(ctx, PLACEHOLDER)
    assert [c["input"]["reasoning"]["effort"] for c in models.invocations] == ["medium", "high"]
    assert out.data["attempts"] == 2 and out.data["attempt_efforts"] == ["low", "high"]
    assert out.data["job_id"] == "job-2"
    assert [c["invocationId"] for c in ctx.model_invocations] == ["inv-2"]


def test_a_raced_round_with_every_answer_degenerate_counts_one_attempt(clock):
    models = FakeModels([PLACEHOLDER, PLACEHOLDER, GOOD, PLACEHOLDER])
    out = _run(_ctx(models, retryReasoningEffort="medium,high"), PLACEHOLDER)
    assert out.data["attempts"] == 3
    assert out.data["attempt_efforts"] == ["low", "medium+high", "medium"]
    assert len(models.invocations) == 4


def test_a_single_retry_effort_is_1_1_0s_request():
    assert h._retry_efforts({"retryReasoningEffort": "high", "reasoningEffort": "low"}) == ["high"]
    assert h._retry_efforts({"reasoningEffort": "low"}) == ["low"]
    with pytest.raises(NodePermanentError):
        h._retry_efforts({"retryReasoningEffort": "medium,extreme"})


# ---------------------------------------------------------------- 1.3.0: the submitted job


class FirstJobModels(FakeModels):
    """``job-0`` is the partition step's own job: ``first`` is its answer, or ``None``
    when it fails; later jobs are the retries, answered from ``answers``."""

    def __init__(self, first: str | None, answers: list[str], *, first_polls: int = 3):
        super().__init__(answers, polls=0)
        self.first = first
        self.first_polls = first_polls

    def get_job(self, job_id: str) -> dict[str, Any]:
        if job_id != "job-0":
            return super().get_job(job_id)
        self.gets.append(job_id)
        seen = self._seen.get(job_id, 0)
        self._seen[job_id] = seen + 1
        if seen < self.first_polls:
            return {"jobId": job_id, "status": "running"}
        if self.first is None:
            return {
                "jobId": job_id,
                "status": "failed",
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "Model did not produce a schema-conformant object "
                    "(finishReason: content-filter)",
                },
            }
        return {"jobId": job_id, "status": "completed", "result": _body(self.first, 0)}


def _handle() -> dict[str, Any]:
    """analyze-text 1.3.0's submit output."""
    return {
        "event_source": "media-lake.models",
        "job_id": "job-0",
        "metadata": {"prompt_id": "prm-dialogue", "alias": "latest", "job_id": "job-0"},
        "status": "queued",
        "async": True,
        "estimated_completion_seconds": None,
        "prompt_id": "prm-dialogue",
    }


def _run_handle(ctx: NodeContext):
    out = h.handler.__wrapped__(ctx, NodeInput(data=_handle()))
    assert_output_matches_manifest(out.data, MANIFEST)
    return out


def test_the_submitted_job_is_polled_every_second_and_read(clock):
    models = FirstJobModels(GOOD, [])
    out = _run_handle(_ctx(models))
    assert models.invocations == [] and models.gets == ["job-0"] * 4
    assert clock["sleeps"] == [h.FIRST_POLL_SECONDS] * 3
    assert out.data["analysis"] == GOOD
    assert (out.data["job_id"], out.data["async"], out.data["attempts"]) == ("job-0", True, 1)
    assert out.data["prompt_id"] == "prm-dialogue"
    assert out.data["usage"] == {"inputTokens": 9000, "outputTokens": 1200}


def test_a_failed_partition_job_is_retried_instead_of_failing_the_run(clock):
    models = FirstJobModels(None, [GOOD])
    out = _run_handle(_ctx(models, retryReasoningEffort="high"))
    assert out.data["analysis"] == GOOD
    assert out.data["retried"] is True and out.data["job_id"] == "job-1"
    assert out.data["degenerate_reasons"] == [{"attempt": 1, "reasons": ["job_failed"]}]
    assert out.data["attempt_efforts"] == ["low", "high"]
    assert models.invocations[0]["input"]["reasoning"] == {"effort": "high"}


def test_a_degenerate_answer_from_the_submitted_job_is_retried(clock):
    models = FirstJobModels(PLACEHOLDER, [GOOD])
    out = _run_handle(_ctx(models))
    assert out.data["analysis"] == GOOD and out.data["attempts"] == 2
    assert out.data["degenerate_reasons"] == [{"attempt": 1, "reasons": ["unparseable_time"]}]


def test_a_failed_partition_job_with_retry_off_fails_the_step(clock):
    with pytest.raises(NodePermanentError, match="job_failed"):
        _run_handle(_ctx(FirstJobModels(None, []), retryOnDegenerate=False))


def test_a_submitted_job_that_never_finishes_is_given_up_and_retried(clock):
    """Round-6 validation: a stuck partition job held the window run for 5 min 21 s."""
    models = FirstJobModels(GOOD, [GOOD], first_polls=10_000)
    out = _run_handle(_ctx(models))
    assert out.data["analysis"] == GOOD and out.data["job_id"] == "job-1"
    assert out.data["degenerate_reasons"] == [{"attempt": 1, "reasons": ["job_timeout"]}]
    assert sum(clock["sleeps"][: models.gets.count("job-0") - 1]) == pytest.approx(
        h.FIRST_JOB_BUDGET_SECONDS
    )


def test_a_submitted_job_that_never_finishes_with_retry_off_fails_the_step(clock):
    models = FirstJobModels(GOOD, [], first_polls=10_000)
    with pytest.raises(NodePermanentError, match="job_timeout"):
        _run_handle(_ctx(models, retryOnDegenerate=False))


# ---------------------------------------------------------------- 1.3.0: an ad break

#: An ad-break answer: two real segments that leave most of the cue span uncovered.
SPARSE = json.dumps(
    {"segments": [_segment("00:00:00.000", "00:10:00.000", kind="ad_break"),
                  _segment("00:50:00.000", "00:55:00.000", kind="programme_frame")]}
)  # fmt: skip
SPARSER = json.dumps({"segments": [_segment("00:00:00.000", "00:05:00.000", kind="ad_break")]})


def test_only_low_coverage_after_the_last_retry_keeps_the_best_covering_answer(clock):
    """Round-6 validation: a window inside an ad break failed its run on three answers
    that were all real partitions below the coverage minimum."""
    models = FirstJobModels(SPARSER, [SPARSE, SPARSER, SPARSER, SPARSER])
    ctx = _ctx(models, retryReasoningEffort="medium,high")
    out = _run_handle(ctx)
    assert out.data["accepted_below_coverage"] is True
    assert out.data["analysis"] == SPARSE and out.data["job_id"] == "job-1"
    assert out.data["attempts"] == 3
    assert [d["reasons"] for d in out.data["degenerate_reasons"]] == [["low_coverage"]] * 3
    assert [c["invocationId"] for c in ctx.model_invocations] == ["inv-1"]


def test_a_rejected_raced_round_reports_its_own_reasons(clock):
    models = FirstJobModels(PLACEHOLDER, [PLACEHOLDER, SPARSER, GOOD, GOOD])
    out = _run_handle(_ctx(models, retryReasoningEffort="medium,high"))
    assert out.data["degenerate_reasons"] == [
        {"attempt": 1, "reasons": ["unparseable_time"]},
        {"attempt": 2, "reasons": ["unparseable_time", "low_coverage"]},
    ]
    assert out.data["analysis"] == GOOD and out.data["accepted_below_coverage"] is False


def test_low_coverage_with_the_last_resort_off_fails_the_step(clock):
    models = FirstJobModels(SPARSER, [SPARSER, SPARSER])
    with pytest.raises(NodePermanentError, match=r"low_coverage\) after 3"):
        _run_handle(_ctx(models, acceptLowCoverageLastResort=False))


def test_a_placeholder_is_never_kept_as_the_last_resort(clock):
    models = FirstJobModels(PLACEHOLDER, [PLACEHOLDER, PLACEHOLDER])
    with pytest.raises(NodePermanentError, match="unparseable_time"):
        _run_handle(_ctx(models))


def test_a_raced_round_that_does_not_finish_counts_as_one_attempt(clock):
    class Stuck(FirstJobModels):
        def get_job(self, job_id: str) -> dict[str, Any]:
            if job_id in ("job-1", "job-2"):
                self.gets.append(job_id)
                return {"jobId": job_id, "status": "running"}
            return super().get_job(job_id)

    models = Stuck(PLACEHOLDER, [GOOD, GOOD, GOOD, GOOD], first_polls=0)
    out = _run_handle(_ctx(models, retryReasoningEffort="medium,high"))
    assert out.data["degenerate_reasons"][1] == {"attempt": 2, "reasons": ["job_timeout"]}
    assert out.data["analysis"] == GOOD and out.data["job_id"] in ("job-3", "job-4")
