"""Tests for stitch-diarized-windows (1.0.0): pure seam/linking logic and the handler.

Hand-built window documents, no AWS. Covers one/two/three windows, a speaker absent from an
overlap, two natives active in one overlap, a seam duplicate, a failed window, the emitted
document's conformance to the contract, and the declared output_schema against the handler.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
import speech_transcript_contract as contract
import stitch
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

MANIFEST_URI = "s3://data/executions/t/p/e/maps/mr-1/manifest.json"
EXEC_PREFIX = "executions/t/p/e/"


# ---------------------------------------------------------------------------
# Window-document builders
# ---------------------------------------------------------------------------


def _seg(seg_id: int, start: float, end: float, text: str, native: str | None) -> dict[str, Any]:
    return {
        "segment_id": f"seg_{seg_id:05d}",
        "start": start,
        "end": end,
        "text": text,
        "speaker_id": native,
        "native_speaker": native,
        "window_index": None,
        "confidence": None,
        "timing_source": "native_model",
        "speaker_source": "native_model",
        "words": None,
    }


def _window_doc(segments: list[dict[str, Any]], *, diarization: bool = True) -> dict[str, Any]:
    speakers = sorted({s["native_speaker"] for s in segments if s["native_speaker"]})
    duration = max((s["end"] for s in segments), default=0.0)
    return {
        "schema": "speech-transcript.v1",
        "status": "complete",
        "incomplete_reason": None,
        "candidate_id": "moss_native",
        "model_id": "moss-transcribe-diarize-0-9b",
        "language": "en",
        "duration_seconds": duration,
        "capabilities": {
            "transcription": True,
            "segment_timestamps": True,
            "word_timestamps": False,
            "diarization": diarization,
        },
        "timeline": {
            "origin": "asset",
            "region": {"start": segments[0]["start"], "end": duration} if segments else None,
            "source_time_base": None,
            "rendition": {"sample_rate": 16000, "channels": 1, "representation_id": None},
        },
        "speaker_scope": "window",
        "speakers": [
            {
                "speaker_id": sp,
                "native_label": sp,
                "window_index": None,
                "identity_id": None,
                "link_method": None,
            }
            for sp in speakers
        ],
        "segments": segments,
        "speaker_activity": [],
        "events": [],
        "warnings": [],
        "seams": [],
    }


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeS3:
    def __init__(self, documents: dict[str, Any]):
        self.documents = dict(documents)
        self.writes: dict[str, Any] = {}

    def get_json(self, uri: str) -> Any:
        if uri not in self.documents:
            raise FileNotFoundError(uri)
        return self.documents[uri]

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://data/{EXEC_PREFIX}nodes/{instance_id}/artifacts/{name}"

    def put_json(self, uri: str, data: dict[str, Any]) -> None:
        assert uri.startswith(f"s3://data/{EXEC_PREFIX}"), uri
        self.writes[uri] = json.loads(json.dumps(data))


class FakeModels:
    def __init__(self, jobs: dict[str, dict[str, Any]]):
        self.jobs = jobs

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self.jobs[job_id]


@dataclass
class FakeCtx:
    s3: Any
    models: Any
    config: dict[str, Any] = field(default_factory=dict)
    correlation_id: str = "corr-1"
    instance_id: str = "inst-1"
    logger: Any = field(default_factory=MagicMock)


def _scenario(windows: list[list[dict[str, Any]]]) -> tuple[FakeS3, FakeModels, dict]:
    """Build the manifest, chunk outputs, jobs and window transcript docs for `windows`."""
    docs: dict[str, Any] = {}
    jobs: dict[str, Any] = {}
    chunks = []
    for index, segments in enumerate(windows):
        job_id = f"job-{index}"
        chunk_uri = f"s3://data/maps/mr-1/chunks/{index}/output.json"
        transcript_uri = f"s3://data/results/{job_id}/result.json"
        docs[chunk_uri] = {"data": {"job_id": job_id, "index": index}}
        docs[transcript_uri] = _window_doc(segments)
        jobs[job_id] = {
            "status": "succeeded",
            "result": {"output": {"transcriptUri": transcript_uri, "status": "complete"}},
        }
        chunks.append({"index": index, "output_uri": chunk_uri})
    docs[MANIFEST_URI] = {"chunks": list(reversed(chunks))}  # out of order on purpose
    return FakeS3(docs), FakeModels(jobs), {}


def _run_with(s3: FakeS3, models: FakeModels, config: dict[str, Any] | None = None, data=None):
    return _run(
        FakeCtx(s3=s3, models=models, config=config or {}),
        NodeInput(data=data or {"manifest_uri": MANIFEST_URI}),
    )


# ---------------------------------------------------------------------------
# Pure logic: Hungarian, similarity
# ---------------------------------------------------------------------------


def test_hungarian_picks_the_max_overlap_pairing() -> None:
    # Benefit matrix negated to cost: speaker 0<->1 and 1<->0 are the strong pairs.
    m = [[1.0, 9.0], [9.0, 1.0]]
    cost = [[-v for v in row] for row in m]
    assert stitch.hungarian_min_cost(cost) == [(0, 1), (1, 0)]


def test_text_similarity_is_normalised() -> None:
    assert stitch.text_similarity("As I was saying,", "as i was saying") == 1.0
    assert stitch.text_similarity("hello there", "completely different words") < 0.3


# ---------------------------------------------------------------------------
# One window
# ---------------------------------------------------------------------------


def test_one_window_maps_natives_by_first_appearance() -> None:
    s3, models, _ = _scenario(
        [
            [
                _seg(0, 0.5, 3.2, "Good evening.", "S01"),
                _seg(1, 3.4, 6.9, "Thanks for having me.", "S02"),
                _seg(2, 7.1, 11.8, "Let's begin.", "S01"),
            ]
        ]
    )
    out = _run_with(s3, models, data={"manifest_uri": MANIFEST_URI, "audio_duration_sec": 12.0})
    assert out.data["window_count"] == 1
    assert out.data["speaker_scope"] == "asset"
    assert out.data["speaker_count"] == 2
    doc = next(iter(s3.writes.values()))
    labels = {s["speaker_id"]: s["link_method"] for s in doc["speakers"]}
    assert labels == {"SPEAKER_00": "single_window", "SPEAKER_01": "single_window"}
    # First appearance: S01 -> SPEAKER_00.
    assert doc["segments"][0]["speaker_id"] == "SPEAKER_00"
    assert doc["segments"][0]["speaker_source"] == "native_model"
    contract.assert_valid(doc)
    assert out.data["voiceprint_utterances"] == []


def test_one_window_output_matches_manifest() -> None:
    s3, models, _ = _scenario([[_seg(0, 0.0, 2.0, "Hello.", "S01")]])
    out = _run_with(s3, models, data={"manifest_uri": MANIFEST_URI, "audio_duration_sec": 2.0})
    assert_output_matches_manifest(out.data, _MANIFEST, handle="transcript", label="one window")


# ---------------------------------------------------------------------------
# Two windows, linked by overlap
# ---------------------------------------------------------------------------


def _two_window_linked() -> tuple[FakeS3, FakeModels]:
    # Window 0: [0, 130], window 1 starts at 120 (overlap 120..240 with O=120 -> cut 180).
    w0 = [
        _seg(0, 1.0, 20.0, "Welcome back.", "S01"),
        _seg(1, 22.0, 55.0, "Glad to be here.", "S02"),
        # In the overlap both windows see both speakers co-occurring.
        _seg(2, 122.0, 150.0, "As I was saying earlier.", "S01"),
        _seg(3, 152.0, 175.0, "Right, go on.", "S02"),
    ]
    w1 = [
        _seg(0, 122.0, 150.0, "As I was saying earlier.", "S02"),
        _seg(1, 152.0, 175.0, "Right, go on.", "S01"),
        _seg(2, 190.0, 230.0, "Let me continue.", "S02"),
    ]
    s3, models, _ = _scenario([w0, w1])
    return s3, models


def test_two_windows_link_by_overlap() -> None:
    s3, models = _two_window_linked()
    out = _run_with(
        s3,
        models,
        config={"overlapSeconds": 120},
        data={"manifest_uri": MANIFEST_URI, "audio_duration_sec": 240.0},
    )
    assert out.data["window_count"] == 2
    assert out.data["speaker_scope"] == "asset"
    # Two global speakers despite four local labels across the two windows.
    assert out.data["speaker_count"] == 2
    doc = next(iter(s3.writes.values()))
    contract.assert_valid(doc)
    assert len(doc["seams"]) == 1
    # A cross-window segment carries the overlap_link speaker source.
    assert any(seg["speaker_source"] == "overlap_link" for seg in doc["segments"])


def test_two_windows_output_matches_manifest() -> None:
    s3, models = _two_window_linked()
    out = _run_with(s3, models, config={"overlapSeconds": 120}, data={"manifest_uri": MANIFEST_URI})
    assert_output_matches_manifest(out.data, _MANIFEST, handle="transcript", label="two windows")


# ---------------------------------------------------------------------------
# Seam de-duplication keeps a segment once
# ---------------------------------------------------------------------------


def test_seam_dedupe_keeps_each_segment_once_by_midpoint() -> None:
    s3, models = _two_window_linked()
    _run_with(s3, models, config={"overlapSeconds": 120}, data={"manifest_uri": MANIFEST_URI})
    doc = next(iter(s3.writes.values()))
    texts = [seg["text"] for seg in doc["segments"]]
    # The fixtures' regions are w0 [1, 175] and w1 [122, 230], so the shared span is
    # [122, 175] and the cut its midpoint, 148.5. "As I was saying earlier." (midpoint 136)
    # is kept from the LEFT window, "Right, go on." (midpoint 163.5) from the RIGHT one —
    # each exactly once.
    assert texts.count("As I was saying earlier.") == 1
    assert texts.count("Right, go on.") == 1
    seam = doc["seams"][0]
    assert seam["cut"] == pytest.approx(148.5)
    assert (seam["dropped_left"], seam["dropped_right"]) == (1, 1)


def _regioned(segments, start: float, end: float, **extra) -> dict[str, Any]:
    doc = _window_doc(segments)
    doc["timeline"]["region"] = {"start": start, "end": end}
    doc.update(extra)
    return doc


def test_silence_at_the_start_of_the_overlap_does_not_drop_speech() -> None:
    # Window 1 is decoded from 100 s but its first speech is at 260 s, after the overlap
    # [100, 220]. Deriving the seam from that first segment would put the cut at 320 and drop
    # window 1's speech in [260, 320), which window 0 never transcribed.
    w0 = [_seg(0, 10.0, 90.0, "Host opening.", "S01")]
    w1 = [_seg(0, 260.0, 300.0, "Speech after the overlap.", "S01")]
    docs = [_regioned(w0, 0.0, 220.0), _regioned(w1, 100.0, 400.0)]
    result = stitch.stitch_windows(docs, stitch.StitchParams(overlap_seconds=120.0))
    texts = [seg["text"] for seg in result["document"]["segments"]]
    assert texts == ["Host opening.", "Speech after the overlap."]
    assert result["document"]["seams"][0]["cut"] == pytest.approx(160.0)


def test_a_missing_middle_window_is_not_a_seam_and_keeps_real_indices() -> None:
    # Window 1 failed upstream. Windows 0 and 2 do not overlap, so nothing may be dropped,
    # and window 2's segments must keep window_index 2.
    w0 = [_seg(0, 10.0, 90.0, "From window zero.", "S01")]
    w2 = [_seg(0, 250.0, 260.0, "From window two.", "S01")]
    docs = [_regioned(w0, 0.0, 220.0), _regioned(w2, 200.0 + 40.0, 400.0)]
    result = stitch.stitch_windows(
        docs, stitch.StitchParams(overlap_seconds=120.0), window_indices=[0, 2]
    )
    doc = result["document"]
    assert [s["text"] for s in doc["segments"]] == ["From window zero.", "From window two."]
    assert [s["window_index"] for s in doc["segments"]] == [0, 2]
    assert doc["seams"] == []


def test_an_incomplete_window_makes_the_stitched_document_incomplete() -> None:
    w0 = [_seg(0, 10.0, 90.0, "Fine.", "S01")]
    w1 = [_seg(0, 150.0, 200.0, "Cut short", "S01")]
    docs = [
        _regioned(w0, 0.0, 220.0),
        _regioned(
            w1, 100.0, 400.0, status="incomplete", incomplete_reason="token_budget_exhausted"
        ),
    ]
    result = stitch.stitch_windows(docs, stitch.StitchParams(overlap_seconds=120.0))
    assert result["status"] == "incomplete"
    assert result["document"]["incomplete_reason"] == "token_budget_exhausted"
    assert any(w["window_index"] == 1 for w in result["document"]["warnings"])
    contract.assert_valid(result["document"])


def test_duration_is_the_asset_duration_the_windows_report() -> None:
    w0 = [_seg(0, 10.0, 90.0, "Speech ends early.", "S01")]
    doc = _regioned(w0, 0.0, 600.0, duration_seconds=600.0)
    result = stitch.stitch_windows([doc], stitch.StitchParams())
    assert result["duration_seconds"] == pytest.approx(600.0)


def test_events_are_carried_once_across_a_seam() -> None:
    w0 = [_seg(0, 10.0, 90.0, "Before.", "S01")]
    w1 = [_seg(0, 250.0, 300.0, "After.", "S01")]
    applause = {"start": 130.0, "end": 132.0, "label": "applause", "window_index": None}
    docs = [
        _regioned(w0, 0.0, 220.0, events=[applause]),
        _regioned(w1, 100.0, 400.0, events=[dict(applause)]),
    ]
    result = stitch.stitch_windows(docs, stitch.StitchParams(overlap_seconds=120.0))
    events = result["document"]["events"]
    assert [(e["label"], e["window_index"]) for e in events] == [("applause", 0)]
    contract.assert_valid(result["document"])


def test_seam_reports_a_near_duplicate() -> None:
    s3, models = _two_window_linked()
    _run_with(s3, models, config={"overlapSeconds": 120}, data={"manifest_uri": MANIFEST_URI})
    doc = next(iter(s3.writes.values()))
    seam = doc["seams"][0]
    assert any("saying" in t.lower() for t in seam["duplicate_texts"])


# ---------------------------------------------------------------------------
# Speaker absent from the overlap -> unlinked -> window_partial + voiceprints
# ---------------------------------------------------------------------------


def test_speaker_absent_from_overlap_is_unlinked() -> None:
    # Window 1's S02 only speaks AFTER the overlap, so it cannot be linked by overlap.
    w0 = [
        _seg(0, 1.0, 40.0, "Opening remarks from the host.", "S01"),
        _seg(1, 122.0, 170.0, "Still the host in the overlap.", "S01"),
    ]
    w1 = [
        _seg(0, 122.0, 170.0, "Still the host in the overlap.", "S01"),
        _seg(1, 190.0, 240.0, "A brand new guest speaks much later.", "S02"),
    ]
    s3, models, _ = _scenario([w0, w1])
    out = _run_with(
        s3,
        models,
        config={"overlapSeconds": 120},
        data={"manifest_uri": MANIFEST_URI, "audio_duration_sec": 240.0},
    )
    doc = next(iter(s3.writes.values()))
    assert out.data["speaker_scope"] == "window_partial"
    methods = {s["speaker_id"]: s["link_method"] for s in doc["speakers"]}
    assert "none" in methods.values()
    assert any(w["code"] == "speaker_unlinked" for w in doc["warnings"])
    # Unlinked present => voiceprint utterances emitted for every (window, native).
    assert out.data["voiceprint_utterances"]
    ids = {u["id"] for u in out.data["voiceprint_utterances"]}
    assert any(i.startswith("1:S02:") for i in ids)
    contract.assert_valid(doc)


# ---------------------------------------------------------------------------
# Two natives active in one overlap are not cross-merged
# ---------------------------------------------------------------------------


def test_two_natives_in_one_window_are_never_merged() -> None:
    s3, models = _two_window_linked()
    _run_with(s3, models, config={"overlapSeconds": 120}, data={"manifest_uri": MANIFEST_URI})
    doc = next(iter(s3.writes.values()))
    # Within window 0, S01 and S02 must map to different globals.
    w0_map = {}
    for seg in doc["segments"]:
        if seg["window_index"] == 0 and seg["native_speaker"]:
            w0_map[seg["native_speaker"]] = seg["speaker_id"]
    assert w0_map["S01"] != w0_map["S02"]


# ---------------------------------------------------------------------------
# Three windows chain through union-find
# ---------------------------------------------------------------------------


def test_three_windows_chain_one_speaker() -> None:
    # One speaker talks continuously through both seams under different local labels.
    w0 = [_seg(0, 10.0, 170.0, "one speaker talking throughout the first window", "S01")]
    w1 = [_seg(0, 130.0, 290.0, "one speaker talking throughout the second window", "S02")]
    w2 = [_seg(0, 250.0, 400.0, "one speaker talking throughout the third window", "S01")]
    s3, models, _ = _scenario([w0, w1, w2])
    out = _run_with(
        s3,
        models,
        config={"overlapSeconds": 120, "minLinkFraction": 0.1, "minLinkSeconds": 3},
        data={"manifest_uri": MANIFEST_URI, "audio_duration_sec": 400.0},
    )
    doc = next(iter(s3.writes.values()))
    assert out.data["window_count"] == 3
    assert len(doc["seams"]) == 2
    # All three windows' single speaker chain to ONE global.
    assert out.data["speaker_count"] == 1
    assert out.data["speaker_scope"] == "asset"
    contract.assert_valid(doc)


# ---------------------------------------------------------------------------
# Failed window
# ---------------------------------------------------------------------------


def test_failed_window_is_a_warning_by_default() -> None:
    s3, models, _ = _scenario(
        [
            [_seg(0, 0.0, 30.0, "good window", "S01")],
            [_seg(0, 0.0, 30.0, "doomed window", "S01")],
        ]
    )
    # Break window 1's job.
    models.jobs["job-1"] = {"status": "failed", "result": {"error": {"message": "oom"}}}
    out = _run_with(s3, models, config={"overlapSeconds": 120}, data={"manifest_uri": MANIFEST_URI})
    assert out.data["status"] == "incomplete"
    assert out.data["incomplete_reason"] == "window_failed"
    assert any(w["code"] == "window_failed" for w in out.data["warnings"])
    doc = next(iter(s3.writes.values()))
    contract.assert_valid(doc)


def test_failed_window_fails_the_node_when_configured() -> None:
    s3, models, _ = _scenario(
        [[_seg(0, 0.0, 30.0, "good", "S01")], [_seg(0, 0.0, 30.0, "bad", "S01")]]
    )
    models.jobs["job-1"] = {"status": "failed", "result": {"error": {"message": "oom"}}}
    with pytest.raises(NodeContractError):
        _run_with(
            s3,
            models,
            config={"overlapSeconds": 120, "failOnIncompleteWindow": True},
            data={"manifest_uri": MANIFEST_URI},
        )


# ---------------------------------------------------------------------------
# Input guards
# ---------------------------------------------------------------------------


def test_missing_manifest_uri_is_a_contract_error() -> None:
    with pytest.raises(NodeContractError):
        _run_with(FakeS3({}), FakeModels({}), data={"map_run_id": "mr-1"})


def test_empty_map_is_refused() -> None:
    with pytest.raises(NodeContractError):
        _run_with(FakeS3({}), FakeModels({}), data={"empty": True})


# ---------------------------------------------------------------------------
# The vendored contract validator matches the contract's own copy
# ---------------------------------------------------------------------------


def test_vendored_contract_matches_the_source_of_truth() -> None:
    node_copy = Path(h.__file__).resolve().parent / "speech_transcript_contract.py"
    source = (
        Path(h.__file__).resolve().parents[5] / "contracts" / "speech-transcript" / "validate.py"
    )
    assert node_copy.read_text(encoding="utf-8") == source.read_text(encoding="utf-8"), (
        "the node's vendored speech_transcript_contract.py has drifted from "
        "contracts/speech-transcript/validate.py; re-copy it."
    )
