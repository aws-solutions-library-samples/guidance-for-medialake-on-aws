"""The VAD chunk worker: what it submits, what it emits, and what it refuses.

The shaping arithmetic is `diarize-segment`'s and is pinned in that node's
``test_segmentation.py`` — ``segmentation.py`` is a byte-identical copy, gated by
``extensions/nodes/tests/test_chunk_shaping_agrees.py``. What matters here is the wiring that
only exists inside a Map: the audio comes from CONFIG because a chunk carries none, the chunk
comes from ``items``, and the offset published is the one the IMAGE cropped at rather than the
one the plan asked for.

The output shape is load-bearing in a way no assertion inside this node can show, so
``extensions/nodes/tests/test_chunked_vad_composes_with_collect.py`` checks it against the
keys `diarize-segment.fold_chunk_manifest` actually reads.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__

AUDIO = "s3://bucket/derived/asset/asr.wav"
FRAME = 0.016875


class FakeModels:
    """A Models Service that answers immediately, recording what it was asked."""

    def __init__(self, *, result: dict[str, Any] | None = None, statuses: list[str] | None = None):
        self.calls: list[dict[str, Any]] = []
        self.job_reads = 0
        self._result = result if result is not None else self._default_result()
        self._statuses = statuses or ["succeeded"]

    @staticmethod
    def _default_result() -> dict[str, Any]:
        return {
            "task": "segmentation",
            "audioDurationSec": 1500.0,
            "chunkStartSec": 720.0,
            "chunkDurationSec": 720.0,
            "frameDurationSec": FRAME,
            "numFrames": 400,
            # ~1.7 s silence, ~5 s speech, ~1.7 s silence: comfortably past the 0.5 s floor.
            "speakerCountRuns": [[0, 100], [1, 300]],
        }

    def invoke(self, model_ref: dict[str, Any], model_input: dict[str, Any], **kwargs: Any):
        self.calls.append({"model_ref": model_ref, "input": model_input, **kwargs})
        return {"jobId": f"job-{len(self.calls)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        status = self._statuses[min(self.job_reads, len(self._statuses) - 1)]
        self.job_reads += 1
        if status == "failed":
            return {
                "status": "failed",
                "result": {"error": {"message": "Signature not yet current: clock skew"}},
            }
        return {"status": status, "result": self._result}


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    models: Any = None
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "segment-window"
    instance_id: str = "n_vad_chunk"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _chunk(*windows: dict[str, Any]) -> dict[str, Any]:
    """A map-items chunk document as the middleware hands it over."""
    return {
        "items": list(windows),
        "chunk_index": 1,
        "chunk_id": "c-1",
        "chunk_key": "chunks/1/input.json",
        "item_range": [1, 1 + len(windows)],
        "map_run_id": "mr-1",
    }


def _window(index: int = 1, start: float = 720.0, end: float = 1440.0) -> dict[str, Any]:
    return {"index": index, "start": start, "end": end, "extent_sec": end - start}


def _run_with(config: dict[str, Any], data: dict[str, Any], models: Any = None):
    return _run(FakeCtx(config={"audioUri": AUDIO, **config}, models=models), NodeInput(data=data))


class TestWhatItSubmits:
    def test_it_sends_both_crop_bounds_for_its_own_chunk(self):
        models = FakeModels()
        _run_with({}, _chunk(_window(1, 720.0, 1440.0)), models)

        sent = models.calls[0]["input"]
        assert sent["audioUri"] == AUDIO
        assert sent["startSec"] == 720.0
        assert sent["endSec"] == 1440.0

    def test_it_submits_asynchronously_in_the_segmentation_mode(self):
        models = FakeModels()
        _run_with({}, _chunk(_window()), models)

        call = models.calls[0]
        assert call["mode"] == h.SEGMENT_MODE == "audio-segment"
        assert call["async_"] is True
        assert call["model_ref"]["providerModelId"] == h.SEGMENT_MODEL_ID

    def test_the_chunk_index_travels_in_the_metadata(self):
        """So a failed iteration is identifiable from the job record alone."""
        models = FakeModels()
        _run_with({}, _chunk(_window(index=3)), models)

        assert models.calls[0]["metadata"]["chunkIndex"] == 3

    def test_one_job_per_invocation_and_no_more(self):
        models = FakeModels()
        _run_with({}, _chunk(_window()), models)

        assert len(models.calls) == 1


class TestWhatItEmits:
    def test_regions_stay_chunk_local_and_the_offset_is_published(self):
        """Rebasing here would drift: the image crops to a sample boundary, the plan does not."""
        out = _run_with({}, _chunk(_window(1, 720.0, 1440.0)), FakeModels())

        assert out.data["chunk_start_sec"] == 720.0
        # 100 frames of silence then 300 of speech, chunk-local: ~1.6875 s to ~6.75 s.
        assert out.data["speech_regions"] == [
            {
                "start": pytest.approx(1.6875),
                "end": pytest.approx(6.75),
                "duration": pytest.approx(5.0625),
            }
        ]

    def test_the_offset_is_the_images_not_the_plans(self):
        """The plan asked for 720.0; the image cropped at 719.999938. The image wins."""
        models = FakeModels(result={**FakeModels._default_result(), "chunkStartSec": 719.999938})
        out = _run_with({}, _chunk(_window(1, 720.0, 1440.0)), models)

        assert out.data["chunk_start_sec"] == pytest.approx(719.999938)

    def test_it_reports_the_whole_assets_duration_not_the_chunks(self):
        out = _run_with({}, _chunk(_window()), FakeModels())

        assert out.data["audio_duration_sec"] == 1500.0
        assert out.data["chunk_duration_sec"] == 720.0

    def test_the_vad_floors_are_configurable_and_default_to_m2cv6s(self):
        from segmentation import SegmentConfig

        cfg = h.segment_config_from({}, FRAME)
        assert cfg.min_speech_duration_sec == SegmentConfig.min_speech_duration_sec == 0.5
        assert cfg.min_silence_duration_sec == SegmentConfig.min_silence_duration_sec == 0.3
        assert cfg.speech_group_max_gap_sec == SegmentConfig.speech_group_max_gap_sec == 1.0

        tuned = h.segment_config_from({"min_speech_duration_sec": 2.0}, FRAME)
        assert tuned.min_speech_duration_sec == 2.0

    def test_a_flicker_shorter_than_the_floor_is_not_speech(self):
        """The floor is applied PER CHUNK, which is where m2cv6 applies it."""
        models = FakeModels(
            result={
                **FakeModels._default_result(),
                "numFrames": 110,
                # 10 frames = 0.169 s of apparent speech, under the 0.5 s floor.
                "speakerCountRuns": [[0, 100], [1, 10]],
            }
        )
        out = _run_with({}, _chunk(_window()), models)

        assert out.data["speech_regions"] == []
        assert out.data["num_speech_regions"] == 0


class TestWhatItRefuses:
    def test_audio_from_config_only(self):
        """A chunk carries a timeline, not a file; a stale fallback would segment the wrong asset."""
        with pytest.raises(NodeContractError, match="audioUri is required"):
            _run(FakeCtx(config={}, models=FakeModels()), NodeInput(data=_chunk(_window())))

    def test_an_unresolved_template_in_the_audio_uri(self):
        with pytest.raises(NodeContractError, match="unresolved variable"):
            _run_with(
                {"audioUri": "{{nodes.audio_normalize.output.asr_derivative.uri}}"},
                _chunk(_window()),
                FakeModels(),
            )

    def test_a_non_s3_audio_uri(self):
        with pytest.raises(NodeContractError, match="must be an s3:// URI"):
            _run_with({"audioUri": "/tmp/local.wav"}, _chunk(_window()), FakeModels())

    def test_missing_items(self):
        with pytest.raises(NodeContractError, match="no 'items' to segment"):
            _run_with({}, {"chunk_index": 0}, FakeModels())

    def test_an_empty_items_list(self):
        """Segmenting nothing and reporting success is indistinguishable from a silent asset."""
        with pytest.raises(NodeContractError, match="expected a one-element list"):
            _run_with({}, _chunk(), FakeModels())

    def test_more_than_one_chunk_per_invocation(self):
        """It publishes ONE offset, so a fold would stack the rest on the first one."""
        with pytest.raises(NodeContractError, match="segments exactly one per"):
            _run_with({}, _chunk(_window(0, 0.0, 720.0), _window(1, 720.0, 1440.0)), FakeModels())

    def test_a_chunk_missing_a_bound(self):
        with pytest.raises(NodeContractError, match="no usable start/end"):
            _run_with({}, _chunk({"index": 1, "start": 720.0}), FakeModels())

    def test_an_inverted_chunk(self):
        with pytest.raises(NodeContractError, match="empty or inverted"):
            _run_with({}, _chunk(_window(1, 900.0, 720.0)), FakeModels())

    def test_a_job_that_succeeds_without_runs(self):
        models = FakeModels(result={"frameDurationSec": FRAME, "chunkStartSec": 0.0})
        with pytest.raises(NodeContractError, match="without speakerCountRuns"):
            _run_with({}, _chunk(_window()), models)

    def test_a_job_that_reports_no_frame_duration(self):
        """Deriving it would place every region at the wrong time without raising."""
        result = {**FakeModels._default_result()}
        del result["frameDurationSec"]
        with pytest.raises(NodeContractError, match="no usable frameDurationSec"):
            _run_with({}, _chunk(_window()), FakeModels(result=result))

    def test_a_job_that_reports_no_chunk_offset(self):
        """The whole point of the node is placing its chunk; guessing zero stacks them."""
        result = {**FakeModels._default_result()}
        del result["chunkStartSec"]
        with pytest.raises(NodeContractError, match="no chunkStartSec"):
            _run_with({}, _chunk(_window()), FakeModels(result=result))

    def test_runs_that_disagree_with_the_declared_frame_count(self):
        models = FakeModels(result={**FakeModels._default_result(), "numFrames": 999})
        with pytest.raises(NodeContractError, match="declared 999 frames"):
            _run_with({}, _chunk(_window()), models)

    def test_a_submission_that_returns_no_job_id(self):
        class NoJobId(FakeModels):
            def invoke(self, model_ref, model_input, **kwargs):
                return {"status": "queued"}

        with pytest.raises(NodeContractError, match="without returning a jobId"):
            _run_with({}, _chunk(_window()), NoJobId())


class TestTransientFailures:
    def test_an_infrastructure_failure_is_resubmitted_in_this_invocation(self):
        """A Step Functions retry would present the same idempotency key and get the same job."""
        models = FakeModels(statuses=["failed", "succeeded"])
        out = _run_with({}, _chunk(_window()), models)

        assert len(models.calls) == 2, "the chunk was resubmitted, not failed"
        assert out.data["num_speech_regions"] == 1

    def test_it_gives_up_after_the_configured_attempts(self):
        models = FakeModels(statuses=["failed", "failed", "failed"])
        with pytest.raises(NodeContractError, match="Signature not yet current"):
            _run_with({}, _chunk(_window()), models)

    def test_a_failure_about_the_audio_is_not_retried(self):
        class BadAudio(FakeModels):
            def get_job(self, job_id):
                self.job_reads += 1
                return {
                    "status": "failed",
                    "result": {"error": {"message": "audioUri must be a 16 kHz mono WAV"}},
                }

        models = BadAudio()
        with pytest.raises(NodeContractError, match="16 kHz mono WAV"):
            _run_with({}, _chunk(_window()), models)
        assert len(models.calls) == 1, "a bad request must not be resubmitted"
