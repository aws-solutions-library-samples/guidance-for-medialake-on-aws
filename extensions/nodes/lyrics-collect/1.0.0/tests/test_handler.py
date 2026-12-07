"""Unit tests for the lyrics-collect node.

WHAT THESE EXIST TO CATCH

* **Output drift from `lyrics-transcribe`.** The two must emit the same sixteen keys, or a
  pipeline cannot swap the inline node for this pair without editing every metadata step
  downstream. Asserted as an explicit key set, because a missing key does not error — a
  template referencing it substitutes the literal `"{{nodes...}}"` string, which a governed
  namespace persists verbatim or 422s on.
* **Reading the job id from only one of its three homes.** The shape depends on how the
  execution was resumed. A node reading only the flat field works in a manual re-run and
  fails on the event path, or the reverse.
* **Clamping against the wrong bound.** `duration_seconds` is carried across the wait from
  submit; re-deriving it here would let an asset whose record changed mid-execution clamp
  against a different number than the regions were chosen against. And a cue ending past
  the media discards the WHOLE batch at the segment plane, which validates
  all-or-nothing — trimming one cue is the alternative to losing the transcript.
* **Treating an upstream skip as a failure.** An instrumental asset legitimately arrives
  with no job. Raising would fail a pipeline over a song with no words in it.
* **Swallowing a failed job.** The opposite error: a job that did not succeed must raise,
  not return an empty transcript that reads as "this track is instrumental".
* **Acting on a probable loop.** Repeated lyrics are normal in music; a node that truncated
  them would delete what the singer sang. Report, never act.

"""

from __future__ import annotations

import logging
from typing import Any

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

#: The exact surface `lyrics-transcribe` emits. Stated literally rather than imported,
#: because importing it from the other node would make the two agree by construction and
#: prove nothing about the contract this test exists to protect.
EXPECTED_KEYS = {
    "text",
    "language",
    "segments",
    "segment_count",
    "character_count",
    "asset_id",
    "model_id",
    "duration_seconds",
    "region_count",
    "clamped_count",
    "dropped_count",
    "quality",
    "skipped",
    "skipped_reason",
    "status",
    "transcript_summary",
}


class _Models:
    def __init__(self, job: dict[str, Any] | None = None) -> None:
        self.job_ids: list[str] = []
        self._job = job if job is not None else _job()

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.job_ids.append(job_id)
        return self._job


def _cue(start: float, duration: float, text: str = "hot to go") -> dict[str, Any]:
    return {
        "timeRange": {
            "startTime": {"value": start, "rate": 1},
            "duration": {"value": duration, "rate": 1},
        },
        "text": text,
        "speaker": None,
        "confidence": 0.8,
    }


def _job(**overrides: Any) -> dict[str, Any]:
    job = {
        "jobId": "job-1",
        "status": "succeeded",
        "result": {
            "output": {
                "text": "hot to go",
                "language": "en",
                "segments": [_cue(1.0, 2.0)],
                "quality": {"score": 0.8, "compressionRatio": 1.2, "probableLoop": False},
            },
            "provider": {"providerId": "internal", "providerModelId": "whisper-small-onnx"},
        },
    }
    job.update(overrides)
    return job


def _ctx(config: dict[str, Any], *, models: Any = None) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="lyrics-collect",
        instance_id="n_lc0001",
        version="1.0.0",
        config=config,
        models=models if models is not None else _Models(),
        assets=None,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _upstream(**overrides: Any) -> dict[str, Any]:
    data = {
        "asset_id": "a-1",
        "job_id": "job-1",
        "event_source": "media-lake.models",
        "language": "en",
        "translate": False,
        "duration_seconds": 120.0,
        "regions": [],
        "region_count": 0,
        "model": "lyrics-transcribe-default",
        "skipped": False,
    }
    data.update(overrides)
    return data


def _run(config: dict[str, Any], data: dict[str, Any], **ctx_kwargs: Any):
    ctx = _ctx(config, **ctx_kwargs)
    return ctx, h.handler.__wrapped__(ctx, NodeInput(data=data))


# ── The output contract ───────────────────────────────────────────────


class TestTheOutputMatchesTheInlineNode:
    def test_the_success_surface_is_the_expected_sixteen_keys(self):
        _, out = _run({}, _upstream())
        assert set(out.data) == EXPECTED_KEYS

    def test_the_empty_surface_is_the_same_sixteen_keys(self):
        job = _job(result={"output": {"text": "", "segments": []}, "provider": {}})
        _, out = _run({}, _upstream(), models=_Models(job))
        assert set(out.data) == EXPECTED_KEYS

    def test_the_upstream_skip_surface_is_the_same_sixteen_keys(self):
        _, out = _run({}, {"asset_id": "a-1", "skipped": True, "skipped_reason": "no_music"})
        assert set(out.data) == EXPECTED_KEYS

    def test_cues_come_back_in_otio_shape_with_the_summary(self):
        _, out = _run({}, _upstream())
        assert out.data["segment_count"] == 1
        # `start_time`, not `startTime`: `clamp_segments` emits the SEGMENT PLANE's
        # spelling, which is the domain's snake_case, while the Models Service REST payload
        # spells it `startTime`. The node crosses that boundary, so the output is already in
        # the shape update-asset-metadata writes — no reshaping downstream.
        assert out.data["segments"][0]["timeRange"]["start_time"]["value"] == 1.0
        assert out.data["transcript_summary"]["transcriptQualityScore"] == 0.8


