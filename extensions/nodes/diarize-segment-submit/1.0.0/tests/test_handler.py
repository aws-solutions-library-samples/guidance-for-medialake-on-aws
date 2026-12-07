"""Submitting a segmentation job.

Two things here have bitten this codebase before and are asserted directly:

* **The output shape.** `wait-for-async-job` reads ``event_source`` and ``job_id`` FLAT
  at the top of ``data``. The middleware hands the upstream's whole ``data`` dict to the
  wait handler and does not project a sub-object, so nesting them under ``job_handle``
  makes the wait node read nulls and fail while this node's output still looks correct
  in isolation. That was a real bug in `separate-stems-submit`.
* **Absent optional knobs are omitted, not sent as null.** A null would override the
  serving image's m2cv6 defaults — a 10-second window and a 1-second step — with
  nothing, and the window length bounds how many concurrent speakers one forward pass
  can express.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import (
    MODELS_EVENT_SOURCE,
    SEGMENT_MODE,
    handler,
    resolve_audio_uri,
    resolve_chunk,
)
from node_middleware import NodeContractError, NodeInput

_run = handler.__wrapped__  # bypass the middleware envelope


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    node_id: str = "diarize-segment-submit"
    instance_id: str = "n-submit"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    models: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _ctx(**config: Any) -> FakeCtx:
    ctx = FakeCtx(config=config)
    ctx.models.invoke.return_value = {"jobId": "job-1", "status": "queued"}
    return ctx


_DATA = {"audio": {"s3_uri": "s3://bucket/asr.wav"}}


class TestResolvingTheAudio:
    def test_it_reads_the_configured_path(self) -> None:
        assert resolve_audio_uri({}, _DATA) == "s3://bucket/asr.wav"

    def test_an_explicit_uri_wins(self) -> None:
        assert resolve_audio_uri({"audioUri": "s3://b/x.wav"}, _DATA) == "s3://b/x.wav"

    def test_a_custom_path_is_honoured(self) -> None:
        data = {"chunk": {"uri": "s3://b/c.wav"}}
        assert resolve_audio_uri({"audioPath": "chunk.uri"}, data) == "s3://b/c.wav"

    def test_a_non_s3_value_is_refused_naming_the_producer(self) -> None:
        """The serving image refuses a wrong sample rate rather than resampling, so
        failing here just fails earlier — where the message can name the node that
        should have produced the input."""
        with pytest.raises(NodeContractError, match="asr_derivative"):
            resolve_audio_uri({}, {"audio": {"s3_uri": "/local/path.wav"}})

    def test_a_missing_path_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="no s3:// audio URI"):
            resolve_audio_uri({}, {})


class TestTheHandleItEmits:
    def test_event_source_and_job_id_are_flat(self) -> None:
        out = _run(_ctx(), NodeInput(data=_DATA))
        assert out.data["event_source"] == MODELS_EVENT_SOURCE == "media-lake.models"
        assert out.data["job_id"] == "job-1"

    def test_they_are_not_nested_under_job_handle(self) -> None:
        """The failure mode this prevents: the wait node reads nulls and fails, while
        this output looks correct in isolation."""
        out = _run(_ctx(), NodeInput(data=_DATA))
        assert "job_handle" not in out.data

    def test_the_metadata_carries_the_audio_uri_for_the_collect_step(self) -> None:
        out = _run(_ctx(), NodeInput(data=_DATA))
        assert out.data["metadata"]["audio_uri"] == "s3://bucket/asr.wav"
        assert out.data["audio_uri"] == "s3://bucket/asr.wav"

    def test_a_response_without_a_job_id_is_refused(self) -> None:
        ctx = _ctx()
        ctx.models.invoke.return_value = {"status": "queued"}
        with pytest.raises(NodeContractError, match="Nothing can wait on it"):
            _run(ctx, NodeInput(data=_DATA))


class TestTheRequestItSends:
    def test_it_submits_async_in_the_segmentation_mode(self) -> None:
        ctx = _ctx()
        _run(ctx, NodeInput(data=_DATA))
        _, kwargs = ctx.models.invoke.call_args
        assert kwargs["mode"] == SEGMENT_MODE == "audio-segment"
        assert kwargs["async_"] is True

    def test_it_references_the_model_by_provider_pair(self) -> None:
        """A direct provider reference, not an alias id: the transport's ARN map is keyed
        on the provider pair, and an alias id is not a key in it."""
        ctx = _ctx()
        _run(ctx, NodeInput(data=_DATA))
        model, _model_input = ctx.models.invoke.call_args[0]
        assert model == {
            "providerId": "internal",
            "providerModelId": "pyannote-segmentation-3-0-onnx",
        }

    def test_absent_knobs_are_omitted_not_nulled(self) -> None:
        ctx = _ctx()
        _run(ctx, NodeInput(data=_DATA))
        _model, model_input = ctx.models.invoke.call_args[0]
        assert model_input == {"audioUri": "s3://bucket/asr.wav"}
        for key in ("windowSeconds", "stepSeconds", "batchSize", "outputUri"):
            assert key not in model_input

    def test_configured_knobs_are_forwarded(self) -> None:
        ctx = _ctx(windowSeconds=10, stepSeconds=1, batchSize=32)
        _run(ctx, NodeInput(data=_DATA))
        _model, model_input = ctx.models.invoke.call_args[0]
        assert model_input["windowSeconds"] == 10
        assert model_input["stepSeconds"] == 1
        assert model_input["batchSize"] == 32

    def test_the_logits_destination_is_opt_in(self) -> None:
        """The pipeline reads the run-length-encoded counts; raw logits exist only to
        diff a native run against an m2cv6 one."""
        ctx = _ctx(logitsUri="")
        _run(ctx, NodeInput(data=_DATA))
        assert "outputUri" not in ctx.models.invoke.call_args[0][1]

        ctx = _ctx(logitsUri="s3://b/logits.npy")
        _run(ctx, NodeInput(data=_DATA))
        assert ctx.models.invoke.call_args[0][1]["outputUri"] == "s3://b/logits.npy"

    def test_it_carries_correlation_metadata(self) -> None:
        ctx = _ctx()
        _run(ctx, NodeInput(data=_DATA))
        metadata = ctx.models.invoke.call_args[1]["metadata"]
        assert metadata["pipelineId"] == "p-1"
        assert metadata["executionId"] == "e-1"
        assert metadata["instanceId"] == "n-submit"


class TestTheChunkCrop:
    """m2cv6's `Map VAD processing`: one `fixed_chunk_size_secs` chunk per invocation."""

    def test_no_chunk_sends_no_bounds_at_all(self) -> None:
        """The unchunked path must stay byte-identical, so it sends neither bound."""
        assert resolve_chunk({}, {}) is None

    def test_a_window_in_the_payload_is_used(self) -> None:
        assert resolve_chunk({}, {"window": {"index": 1, "start": 720.0, "end": 1440.0}}) == (
            720.0,
            1440.0,
        )

    def test_an_explicit_chunk_in_config_is_used(self) -> None:
        assert resolve_chunk({"chunk": {"start": 0.0, "end": 720.0}}, {}) == (0.0, 720.0)

    def test_a_path_resolves_through_the_payload(self) -> None:
        data = {"map": {"item": {"start": 10.0, "end": 20.0}}}
        assert resolve_chunk({"chunkPath": "map.item"}, data) == (10.0, 20.0)

    def test_a_missing_path_falls_back_to_the_whole_asset(self) -> None:
        assert resolve_chunk({"chunkPath": "nope.here"}, {"window": {"start": 1, "end": 2}}) is None

    def test_one_bound_alone_is_refused(self) -> None:
        """Segmenting from a start to the end of the asset would overlap every later chunk,
        and the merge cannot tell that from real speech."""
        with pytest.raises(NodeContractError, match="only one bound"):
            resolve_chunk({}, {"window": {"start": 720.0}})
        with pytest.raises(NodeContractError, match="only one bound"):
            resolve_chunk({}, {"window": {"end": 1440.0}})

    def test_an_empty_or_inverted_chunk_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="empty or inverted"):
            resolve_chunk({}, {"window": {"start": 720.0, "end": 720.0}})
        with pytest.raises(NodeContractError, match="empty or inverted"):
            resolve_chunk({}, {"window": {"start": 900.0, "end": 720.0}})

    def test_non_numeric_bounds_are_refused(self) -> None:
        with pytest.raises(NodeContractError, match="non-numeric"):
            resolve_chunk({}, {"window": {"start": "soon", "end": 720.0}})

    def test_a_window_with_neither_bound_is_the_whole_asset(self) -> None:
        assert resolve_chunk({}, {"window": {"index": 0}}) is None
