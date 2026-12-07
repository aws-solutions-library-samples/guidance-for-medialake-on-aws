"""The collect node's contract: walk the manifest, fetch each window's job, emit one series.

Nothing here waits. Every iteration was resumed by its completion event before this runs,
so a job that is not ``succeeded`` is a wiring fault, not a race.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__

MANIFEST = "s3://data/executions/t/p/e/maps/mr-1/manifest.json"


class FakeS3:
    def __init__(self, documents: dict[str, Any]):
        self.documents = documents

    def get_json(self, uri: str) -> Any:
        if uri not in self.documents:
            raise FileNotFoundError(uri)
        return self.documents[uri]


class FakeModels:
    def __init__(self, jobs: dict[str, dict[str, Any]]):
        self.jobs = jobs
        self.fetched: list[str] = []

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.fetched.append(job_id)
        return self.jobs[job_id]


@dataclass
class FakeCtx:
    s3: Any
    models: Any
    config: dict[str, Any] = field(default_factory=dict)
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)


def _chunk_output(index: int, job_id: str, start: float, end: float) -> dict[str, Any]:
    """A submit node's output document AFTER map-items folded the router callback."""
    return {
        "data": {
            "event_source": "media-lake.models",
            "job_id": job_id,
            "index": index,
            "start": start,
            "end": end,
            "content_seconds": end - start,
            "region_count": 2,
            "requested_language": "en",
            "model": "internal/whisper",
            "payload_uri": f"s3://data/.../{job_id}/output.json",
            "status": "completed",
        },
        "callback": {"payload_uri": "...", "status": "completed"},
    }


def _succeeded(segments: list[dict[str, Any]], language: str = "en", conf: float = 0.99):
    return {
        "status": "succeeded",
        "result": {
            "output": {"segments": segments, "language": language, "languageConfidence": conf}
        },
    }


def _fixture(*windows: tuple[int, str, float, float]) -> tuple[FakeS3, dict[str, str]]:
    chunk_uris = {}
    docs: dict[str, Any] = {}
    for index, job_id, start, end in windows:
        uri = f"s3://data/maps/mr-1/chunks/{index}/output.json"
        chunk_uris[job_id] = uri
        docs[uri] = _chunk_output(index, job_id, start, end)
    docs[MANIFEST] = {
        "chunks": [
            {"index": index, "output_uri": chunk_uris[job_id]}
            for index, job_id, _, _ in reversed(windows)  # out of order on purpose
        ]
    }
    return FakeS3(docs), chunk_uris


def _run_with(s3: FakeS3, models: FakeModels, config: dict[str, Any] | None = None):
    return _run(
        FakeCtx(s3=s3, models=models, config=config or {}),
        NodeInput(data={"manifest_uri": MANIFEST, "map_run_id": "mr-1", "chunk_count": 2}),
    )


class TestResolveManifest:
    def test_an_empty_map_is_an_empty_transcript_not_an_error(self) -> None:
        out = _run(
            FakeCtx(s3=FakeS3({}), models=FakeModels({})),
            NodeInput(data={"empty": True, "manifest_uri": ""}),
        )
        assert out.data["empty"] is True
        assert out.data["asr_output"]["segments"] == []
        assert out.data["window_count"] == 0

    def test_a_missing_manifest_names_the_wiring(self) -> None:
        with pytest.raises(NodeContractError, match="manifest_uri"):
            h.resolve_manifest_uri({"segments": []})


