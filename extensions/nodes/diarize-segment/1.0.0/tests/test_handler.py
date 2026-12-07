"""The collect half: reading a finished segmentation job into regions.

The derivation itself is pinned in ``test_segmentation.py``. What is left here is the
job-reading boundary, and the assertions worth having are the refusals — every one of
these would otherwise produce a *plausible* result:

* a failed job read as empty regions is indistinguishable from a silent asset;
* a missing ``frameDurationSec`` defaulted locally places every region at the wrong time
  without raising;
* runs that disagree with the declared frame count mean the encoding is not what this
  node thinks it is, and every region after the discrepancy is misplaced.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import handler, resolve_job_id, segment_config_from
from node_middleware import NodeContractError, NodeInput

_run = handler.__wrapped__  # bypass the middleware envelope

#: 270 / 16000, what the image reports from the model's pinned preprocessor_config.
FRAME = 0.016875


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    instance_id: str = "n-diarize"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _job(**overrides: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "task": "segmentation",
        "audioDurationSec": 30.0,
        "frameDurationSec": FRAME,
        "numFrames": 6,
        # silence, speech, overlap, speech, silence
        "speakerCountRuns": [[0, 1], [1, 1], [2, 2], [1, 1], [0, 1]],
    }
    result.update(overrides.pop("result", {}))
    job = {"status": "succeeded", "result": result}
    job.update(overrides)
    return job


def _ctx(job: dict[str, Any] | None = None, **config: Any) -> FakeCtx:
    ctx = FakeCtx(config=config)
    ctx.models.get_job.return_value = job if job is not None else _job()
    return ctx


def _data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"job_handle": {"job_id": "job-1", "metadata": {}}}
    data.update(overrides)
    return data


class TestResolveJobId:
    def test_it_reads_the_wait_nodes_nested_handle(self) -> None:
        assert resolve_job_id({"job_handle": {"job_id": "j1"}}) == "j1"

    def test_it_accepts_camel_case(self) -> None:
        assert resolve_job_id({"job_handle": {"jobId": "j1"}}) == "j1"

    def test_it_accepts_a_flat_handle(self) -> None:
        """What the submit node emits, for a pipeline wired without the wait step."""
        assert resolve_job_id({"job_id": "j1"}) == "j1"

    def test_no_job_is_none_not_an_exception(self) -> None:
        """A skipped upstream is a normal outcome; the handler decides what to do."""
        assert resolve_job_id({}) is None
        assert resolve_job_id({"job_handle": {}}) is None


class TestWhatItRefuses:
    def test_no_upstream_job(self) -> None:
        with pytest.raises(NodeContractError, match="no upstream segmentation job"):
            _run(_ctx(), NodeInput(data={}))

    def test_a_failed_job_is_not_read_as_empty_regions(self) -> None:
        """Empty regions would read downstream as 'this asset contains no speech', which
        is indistinguishable from a silent asset."""
        ctx = _ctx({"status": "failed", "error": "model timed out"})
        with pytest.raises(NodeContractError, match="'failed', not 'succeeded'"):
            _run(ctx, NodeInput(data=_data()))

    def test_a_missing_runs_list_is_refused(self) -> None:
        ctx = _ctx(_job(result={"speakerCountRuns": None}))
        with pytest.raises(NodeContractError, match="without speakerCountRuns"):
            _run(ctx, NodeInput(data=_data()))

    @pytest.mark.parametrize("bad", [None, 0, -1, "0.016875"])
    def test_a_missing_frame_duration_is_refused_not_defaulted(self, bad: Any) -> None:
        """Defaulting it locally would place every region at the wrong time silently."""
        ctx = _ctx(_job(result={"frameDurationSec": bad}))
        with pytest.raises(NodeContractError, match="frameDurationSec"):
            _run(ctx, NodeInput(data=_data()))

    def test_runs_disagreeing_with_the_frame_count_are_refused(self) -> None:
        ctx = _ctx(_job(result={"numFrames": 99}))
        with pytest.raises(NodeContractError, match="declared 99 frames"):
            _run(ctx, NodeInput(data=_data()))

    def test_a_malformed_run_is_refused(self) -> None:
        ctx = _ctx(_job(result={"speakerCountRuns": [[0, 1], [1]], "numFrames": 2}))
        with pytest.raises(ValueError, match=r"runs\[1\]"):
            _run(ctx, NodeInput(data=_data()))


class TestTheRegionsItEmits:
    def test_speech_and_overlap_are_both_returned(self) -> None:
        """Not their difference: the embedding step takes a sentence's speech and removes
        the overlapped parts, so it needs both."""
        out = _run(
            _ctx(min_speech_duration_sec=0.0, min_silence_duration_sec=0.0),
            NodeInput(data=_data()),
        )
        assert out.data["num_speech_regions"] == 1
        assert out.data["num_overlap_regions"] == 1
        assert out.data["speech_regions"][0]["start"] == pytest.approx(FRAME)
        assert out.data["overlap_regions"][0]["start"] == pytest.approx(2 * FRAME)

    def test_it_uses_the_models_reported_frame_duration(self) -> None:
        """Not the node's own default — a re-pin that changes the convolution stride must
        not leave the node placing regions at the wrong time."""
        ctx = _ctx(_job(result={"frameDurationSec": 1.0}), min_speech_duration_sec=0.0)
        out = _run(ctx, NodeInput(data=_data()))
        assert out.data["frame_duration_sec"] == 1.0
        assert out.data["speech_regions"][0]["start"] == 1.0

    def test_it_reports_the_frame_count_and_durations(self) -> None:
        out = _run(_ctx(min_speech_duration_sec=0.0), NodeInput(data=_data()))
        assert out.data["num_frames"] == 6
        assert out.data["audio_duration_sec"] == 30.0
        assert out.data["speech_seconds"] > 0

    def test_the_single_job_path_reports_zero_chunks_not_a_missing_field(self) -> None:
        """Both paths return the same shape, so the fold counters are present here too.
        `chunks_folded == 0` is what identifies the single-job path: the fold raises outright
        when every chunk fails, so a chunked run never returns zero folded."""
        out = _run(_ctx(min_speech_duration_sec=0.0), NodeInput(data=_data()))
        assert out.data["chunks_folded"] == 0
        assert out.data["chunks_failed"] == 0

    def test_it_carries_the_audio_uri_through_for_the_embedding_step(self) -> None:
        out = _run(
            _ctx(min_speech_duration_sec=0.0),
            NodeInput(data=_data(audio_uri="s3://b/a.wav")),
        )
        assert out.data["audio_uri"] == "s3://b/a.wav"

    def test_it_falls_back_to_the_handles_metadata_for_the_uri(self) -> None:
        data = {"job_handle": {"job_id": "j1", "metadata": {"audio_uri": "s3://b/m.wav"}}}
        out = _run(_ctx(min_speech_duration_sec=0.0), NodeInput(data=data))
        assert out.data["audio_uri"] == "s3://b/m.wav"

    def test_all_silence_yields_no_regions_without_failing(self) -> None:
        """A genuinely silent chunk is a real case, not an error."""
        ctx = _ctx(_job(result={"speakerCountRuns": [[0, 6]], "numFrames": 6}))
        out = _run(ctx, NodeInput(data=_data()))
        assert out.data["speech_regions"] == []
        assert out.data["speech_seconds"] == 0


class TestConfigCoercion:
    def test_the_frame_duration_always_comes_from_the_model(self) -> None:
        assert segment_config_from({}, 0.02).frame_duration == 0.02

    def test_absent_durations_fall_back_to_m2cv6s_defaults(self) -> None:
        cfg = segment_config_from({}, FRAME)
        assert cfg.min_speech_duration_sec == 0.5
        assert cfg.min_silence_duration_sec == 0.3
        assert cfg.speech_group_max_gap_sec == 1.0

    def test_strings_are_coerced(self) -> None:
        """Step Functions substitutions produce strings; a silently ignored override is
        worse than a rejected one."""
        assert (
            segment_config_from({"min_speech_duration_sec": "0.9"}, FRAME).min_speech_duration_sec
            == 0.9
        )

    def test_nulls_mean_default_not_zero(self) -> None:
        assert (
            segment_config_from({"min_speech_duration_sec": None}, FRAME).min_speech_duration_sec
            == 0.5
        )

    def test_a_non_numeric_override_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="must be a number"):
            segment_config_from({"min_silence_duration_sec": "soon"}, FRAME)

    def test_a_negative_duration_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="must be >= 0"):
            segment_config_from({"min_speech_duration_sec": -1.0}, FRAME)


class _FoldS3:
    """Serves the manifest and each chunk output from a dict of URI -> document."""

    def __init__(self, documents: dict[str, Any]) -> None:
        self.documents = documents

    def get_json(self, uri: str) -> Any:
        return self.documents[uri]


def _chunk_output(offset: float, speech: list[tuple[float, float]]) -> dict[str, Any]:
    return {
        "data": {
            "chunk_start_sec": offset,
            "audio_duration_sec": 1500.0,
            # `segment-window` emits this from the MODEL's own report, and the fold now
            # publishes it rather than defaulting locally — the single-job path already
            # refused to default, on the grounds that a wrong frame duration places every
            # region at the wrong time without raising.
            "frame_duration_sec": FRAME,
            "speech_regions": [{"start": a, "end": b} for a, b in speech],
            "overlap_regions": [],
        }
    }


def _fold_ctx(chunks: list[dict[str, Any]], **config: Any) -> tuple[FakeCtx, dict[str, Any]]:
    documents: dict[str, Any] = {
        "s3://b/manifest.json": {
            "chunks": [
                {"index": i, "output_uri": f"s3://b/chunk-{i}.json"} for i in range(len(chunks))
            ]
        }
    }
    for i, chunk in enumerate(chunks):
        documents[f"s3://b/chunk-{i}.json"] = chunk
    ctx = FakeCtx(config={"manifestUri": "s3://b/manifest.json", **config})
    ctx.s3 = _FoldS3(documents)  # type: ignore[attr-defined]
    ctx.data_bucket = "b"  # type: ignore[attr-defined]
    return ctx, {}


class TestTheChunkedVADFanOut:
    """m2cv6's `Map VAD processing`: one 720 s chunk per invocation, folded here.

    The collector has to place each chunk's regions on the asset's timeline and then group
    ACROSS the boundaries — the two things a per-chunk pass cannot do for itself.
    """

    def test_each_chunks_regions_are_rebased_by_its_own_start(self) -> None:
        ctx, data = _fold_ctx(
            [
                _chunk_output(0.0, [(1.0, 5.0)]),
                _chunk_output(720.0, [(2.0, 6.0)]),
            ]
        )
        out = _run(ctx, NodeInput(data=data))

        assert [(r["start"], r["end"]) for r in out.data["speech_regions"]] == [
            (1.0, 5.0),
            (722.0, 726.0),
        ]

    def test_a_gap_straddling_a_chunk_boundary_is_still_one_group(self) -> None:
        """The whole reason the grouping cannot be left per chunk.

        Chunk 0 ends with speech to 720.0 and chunk 1 opens with speech 0.4 s later. Inside
        their own chunks each is a separate region and neither can see the other; a consumer
        reading two regions there sees a speaker turn the audio does not contain.
        """
        ctx, data = _fold_ctx(
            [
                _chunk_output(0.0, [(700.0, 720.0)]),
                _chunk_output(720.0, [(0.4, 30.0)]),
            ]
        )
        out = _run(ctx, NodeInput(data=data))

        assert [(r["start"], r["end"]) for r in out.data["speech_regions"]] == [(700.0, 750.0)]

    def test_chunks_are_ordered_by_start_not_by_arrival(self) -> None:
        """Under a Map the iterations finish in whatever order they finish."""
        ctx, data = _fold_ctx(
            [
                _chunk_output(720.0, [(2.0, 6.0)]),
                _chunk_output(0.0, [(1.0, 5.0)]),
            ]
        )
        out = _run(ctx, NodeInput(data=data))

        starts = [r["start"] for r in out.data["speech_regions"]]
        assert starts == sorted(starts)
        assert starts == [1.0, 722.0]

    def test_a_chunk_with_no_chunk_start_sec_is_refused(self) -> None:
        """Assuming zero would stack every chunk at the top of the asset."""
        broken = _chunk_output(0.0, [(1.0, 5.0)])
        del broken["data"]["chunk_start_sec"]
        ctx, data = _fold_ctx([broken])

        with pytest.raises(NodeContractError, match="chunk_start_sec"):
            _run(ctx, NodeInput(data=data))

    def test_a_failed_chunk_is_counted_and_the_rest_still_fold(self) -> None:
        """This test asserted only the surviving regions, which is how the defect survived: the
        name claimed the failure was "counted" and nothing checked that the count was readable
        anywhere. The count went to `log.info` and no field of the output carried it, so a fold
        of 1 of 2 chunks was indistinguishable downstream from an asset that is quiet for 720 s.
        """
        ctx, data = _fold_ctx(
            [
                _chunk_output(0.0, [(1.0, 5.0)]),
                {"data": {"failed": True}},
            ]
        )
        out = _run(ctx, NodeInput(data=data))

        assert [(r["start"], r["end"]) for r in out.data["speech_regions"]] == [(1.0, 5.0)]
        assert out.data["chunks_folded"] == 1
        assert out.data["chunks_failed"] == 1

    def test_a_chunk_with_no_data_block_counts_as_failed(self) -> None:
        """`fold_chunk_manifest` treats a malformed envelope the same as an explicit failure —
        reachable under `fail_fast`, where map-items considers the chunk successful."""
        ctx, data = _fold_ctx([_chunk_output(0.0, [(1.0, 5.0)]), {"not_data": {}}])
        out = _run(ctx, NodeInput(data=data))

        assert out.data["chunks_failed"] == 1
        assert out.data["chunks_folded"] == 1

    def test_a_clean_fold_reports_zero_failures_rather_than_omitting_the_field(self) -> None:
        """A consumer should not have to probe for the key to learn that nothing failed."""
        ctx, data = _fold_ctx(
            [_chunk_output(0.0, [(1.0, 5.0)]), _chunk_output(720.0, [(2.0, 6.0)])]
        )
        out = _run(ctx, NodeInput(data=data))

        assert out.data["chunks_folded"] == 2
        assert out.data["chunks_failed"] == 0

    def test_the_published_frame_duration_is_the_models_not_a_local_default(self) -> None:
        """The single-job path refuses to derive this locally because "deriving it here would
        place every region at the wrong time without raising". The fold used to take
        `config.frameDurationSec or 0.016875` and ignore the value every chunk carries — the
        same defaulting, on the path that has MORE information available, not less."""
        ctx, data = _fold_ctx([_chunk_output(0.0, [(1.0, 5.0)])])
        out = _run(ctx, NodeInput(data=data))

        assert out.data["frame_duration_sec"] == FRAME

    def test_a_fold_where_no_chunk_reported_one_is_refused(self) -> None:
        bare = _chunk_output(0.0, [(1.0, 5.0)])
        del bare["data"]["frame_duration_sec"]
        ctx, data = _fold_ctx([bare])

        with pytest.raises(NodeContractError, match="frame_duration_sec"):
            _run(ctx, NodeInput(data=data))

    def test_every_chunk_failing_is_refused_rather_than_reported_as_silence(self) -> None:
        ctx, data = _fold_ctx([{"data": {"failed": True}}, {"data": {"failed": True}}])

        with pytest.raises(NodeContractError, match="every one of the"):
            _run(ctx, NodeInput(data=data))

    def test_an_empty_manifest_is_refused(self) -> None:
        ctx = FakeCtx(config={"manifestUri": "s3://b/manifest.json"})
        ctx.s3 = _FoldS3({"s3://b/manifest.json": {"chunks": []}})  # type: ignore[attr-defined]

        with pytest.raises(NodeContractError, match="lists no chunks"):
            _run(ctx, NodeInput(data={}))

    def test_a_chunk_naming_no_output_is_refused(self) -> None:
        ctx = FakeCtx(config={"manifestUri": "s3://b/manifest.json"})
        ctx.s3 = _FoldS3(  # type: ignore[attr-defined]
            {"s3://b/manifest.json": {"chunks": [{"index": 0}]}}
        )

        with pytest.raises(NodeContractError, match="names no output document"):
            _run(ctx, NodeInput(data={}))

    def test_the_chunked_path_is_taken_before_the_job_id_is_looked_for(self) -> None:
        """A chunked run has no job of its own; falling through would call it a broken wire."""
        ctx, data = _fold_ctx([_chunk_output(0.0, [(1.0, 5.0)])])
        out = _run(ctx, NodeInput(data=data))

        assert out.data["num_speech_regions"] == 1
        ctx.models.get_job.assert_not_called()

    def test_the_single_job_path_reports_a_zero_chunk_start(self) -> None:
        """So a consumer reading `chunk_start_sec` gets the same field on both paths."""
        out = _run(_ctx(), NodeInput(data=_data()))
        assert out.data["chunk_start_sec"] == 0.0
