"""The submit node's contract as a task-token Map processor.

What matters here is the shape that only exists under a Map with one token per iteration:
exactly ONE window per chunk, the job queued but never polled, the wait registered against
the job id, and a resubmit when Step Functions' retry is deduplicated onto a job that already
failed for an infrastructure reason.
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


class FakeModels:
    """A Models Service that queues immediately, recording what it was asked."""

    def __init__(self, responses: list[dict[str, Any]] | None = None):
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses or [])

    def transcribe(self, model: str, audio_input: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"model": model, "audio_input": audio_input, **kwargs})
        if self._responses:
            return self._responses.pop(0)
        return {"jobId": f"job-{len(self.calls)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:  # pragma: no cover - never polled
        raise AssertionError("the submit node must not poll")


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    models: Any = None
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "transcribe-window-submit"
    instance_id: str = "n_window_submit"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    task_token: str = "tok-1"
    chunk_index: int | None = 3
    data_bucket: str = "data-bucket"
    execution_prefix: str = "executions/default/p-1/e-1/"


def _window(index: int, start: float, end: float) -> dict[str, Any]:
    return {
        "index": index,
        "start": start,
        "end": end,
        "extent_sec": end - start,
        "content_sec": end - start,
        "regions": [{"start": start, "end": end}],
    }


def _chunk(*windows: dict[str, Any]) -> dict[str, Any]:
    return {
        "items": list(windows),
        "chunk_index": 3,
        "chunk_id": "c-3",
        "chunk_key": "chunks/3/input.json",
        "item_range": [3, 3 + len(windows)],
        "map_run_id": "mr-1",
    }


@pytest.fixture
def registered(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Capture ``register_job_wait`` calls instead of touching DynamoDB/S3."""
    calls: list[dict[str, Any]] = []

    def fake_register(ctx: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append({"ctx": ctx, **kwargs})
        return {"status": "waiting", **kwargs}

    monkeypatch.setattr(h, "register_job_wait", fake_register)
    return calls


def _run_with(config: dict[str, Any], data: dict[str, Any], models: Any = None):
    return _run(
        FakeCtx(config={"audioS3Uri": AUDIO, **config}, models=models), NodeInput(data=data)
    )


class TestResolveAudio:
    def test_config_is_required_because_a_chunk_carries_no_audio(self) -> None:
        with pytest.raises(NodeContractError, match="audioS3Uri is required"):
            h.resolve_audio({})

    def test_an_unresolved_template_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="unresolved variable"):
            h.resolve_audio({"audioS3Uri": "{{nodes.audio_normalize.output.missing}}"})

    def test_a_non_s3_uri_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="must be an s3:// URI"):
            h.resolve_audio({"audioS3Uri": "https://example.invalid/a.wav"})


class TestResolveWindow:
    def test_reads_the_one_window_off_the_chunk(self) -> None:
        assert h.resolve_window(_chunk(_window(4, 0.0, 60.0)))["index"] == 4

    def test_a_missing_items_key_names_the_wiring(self) -> None:
        with pytest.raises(NodeContractError, match="map-items processor"):
            h.resolve_window({"speech_regions": []})

    def test_an_empty_chunk_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="refused"):
            h.resolve_window({"items": []})

    def test_more_than_one_window_names_chunk_size_1(self) -> None:
        """One token per iteration means one job per iteration."""
        with pytest.raises(NodeContractError, match="chunk_size 1"):
            h.resolve_window(_chunk(_window(0, 0.0, 60.0), _window(1, 60.0, 120.0)))