class TestCollect:
    def test_fetches_each_window_once_and_concatenates_in_window_order(self) -> None:
        s3, _ = _fixture((0, "job-a", 0.0, 60.0), (1, "job-b", 60.0, 120.0))
        models = FakeModels(
            {
                "job-a": _succeeded([{"start": 1.0, "end": 2.0, "text": "one"}], conf=0.95),
                "job-b": _succeeded([{"start": 61.0, "end": 62.0, "text": "two"}], conf=0.80),
            }
        )
        out = _run_with(s3, models)

        assert sorted(models.fetched) == ["job-a", "job-b"]
        assert [s["text"] for s in out.data["asr_output"]["segments"]] == ["one", "two"]
        assert out.data["segment_count"] == 2
        assert out.data["window_count"] == 2
        assert out.data["failed_windows"] == 0
        assert out.data["region_count"] == 4
        assert out.data["asr_output"]["language"] == "en"
        # The MINIMUM confidence, not the mean.
        assert out.data["asr_output"]["languageConfidence"] == pytest.approx(0.80)
        assert out.data["language_confidence"] == pytest.approx(0.80)
        assert out.data["model"] == "internal/whisper"
        assert [w["job_id"] for w in out.data["windows"]] == ["job-a", "job-b"]

    def test_a_window_whose_job_did_not_succeed_fails_the_node(self) -> None:
        s3, _ = _fixture((0, "job-a", 0.0, 60.0))
        models = FakeModels(
            {"job-a": {"status": "failed", "result": {"error": {"message": "boom"}}}}
        )
        with pytest.raises(NodeContractError, match="not succeeded: boom"):
            _run_with(s3, models)

    def test_a_still_running_job_is_a_wiring_fault_even_when_tolerating(self) -> None:
        """Nothing here waits; a running job means the callback resumed the wrong thing."""
        s3, _ = _fixture((0, "job-a", 0.0, 60.0))
        models = FakeModels({"job-a": {"status": "running"}})
        with pytest.raises(NodeContractError, match="not succeeded"):
            _run_with(s3, models, {"failOnMissingWindow": False})

    def test_tolerating_drops_a_failed_window_and_counts_it(self) -> None:
        s3, _ = _fixture((0, "job-a", 0.0, 60.0), (1, "job-b", 60.0, 120.0))
        models = FakeModels(
            {
                "job-a": {"status": "failed", "result": {"error": {"message": "boom"}}},
                "job-b": _succeeded([{"start": 61.0, "end": 62.0, "text": "two"}]),
            }
        )
        out = _run_with(s3, models, {"failOnMissingWindow": False})
        assert out.data["failed_windows"] == 1
        assert out.data["window_count"] == 1
        assert [s["text"] for s in out.data["segments"]] == ["two"]

    def test_a_chunk_output_without_a_job_id_names_the_processor(self) -> None:
        s3, uris = _fixture((0, "job-a", 0.0, 60.0))
        s3.documents[uris["job-a"]] = {"data": {"asr_output": {"segments": []}}}
        with pytest.raises(NodeContractError, match="transcribe-window-submit"):
            _run_with(s3, FakeModels({}))

    def test_an_unreadable_chunk_output_fails_by_default(self) -> None:
        s3, uris = _fixture((0, "job-a", 0.0, 60.0))
        del s3.documents[uris["job-a"]]
        with pytest.raises(NodeContractError, match="unreadable"):
            _run_with(s3, FakeModels({}))

    def test_all_windows_dropped_is_not_silence(self) -> None:
        s3, uris = _fixture((0, "job-a", 0.0, 60.0))
        del s3.documents[uris["job-a"]]
        with pytest.raises(NodeContractError, match="no window produced"):
            _run_with(s3, FakeModels({}), {"failOnMissingWindow": False})

    def test_a_manifest_with_no_chunks_is_a_broken_wire(self) -> None:
        s3 = FakeS3({MANIFEST: {"chunks": []}})
        with pytest.raises(NodeContractError, match="lists no chunks"):
            _run_with(s3, FakeModels({}))


class TestOutputContract:
    def _manifest(self) -> dict[str, Any]:
        import json
        from pathlib import Path

        return json.loads((Path(__file__).parents[1] / "node-manifest.json").read_text())

    def test_a_collected_transcript_matches_the_declared_output_schema(self) -> None:
        from medialake_node_core.output_contract import assert_output_matches_manifest

        s3, _ = _fixture((0, "job-a", 0.0, 60.0))
        out = _run_with(s3, FakeModels({"job-a": _succeeded([{"start": 1.0, "text": "x"}])}))
        assert_output_matches_manifest(
            out.data, self._manifest(), handle="transcript", absent_ok=("empty",)
        )

    def test_an_empty_map_matches_the_declared_output_schema(self) -> None:
        from medialake_node_core.output_contract import assert_output_matches_manifest

        out = _run(
            FakeCtx(s3=FakeS3({}), models=FakeModels({})),
            NodeInput(data={"empty": True}),
        )
        assert_output_matches_manifest(
            out.data, self._manifest(), handle="transcript", absent_ok=("manifest_uri", "model")
        )


