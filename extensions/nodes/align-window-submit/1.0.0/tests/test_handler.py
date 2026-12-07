"""The alignment submit node's contract as a task-token Map processor.

Exactly ONE batch per chunk, the job queued but never polled, the wait registered against the
job id, and a resubmit when Step Functions' retry is deduplicated onto a job that already
failed for an infrastructure reason.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

AUDIO = "s3://bucket/derived/asset/asr.wav"


class FakeModels:
    def __init__(self, responses: list[dict[str, Any]] | None = None):
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses or [])

    def invoke(self, model: dict[str, Any], payload: dict[str, Any], **kwargs: Any):
        self.calls.append({"model": model, "payload": payload, **kwargs})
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
    node_id: str = "align-window-submit"
    instance_id: str = "n_align_window_submit"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    task_token: str = "tok-1"
    chunk_index: int | None = 2


def _batch(index: int = 2, spans: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if spans is None:
        spans = [
            {"start": 2400.0, "end": 2458.0, "transcript": "one two"},
            {"start": 2460.0, "end": 2518.0, "transcript": "three four"},
        ]
    return {
        "index": index,
        "start": spans[0]["start"] if spans else 0.0,
        "end": spans[-1]["end"] if spans else 100.0,
        "spans": spans or None,
        "transcript": " ".join(s["transcript"] for s in spans) if spans else "hello",
    }


@pytest.fixture
def registered(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_register(ctx: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status": "waiting", **kwargs}

    monkeypatch.setattr(h, "register_job_wait", fake_register)
    return calls


def _run_with(data: dict[str, Any], models: Any, **config: Any):
    return _run(FakeCtx(config={"audioUri": AUDIO, **config}, models=models), NodeInput(data=data))


class TestResolve:
    def test_audio_is_required(self) -> None:
        with pytest.raises(NodeContractError, match="audioUri is required"):
            h.resolve_audio({})

    def test_an_unresolved_template_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="unresolved variable"):
            h.resolve_audio({"audioUri": "{{nodes.audio_normalize.output.missing}}"})

    def test_a_non_s3_uri_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="s3://"):
            h.resolve_audio({"audioUri": "https://example.invalid/a.wav"})

    def test_more_than_one_batch_names_chunk_size_1(self) -> None:
        with pytest.raises(NodeContractError, match="chunk_size 1"):
            h.resolve_batch({"items": [_batch(0), _batch(1)]})

    def test_an_empty_chunk_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="refused"):
            h.resolve_batch({"items": []})

    def test_a_batch_without_a_transcript_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="no transcript"):
            h.resolve_batch({"items": [{"index": 0, "spans": None}]})


class TestSubmitAndPark:
    def test_queues_one_job_with_the_batch_spans_and_registers_the_wait(self, registered) -> None:
        models = FakeModels()
        out = _run_with({"items": [_batch()]}, models)

        assert len(models.calls) == 1
        call = models.calls[0]
        assert call["model"] == {"providerId": "internal", "providerModelId": h.ALIGN_MODEL_ID}
        assert call["mode"] == "audio-align"
        assert call["async_"] is True
        assert call["payload"]["audioUri"] == AUDIO
        assert call["payload"]["transcript"] == "one two three four"
        assert len(call["payload"]["transcriptSpans"]) == 2
        assert call["metadata"]["windowIndex"] == 2
        assert call["metadata"]["chunkIndex"] == 2

        assert out.data["event_source"] == "media-lake.models"
        assert out.data["job_id"] == "job-1"
        assert out.data["metadata"]["span_count"] == 2
        assert out.data["metadata"]["window_index"] == 2
        assert out.data["metadata"]["model"] == "wav2vec2-align-en-onnx"
        assert registered == [
            {
                "event_source": "media-lake.models",
                "job_id": "job-1",
                "timeout_seconds": 10800,
                "metadata": {
                    "window_index": 2,
                    "window_start": 2400.0,
                    "window_end": 2518.0,
                    "chunk_index": 2,
                },
            }
        ]

    def test_the_whole_buffer_batch_sends_no_spans(self, registered) -> None:
        models = FakeModels()
        _run_with({"items": [_batch(0, spans=[])]}, models)
        assert "transcriptSpans" not in models.calls[0]["payload"]

    def test_timeout_seconds_is_the_wait_budget(self, registered) -> None:
        _run_with({"items": [_batch()]}, FakeModels(), timeout_seconds=600)
        assert registered[0]["timeout_seconds"] == 600

    def test_a_response_without_a_job_id_is_an_error(self, registered) -> None:
        with pytest.raises(NodeContractError, match="jobId"):
            _run_with({"items": [_batch()]}, FakeModels([{"status": "queued"}]))
        assert registered == []

    def test_the_handle_matches_the_declared_output_schema(self, registered) -> None:
        out = _run_with({"items": [_batch()]}, FakeModels())
        assert_output_matches_manifest(out.data, _MANIFEST, handle="job_handle")


class TestResubmit:
    def _failed(self, message: str) -> dict[str, Any]:
        return {"jobId": "job-old", "status": "failed", "result": {"error": {"message": message}}}

    def test_a_job_the_models_service_lost_is_resubmitted(self, registered) -> None:
        models = FakeModels(
            [
                self._failed(
                    "JOB_TIMEOUT: exceeded its deadline without completing. Its worker was "
                    "lost; resubmit the request."
                )
            ]
        )
        out = _run_with({"items": [_batch()]}, models)
        assert len(models.calls) == 2
        assert out.data["job_id"] == "job-2"
        assert out.data["submissions"] == 2

    def test_a_model_timeout_is_not_resubmitted(self, registered) -> None:
        models = FakeModels([self._failed("MODEL_TIMEOUT: Task timed out after 840 seconds")])
        with pytest.raises(NodeContractError, match="not resubmitted"):
            _run_with({"items": [_batch()]}, models)
        assert len(models.calls) == 1

    def test_resubmits_are_bounded(self, registered) -> None:
        models = FakeModels([self._failed("Rate exceeded"), self._failed("Rate exceeded")])
        with pytest.raises(NodeContractError, match="giving up"):
            _run_with({"items": [_batch()]}, models)
        assert len(models.calls) == 2