# ── Finding the job ───────────────────────────────────────────────────


class TestItFindsTheJobIdWhereverTheWaitLeftIt:
    def test_the_flat_field(self):
        models = _Models()
        _run({}, _upstream(), models=models)
        assert models.job_ids == ["job-1"]

    def test_a_nested_job_handle(self):
        models = _Models()
        data = _upstream()
        del data["job_id"]
        data["job_handle"] = {"job_id": "job-1"}
        _run({}, data, models=models)
        assert models.job_ids == ["job-1"]

    def test_the_completion_payload(self):
        models = _Models()
        data = _upstream()
        del data["job_id"]
        data["completion_result"] = {"job_id": "job-1"}
        _run({}, data, models=models)
        assert models.job_ids == ["job-1"]

    def test_no_job_id_anywhere_is_a_named_failure(self):
        data = _upstream()
        del data["job_id"]
        with pytest.raises(RuntimeError, match="no job_id in the upstream output"):
            _run({}, data)


# ── The clamp ─────────────────────────────────────────────────────────


class TestTheClampUsesTheCarriedBound:
    def test_a_cue_overshooting_the_media_is_trimmed_not_dropped(self):
        """The segment plane validates a batch all-or-nothing, so one long cue would
        discard the whole transcript."""
        job = _job(
            result={
                "output": {"text": "x", "language": "en", "segments": [_cue(119.0, 5.0)]},
                "provider": {},
            }
        )
        _, out = _run({}, _upstream(duration_seconds=120.0), models=_Models(job))
        assert out.data["clamped_count"] == 1
        assert out.data["segment_count"] == 1
        time_range = out.data["segments"][0]["timeRange"]
        end = time_range["start_time"]["value"] + time_range["duration"]["value"]
        assert end <= 120.0

    def test_the_bound_comes_from_the_submit_node_not_from_here(self):
        """Asserted by giving the two halves DIFFERENT numbers: only the carried one can
        produce this clamp, so a re-probe here would fail the assertion."""
        job = _job(
            result={
                "output": {"text": "x", "language": "en", "segments": [_cue(50.0, 20.0)]},
                "provider": {},
            }
        )
        _, out = _run({}, _upstream(duration_seconds=60.0), models=_Models(job))
        assert out.data["duration_seconds"] == 60.0
        assert out.data["clamped_count"] == 1

    def test_without_a_carried_duration_the_transcript_extent_is_published(self):
        """Publishing 0 would tell every consumer the asset has no length."""
        _, out = _run({}, _upstream(duration_seconds=None))
        assert out.data["duration_seconds"] == pytest.approx(3.0)


# ── Failure and skip ──────────────────────────────────────────────────


class TestFailureAndSkipAreDistinguished:
    def test_a_failed_job_raises_rather_than_returning_an_empty_transcript(self):
        """An empty return would read as "this track is instrumental", which is a different
        and much worse claim than "the job failed"."""
        job = _job(status="failed", result={"error": {"message": "boom"}})
        with pytest.raises(RuntimeError, match="not 'succeeded'"):
            _run({}, _upstream(), models=_Models(job))

    def test_an_upstream_skip_returns_the_empty_result_without_calling_the_service(self):
        models = _Models()
        _, out = _run({}, {"asset_id": "a-1", "skipped": True, "skipped_reason": "no_music"})
        assert out.data["skipped"] is True
        assert out.data["skipped_reason"] == "no_music"
        assert models.job_ids == []

    def test_no_usable_cues_is_a_skip_by_default(self):
        job = _job(result={"output": {"text": "", "segments": []}, "provider": {}})
        _, out = _run({}, _upstream(), models=_Models(job))
        assert out.data["skipped"] is True
        assert out.data["skipped_reason"] == "no_lyrics"
        assert out.data["status"] == "empty"

    def test_fail_on_empty_turns_it_into_a_failure(self):
        job = _job(result={"output": {"text": "", "segments": []}, "provider": {}})
        with pytest.raises(RuntimeError, match="failOnEmpty"):
            _run({"failOnEmpty": True}, _upstream(), models=_Models(job))


# ── The loop signal ───────────────────────────────────────────────────