def _with_quality(job: dict[str, Any], quality: dict[str, Any]) -> dict[str, Any]:
    job["result"]["output"]["quality"] = quality
    return job


class TestQuality:
    """Each window's quality block, combined into one for the asset (dropped before 1.0.2)."""

    def test_counts_are_summed_the_loop_takes_the_worst_window_and_scores_are_weighted(
        self,
    ) -> None:
        s3, _ = _fixture((0, "job-a", 0.0, 30.0), (1, "job-b", 30.0, 120.0))
        models = FakeModels(
            {
                "job-a": _with_quality(
                    _succeeded([{"start": 1.0, "end": 2.0, "text": "one"}]),
                    {
                        "score": 0.9,
                        "compressionRatio": 1.5,
                        "probableLoop": False,
                        "wordTimingsEstimatedSegments": 1,
                        "wordProbabilitiesUnavailableSegments": 0,
                    },
                ),
                "job-b": _with_quality(
                    _succeeded([{"start": 31.0, "end": 32.0, "text": "two"}]),
                    {
                        "score": 0.5,
                        "compressionRatio": 2.6,
                        "probableLoop": True,
                        "wordTimingsEstimatedSegments": 2,
                        "wordProbabilitiesUnavailableSegments": 1,
                    },
                ),
            }
        )
        quality = _run_with(s3, models).data["asr_output"]["quality"]
        assert quality["wordTimingsEstimatedSegments"] == 3
        assert quality["wordProbabilitiesUnavailableSegments"] == 1
        assert quality["probableLoop"] is True and quality["compressionRatio"] == 2.6
        # 30 s at 0.9 and 90 s at 0.5.
        assert quality["score"] == pytest.approx((0.9 * 30 + 0.5 * 90) / 120)

    def test_no_window_reporting_quality_leaves_it_null_not_zero(self) -> None:
        s3, _ = _fixture((0, "job-a", 0.0, 60.0))
        models = FakeModels({"job-a": _succeeded([{"start": 1.0, "end": 2.0, "text": "one"}])})
        assert _run_with(s3, models).data["asr_output"]["quality"] is None

    def test_a_count_only_some_windows_report_is_the_sum_of_those(self) -> None:
        s3, _ = _fixture((0, "job-a", 0.0, 60.0), (1, "job-b", 60.0, 120.0))
        models = FakeModels(
            {
                "job-a": _with_quality(
                    _succeeded([{"start": 1.0, "end": 2.0, "text": "one"}]),
                    {"score": 0.8, "compressionRatio": 1.4, "wordTimingsEstimatedSegments": 2},
                ),
                "job-b": _with_quality(
                    _succeeded([{"start": 61.0, "end": 62.0, "text": "two"}]),
                    {"score": 0.8, "compressionRatio": 1.4},
                ),
            }
        )
        quality = _run_with(s3, models).data["asr_output"]["quality"]
        assert quality["wordTimingsEstimatedSegments"] == 2
        assert "wordProbabilitiesUnavailableSegments" not in quality

    def test_segment_flags_pass_through_unchanged(self) -> None:
        s3, _ = _fixture((0, "job-a", 0.0, 60.0))
        seg = {"start": 1.0, "end": 2.0, "text": "Bram Okafor.", "wordProbabilities": "unavailable"}
        models = FakeModels({"job-a": _succeeded([seg])})
        (out_seg,) = _run_with(s3, models).data["asr_output"]["segments"]
        assert out_seg["wordProbabilities"] == "unavailable"