class TestSubmitAndPark:
    def test_queues_the_job_registers_the_wait_and_never_polls(self, registered) -> None:
        models = FakeModels()
        out = _run_with({"language": "en", "beamSize": 2}, _chunk(_window(7, 10.0, 70.0)), models)

        assert len(models.calls) == 1
        call = models.calls[0]
        assert call["audio_s3_uri"] == AUDIO
        assert call["async_"] is True
        assert call["language"] == "en"
        assert call["beam_size"] == 2
        assert call["metadata"]["windowIndex"] == 7
        assert call["metadata"]["chunkIndex"] == 3

        assert out.data["job_id"] == "job-1"
        assert out.data["event_source"] == h.MODELS_EVENT_SOURCE
        assert out.data["index"] == 7
        assert out.data["region_count"] == 1
        assert out.data["content_seconds"] == pytest.approx(60.0)

        assert len(registered) == 1
        reg = registered[0]
        assert reg["event_source"] == h.MODELS_EVENT_SOURCE
        assert reg["job_id"] == "job-1"
        assert reg["timeout_seconds"] == h.DEFAULT_TIMEOUT_SECONDS
        assert reg["metadata"]["window_index"] == 7
        assert reg["metadata"]["chunk_index"] == 3

    def test_timeout_seconds_is_the_wait_budget(self, registered) -> None:
        _run_with({"timeout_seconds": 3600}, _chunk(_window(0, 0.0, 60.0)), FakeModels())
        assert registered[0]["timeout_seconds"] == 3600

    def test_the_regions_are_widened_before_submit(self, registered) -> None:
        models = FakeModels()
        _run_with(
            {"padSeconds": 0.5, "mergeGapSeconds": 2.0, "minWindowSeconds": 5.0},
            _chunk(_window(0, 10.0, 70.0)),
            models,
        )
        regions = models.calls[0]["regions"]
        assert len(regions) == 1
        # 10.0..70.0 widened by the 0.5s pad on each side, in integer milliseconds.
        assert regions[0]["startMs"] == 9500
        assert regions[0]["endMs"] == 70500

    def test_a_window_past_the_content_ceiling_is_refused_before_a_job_is_spent(
        self, registered
    ) -> None:
        models = FakeModels()
        with pytest.raises(NodeContractError, match="refused rather than decoded"):
            _run_with({"beamSize": 2}, _chunk(_window(0, 0.0, 400.0)), models)
        assert models.calls == []
        assert registered == []

    def test_a_response_without_a_job_id_is_an_error(self, registered) -> None:
        models = FakeModels(responses=[{"status": "queued"}])
        with pytest.raises(RuntimeError, match="without returning a jobId"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert registered == []


class TestResubmitOnDeduplicatedFailure:
    """Step Functions' retry presents the same idempotency key and gets the same failed job."""

    def _failed(self, job_id: str, message: str) -> dict[str, Any]:
        return {
            "jobId": job_id,
            "status": "failed",
            "result": {"error": {"code": "ModelError", "message": message}},
        }

    def test_an_infrastructure_failure_is_resubmitted_under_a_fresh_call(self, registered) -> None:
        models = FakeModels(
            responses=[self._failed("job-old", "InvalidSignatureException: signature skew")]
        )
        out = _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert len(models.calls) == 2
        assert out.data["job_id"] == "job-2"
        assert out.data["submissions"] == 2
        assert registered[0]["job_id"] == "job-2"

    def test_a_job_the_models_service_lost_is_resubmitted(self, registered) -> None:
        """JOB_TIMEOUT is the service's own deadline, and its message says to resubmit."""
        models = FakeModels(
            responses=[
                {
                    "jobId": "job-old",
                    "status": "failed",
                    "result": {
                        "error": {
                            "code": "JOB_TIMEOUT",
                            "message": (
                                "The job exceeded its deadline without completing. Its worker "
                                "was lost; resubmit the request."
                            ),
                        }
                    },
                }
            ]
        )
        out = _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert len(models.calls) == 2
        assert out.data["job_id"] == "job-2"
        assert registered[0]["job_id"] == "job-2"

    def test_a_model_timeout_is_not_resubmitted(self, registered) -> None:
        models = FakeModels(
            responses=[
                self._failed("job-old", "The model did not complete within the function timeout")
            ]
        )
        with pytest.raises(NodeContractError, match="not resubmitted"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert len(models.calls) == 1

    def test_a_failure_about_the_work_is_not_resubmitted(self, registered) -> None:
        models = FakeModels(responses=[self._failed("job-old", "CUDA out of memory")])
        with pytest.raises(NodeContractError, match="not resubmitted"):
            _run_with({}, _chunk(_window(0, 0.0, 60.0)), models)
        assert len(models.calls) == 1
        assert registered == []

    def test_resubmits_are_bounded(self, registered) -> None:
        skew = "InvalidSignatureException: signature skew"
        models = FakeModels(responses=[self._failed("job-a", skew), self._failed("job-b", skew)])
        with pytest.raises(NodeContractError, match="giving up"):
            _run_with({"transientRetries": 1}, _chunk(_window(0, 0.0, 60.0)), models)
        assert len(models.calls) == 2
        assert registered == []


class TestOutputContract:
    def test_the_handle_matches_the_declared_output_schema(self, registered) -> None:
        import json
        from pathlib import Path

        from medialake_node_core.output_contract import assert_output_matches_manifest

        manifest = json.loads((Path(__file__).parents[1] / "node-manifest.json").read_text())
        out = _run_with({"language": "en"}, _chunk(_window(0, 0.0, 60.0)), FakeModels())
        assert_output_matches_manifest(out.data, manifest, handle="job_handle")