class TestAProbableLoopIsReportedNotActedOn:
    def test_the_cues_survive_a_probable_loop(self):
        """Repeated lyrics are normal in music. Truncating them would delete what the
        singer sang, so the flag is carried and the transcript is not touched."""
        job = _job(
            result={
                "output": {
                    "text": "bye bye bye",
                    "language": "en",
                    "segments": [_cue(1.0, 2.0, "bye"), _cue(3.0, 2.0, "bye")],
                    "quality": {"score": 0.27, "compressionRatio": 7.1, "probableLoop": True},
                },
                "provider": {},
            }
        )
        _, out = _run({}, _upstream(), models=_Models(job))
        assert out.data["segment_count"] == 2
        assert out.data["quality"]["probableLoop"] is True
        assert out.data["transcript_summary"]["transcriptProbableLoop"] is True


def test_ctx_models_none_is_reported_as_wiring():
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="lyrics-collect",
        instance_id="n_lc0001",
        version="1.0.0",
        config={},
        models=None,
        assets=None,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    with pytest.raises(RuntimeError, match="ctx.models is not configured"):
        h.handler.__wrapped__(ctx, NodeInput(data=_upstream()))



# ── Rebasing a cropped stem into asset time ───────────────────────────


class TestTheRegionOffsetReachesTheClamp:
    """`regionStartMs` is the fix for cues that describe the stem, not the asset.

    The runner is given `regions: []` (the whole file), so it performs no rebase of its
    own — which is what makes this the single rebase point. If the upstream ever feeds a
    region-cropped stem, its cues start at zero and, published unshifted, claim the song
    starts at the top of the asset. That is the "lyrics begin 20 seconds in but the
    timeline says 0" failure, and it is invisible in the output because the cues still
    look like perfectly ordinary cues.
    """

    def test_the_configured_offset_shifts_the_cues(self):
        _, out = _run({"regionStartMs": 20000}, _upstream())

        start = out.data["segments"][0]["timeRange"]["start_time"]
        # The fixture cue is 1.0s -> 2.0s in stem time.
        assert start["value"] / (start["rate"] or 1) == 21.0

    def test_no_offset_leaves_the_cues_where_the_runner_put_them(self):
        _, out = _run({}, _upstream())

        start = out.data["segments"][0]["timeRange"]["start_time"]
        assert start["value"] / (start["rate"] or 1) == 1.0

    def test_a_malformed_offset_costs_the_rebase_not_the_transcript(self):
        # Loud in the log, but the cues survive: losing a transcript to a bad config value
        # is worse than publishing it un-rebased, and the log line names the field.
        _, out = _run({"regionStartMs": "twenty"}, _upstream())

        assert out.data["segment_count"] == 1
        start = out.data["segments"][0]["timeRange"]["start_time"]
        assert start["value"] / (start["rate"] or 1) == 1.0

    def test_a_negative_offset_is_floored_at_zero(self):
        # Shifting cues EARLIER than the asset start would put them at negative time,
        # which the segment plane rejects for the whole batch.
        _, out = _run({"regionStartMs": -5000}, _upstream())

        start = out.data["segments"][0]["timeRange"]["start_time"]
        assert start["value"] / (start["rate"] or 1) == 1.0



class TestTheClampBoundComesFromConfig:
    """`wait-for-async-job` forwards none of the submit node's data.

    Its output is `job_handle`, `output_paths`, `terminal_status` and friends — measured
    on a real execution — so a duration "carried across the wait" never arrives. The clamp
    therefore ran with `None` on every asset since the node shipped, which clamps nothing,
    and the summary published the transcript's own extent as the media duration: 53s for a
    120.05s asset.
    """

    def test_config_supplies_the_bound_when_the_payload_has_none(self):
        upstream = _upstream()
        del upstream["duration_seconds"]
        _, out = _run({"durationSeconds": 120.05}, upstream)

        assert out.data["duration_seconds"] == 120.05
        assert out.data["transcript_summary"]["transcriptDurationSeconds"] == 120.05

    def test_config_wins_over_the_payload(self):
        # The payload's value is whatever happened to survive; the template ref is what
        # the pipeline author declared. Preferring config makes the declared value
        # authoritative rather than accidental.
        _, out = _run({"durationSeconds": 120.05}, _upstream(duration_seconds=53.0))

        assert out.data["duration_seconds"] == 120.05

    def test_a_malformed_config_bound_falls_back_to_the_payload(self):
        _, out = _run({"durationSeconds": "long"}, _upstream(duration_seconds=99.0))

        assert out.data["duration_seconds"] == 99.0

    def test_the_bound_actually_clamps(self):
        # The whole point: a cue past the media is trimmed rather than published.
        job = _job(
            result={
                "output": {
                    "text": "over the end",
                    "segments": [_cue(9.0, 30.0)],
                },
                "provider": {},
            }
        )
        _, out = _run({"durationSeconds": 10.0}, _upstream(), models=_Models(job))

        assert out.data["clamped_count"] == 1
        tr = out.data["segments"][0]["timeRange"]
        end = tr["start_time"]["value"] / (tr["start_time"]["rate"] or 1) + tr["duration"][
            "value"
        ] / (tr["duration"]["rate"] or 1)
        assert end == 10.0
