"""Tests for link-speakers-by-voiceprint (1.0.0): pure relinking and the handler.

Hand-built stitched documents and embeddings, no AWS. Covers a voiceprint accept, a reject
below threshold, the same-window guard, pass-through (nothing to link, no embeddings), the
relinked document's conformance to the contract, and the declared output_schema.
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
import voiceprint_link as vp
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

TRANSCRIPT_URI = (
    "s3://data/executions/t/p/e/nodes/stitch/artifacts/transcripts/stitched_transcript.json"
)
EXEC_PREFIX = "executions/t/p/e/"
DIM = 8


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _unit(seed: float) -> list[float]:
    """A deterministic unit-ish vector pointing in a seed-dependent direction."""
    base = [0.0] * DIM
    i = int(seed) % DIM
    base[i] = 1.0
    base[(i + 1) % DIM] = seed - int(seed)
    return base


def _seg(seg_id, start, end, text, speaker, native, window) -> dict[str, Any]:
    return {
        "segment_id": f"seg_{seg_id:05d}",
        "start": start,
        "end": end,
        "text": text,
        "speaker_id": speaker,
        "native_speaker": native,
        "window_index": window,
        "confidence": None,
        "timing_source": "native_model",
        "speaker_source": "overlap_link",
        "words": None,
    }


def _speaker(label, native, window, method) -> dict[str, Any]:
    return {
        "speaker_id": label,
        "native_label": native,
        "window_index": window,
        "identity_id": None,
        "link_method": method,
    }


def _stitched(speakers, segments, scope) -> dict[str, Any]:
    duration = max((s["end"] for s in segments), default=0.0)
    windows = {s["window_index"] for s in segments if s["window_index"] is not None}
    seams = (
        [
            {
                "index": 0,
                "overlap_start": 120.0,
                "overlap_end": 240.0,
                "cut": 180.0,
                "dropped_left": 0,
                "dropped_right": 0,
                "single_sided_texts": [],
                "duplicate_texts": [],
            }
        ]
        if len(windows) > 1
        else []
    )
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
            "diarization": True,
        },
        "timeline": {
            "origin": "asset",
            "region": None,
            "source_time_base": None,
            "rendition": {"sample_rate": 16000, "channels": 1, "representation_id": None},
        },
        "speaker_scope": scope,
        "speakers": speakers,
        "segments": segments,
        "speaker_activity": [
            {"start": s["start"], "end": s["end"], "speaker_id": s["speaker_id"]} for s in segments
        ],
        "events": [],
        "warnings": [{"code": "speaker_unlinked", "message": "x", "window_index": 1}]
        if scope == "window_partial"
        else [],
        "seams": seams,
    }


# A canonical "someone reappears late and is unlinked" document: SPEAKER_00 (S01 in both
# windows 0 and 1, overlap-linked), SPEAKER_01 (S02 window 0, overlap), SPEAKER_02 (S02
# window 1, unlinked — only speaks after the overlap).
def _window_partial_doc() -> dict[str, Any]:
    speakers = [
        _speaker("SPEAKER_00", "S01", 0, "overlap"),
        _speaker("SPEAKER_01", "S02", 0, "overlap"),
        _speaker("SPEAKER_02", "S02", 1, "none"),
    ]
    segments = [
        _seg(0, 1.0, 40.0, "host open", "SPEAKER_00", "S01", 0),
        _seg(1, 45.0, 90.0, "guest A speaks", "SPEAKER_01", "S02", 0),
        _seg(2, 130.0, 175.0, "host again", "SPEAKER_00", "S01", 1),
        _seg(3, 200.0, 240.0, "guest A returns much later", "SPEAKER_02", "S02", 1),
    ]
    return _stitched(speakers, segments, "window_partial")


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeS3Client:
    pass


class FakeS3:
    def __init__(self, documents: dict[str, Any]):
        self.documents = dict(documents)
        self.writes: dict[str, Any] = {}
        self.client = FakeS3Client()

    def get_json(self, uri: str) -> Any:
        if uri not in self.documents:
            raise FileNotFoundError(uri)
        return self.documents[uri]

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://data/{EXEC_PREFIX}nodes/{instance_id}/artifacts/{name}"

    def put_json(self, uri: str, data: dict[str, Any]) -> None:
        assert uri.startswith(f"s3://data/{EXEC_PREFIX}"), uri
        self.writes[uri] = json.loads(json.dumps(data))


@dataclass
class FakeCtx:
    s3: Any
    config: dict[str, Any] = field(default_factory=dict)
    correlation_id: str = "corr-1"
    instance_id: str = "link-1"
    logger: Any = field(default_factory=MagicMock)


def _run_with(monkeypatch, s3, embeddings, config=None, extra_data=None):
    monkeypatch.setattr(h, "read_artifact", lambda client, ref: list(embeddings))
    data = {"transcript_uri": TRANSCRIPT_URI}
    if embeddings is not None:
        data["embeddings_artifact"] = {"uri": "s3://data/emb/artifact.json"}
    if extra_data:
        data.update(extra_data)
    cfg = {"transcriptRef": TRANSCRIPT_URI}
    cfg.update(config or {})
    return _run(FakeCtx(s3=s3, config=cfg), NodeInput(data=data))


# ---------------------------------------------------------------------------
# Pure maths
# ---------------------------------------------------------------------------


def test_cosine_similarity_bounds() -> None:
    assert vp.cosine_similarity([1, 0, 0], [1, 0, 0]) == pytest.approx(1.0)
    assert vp.cosine_similarity([1, 0, 0], [0, 1, 0]) == pytest.approx(0.0)
    assert vp.cosine_similarity([0, 0, 0], [1, 0, 0]) == 0.0


# ---------------------------------------------------------------------------
# Accept: the unlinked guest's voiceprint matches the overlap guest in window 0
# ---------------------------------------------------------------------------


def _embeddings(direction: dict[tuple[int, str], float]) -> list[dict[str, Any]]:
    """Two vectors per (window, native), pointing in the seed direction given."""
    rows = []
    for (window, native), seed in direction.items():
        for n in range(2):
            rows.append({"id": f"{window}:{native}:{n}", "embedding": _unit(seed)})
    return rows


def test_voiceprint_accept_links_the_late_speaker(monkeypatch) -> None:
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    # window-0 S02 and window-1 S02 point the SAME direction => same voice.
    emb = _embeddings(
        {
            (0, "S01"): 1.0,
            (0, "S02"): 3.0,
            (1, "S01"): 1.0,
            (1, "S02"): 3.0,  # same as window-0 S02 => should link
        }
    )
    out = _run_with(monkeypatch, s3, emb, config={"similarityThreshold": 0.6})
    assert out.data["links"], "expected a voiceprint link"
    link = out.data["links"][0]
    assert link["method"] == "voiceprint"
    assert link["window_index"] == 1 and link["native_speaker"] == "S02"
    assert out.data["speaker_scope"] == "asset"
    # Two distinct global speakers after folding the late guest into SPEAKER_01's voice.
    assert out.data["speaker_count"] == 2
    doc = next(iter(s3.writes.values()))
    contract.assert_valid(doc)
    assert any(seg["speaker_source"] == "voiceprint_link" for seg in doc["segments"])


def test_voiceprint_accept_output_matches_manifest(monkeypatch) -> None:
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    emb = _embeddings({(0, "S01"): 1.0, (0, "S02"): 3.0, (1, "S01"): 1.0, (1, "S02"): 3.0})
    out = _run_with(monkeypatch, s3, emb)
    assert_output_matches_manifest(out.data, _MANIFEST, handle="transcript", label="accept")


# ---------------------------------------------------------------------------
# Reject: the late speaker's voiceprint is unlike every global
# ---------------------------------------------------------------------------


def test_voiceprint_reject_below_threshold(monkeypatch) -> None:
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    emb = _embeddings(
        {
            (0, "S01"): 1.0,
            (0, "S02"): 3.0,
            (1, "S01"): 1.0,
            (1, "S02"): 6.0,  # a different direction from every global
        }
    )
    out = _run_with(monkeypatch, s3, emb, config={"similarityThreshold": 0.9})
    assert out.data["links"] == []
    assert out.data["speaker_scope"] == "window_partial"
    doc = next(iter(s3.writes.values()))
    contract.assert_valid(doc)
    # The unlinked speaker is still 'none'.
    assert any(s["link_method"] == "none" for s in doc["speakers"])


# ---------------------------------------------------------------------------
# Same-window guard: an unlinked speaker never links to a global only in its own window
# ---------------------------------------------------------------------------


def test_same_window_match_is_refused(monkeypatch) -> None:
    # A single-window document where S02 (window 0) is (artificially) unlinked, and the only
    # candidate global SPEAKER_00 is also window-0 only. Even with identical voiceprints the
    # match is refused because both live only in window 0.
    speakers = [
        _speaker("SPEAKER_00", "S01", 0, "overlap"),
        _speaker("SPEAKER_01", "S02", 0, "none"),
    ]
    segments = [
        _seg(0, 1.0, 40.0, "a", "SPEAKER_00", "S01", 0),
        _seg(1, 45.0, 90.0, "b", "SPEAKER_01", "S02", 0),
    ]
    doc = _stitched(speakers, segments, "window_partial")
    s3 = FakeS3({TRANSCRIPT_URI: doc})
    emb = _embeddings({(0, "S01"): 2.0, (0, "S02"): 2.0})  # identical direction
    out = _run_with(monkeypatch, s3, emb, config={"similarityThreshold": 0.5})
    assert out.data["links"] == []
    assert out.data["speaker_scope"] == "window_partial"


# ---------------------------------------------------------------------------
# Pass-through
# ---------------------------------------------------------------------------


def test_nothing_to_link_passes_through(monkeypatch) -> None:
    speakers = [_speaker("SPEAKER_00", "S01", 0, "single_window")]
    segments = [_seg(0, 0.0, 10.0, "only speaker", "SPEAKER_00", "S01", 0)]
    doc = _stitched(speakers, segments, "asset")
    s3 = FakeS3({TRANSCRIPT_URI: doc})
    out = _run_with(monkeypatch, s3, _embeddings({(0, "S01"): 1.0}))
    assert out.data["links"] == []
    assert out.data["speaker_scope"] == "asset"
    written = next(iter(s3.writes.values()))
    # A NEW doc is written (never the stitch uri) and it still conforms.
    assert list(s3.writes)[0].endswith("relinked_transcript.json")
    contract.assert_valid(written)


def test_no_embeddings_passes_through(monkeypatch) -> None:
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    # No embeddings_artifact on the input, and read_artifact returns nothing.
    monkeypatch.setattr(h, "read_artifact", lambda client, ref: [])
    out = _run(
        FakeCtx(s3=s3, config={"transcriptRef": TRANSCRIPT_URI}),
        NodeInput(data={"transcript_uri": TRANSCRIPT_URI}),
    )
    assert out.data["links"] == []
    # Unchanged scope — still window_partial.
    assert out.data["speaker_scope"] == "window_partial"


def test_writes_a_new_doc_not_the_stitch_uri(monkeypatch) -> None:
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    emb = _embeddings({(0, "S01"): 1.0, (0, "S02"): 3.0, (1, "S01"): 1.0, (1, "S02"): 3.0})
    _run_with(monkeypatch, s3, emb)
    assert TRANSCRIPT_URI not in s3.writes
    assert all("relinked_transcript.json" in uri for uri in s3.writes)


# ---------------------------------------------------------------------------
# Self-embedding through the Models Service (the pipeline's normal path)
# ---------------------------------------------------------------------------

AUDIO_URI = "s3://data/asr/derivative.wav"


class FakeModels:
    """Records invoke/get_job; answers with the vectors keyed by utterance id."""

    def __init__(self, vectors: dict[str, list[float]], statuses=("running", "succeeded")):
        self.vectors = vectors
        self.statuses = list(statuses)
        self.invocations: list[dict[str, Any]] = []
        self.polls = 0

    def invoke(self, model, input, *, mode, async_, metadata=None):  # noqa: A002
        self.invocations.append({"model": model, "input": input, "mode": mode, "async": async_})
        return {"jobId": f"job-{len(self.invocations)}", "status": "queued"}

    def get_job(self, job_id):
        status = self.statuses[min(self.polls, len(self.statuses) - 1)]
        self.polls += 1
        regions = self.invocations[int(job_id.split("-")[1]) - 1]["input"]["regions"]
        items = [{"id": r["id"], "embedding": self.vectors[r["id"]]} for r in regions]
        return {"jobId": job_id, "status": status, "result": {"items": items}}


def _utterances(keys: list[tuple[int, str]]) -> list[dict[str, Any]]:
    rows = []
    for window, native in keys:
        for n in range(2):
            rows.append(
                {
                    "id": f"{window}:{native}:{n}",
                    "start": 10.0 * n + 100.0 * window,
                    "end": 10.0 * n + 100.0 * window + 4.0,
                    "window_index": window,
                    "native_speaker": native,
                }
            )
    return rows


def _self_embed_ctx(s3, models, config=None):
    cfg = {"transcriptRef": TRANSCRIPT_URI, "audioUri": AUDIO_URI, "pollIntervalSeconds": 1}
    cfg.update(config or {})
    ctx = FakeCtx(s3=s3, config=cfg)
    ctx.models = models
    ctx.node_id = "link-speakers-by-voiceprint"
    ctx.pipeline_id = "p"
    ctx.execution_id = "e"
    return ctx


def test_self_embeds_and_links_when_utterances_are_offered(monkeypatch) -> None:
    monkeypatch.setattr("embed_client.time.sleep", lambda _s: None)
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    keys = [(0, "S01"), (0, "S02"), (1, "S01"), (1, "S02")]
    seeds = {(0, "S01"): 1.0, (0, "S02"): 3.0, (1, "S01"): 1.0, (1, "S02"): 3.0}
    vectors = {
        u["id"]: _unit(seeds[(u["window_index"], u["native_speaker"])]) for u in _utterances(keys)
    }
    models = FakeModels(vectors)
    out = _run(
        _self_embed_ctx(s3, models),
        NodeInput(
            data={"transcript_uri": TRANSCRIPT_URI, "voiceprint_utterances": _utterances(keys)}
        ),
    )
    assert len(models.invocations) == 1
    call = models.invocations[0]
    # The same request voice-embed-batches sends: same model, mode, region shape.
    assert call["mode"] == "audio-embed" and call["async"] is True
    assert call["model"]["providerModelId"] == "wespeaker-voxceleb-resnet34-lm-onnx"
    assert call["input"]["audioUri"] == AUDIO_URI
    assert all(set(r) == {"id", "spans"} for r in call["input"]["regions"])
    assert out.data["links"] and out.data["speaker_scope"] == "asset"


def test_no_utterances_means_no_model_call(monkeypatch) -> None:
    speakers = [_speaker("SPEAKER_00", "S01", 0, "single_window")]
    segments = [_seg(0, 0.0, 10.0, "only speaker", "SPEAKER_00", "S01", 0)]
    s3 = FakeS3({TRANSCRIPT_URI: _stitched(speakers, segments, "asset")})
    models = FakeModels({})
    out = _run(
        _self_embed_ctx(s3, models, config={"audioUri": None}),
        NodeInput(data={"transcript_uri": TRANSCRIPT_URI, "voiceprint_utterances": []}),
    )
    assert models.invocations == []
    assert out.data["links"] == [] and out.data["speaker_scope"] == "asset"


def test_failed_embedding_job_is_a_contract_error(monkeypatch) -> None:
    monkeypatch.setattr("embed_client.time.sleep", lambda _s: None)
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    keys = [(1, "S02")]
    models = FakeModels({u["id"]: _unit(1.0) for u in _utterances(keys)}, statuses=("failed",))
    with pytest.raises(NodeContractError, match="ended failed"):
        _run(
            _self_embed_ctx(s3, models),
            NodeInput(
                data={"transcript_uri": TRANSCRIPT_URI, "voiceprint_utterances": _utterances(keys)}
            ),
        )


def test_missing_audio_uri_with_utterances_is_a_contract_error(monkeypatch) -> None:
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    with pytest.raises(NodeContractError, match="audioUri is required"):
        _run(
            _self_embed_ctx(s3, FakeModels({}), config={"audioUri": ""}),
            NodeInput(
                data={
                    "transcript_uri": TRANSCRIPT_URI,
                    "voiceprint_utterances": _utterances([(1, "S02")]),
                }
            ),
        )


# ---------------------------------------------------------------------------
# Input guards
# ---------------------------------------------------------------------------


def test_missing_transcript_ref_is_a_contract_error(monkeypatch) -> None:
    s3 = FakeS3({})
    monkeypatch.setattr(h, "read_artifact", lambda client, ref: [])
    with pytest.raises(NodeContractError):
        _run(FakeCtx(s3=s3, config={}), NodeInput(data={}))


def test_invalid_stitched_transcript_is_refused(monkeypatch) -> None:
    bad = _window_partial_doc()
    # Semantic-invalid: diarization off but speakers/speaker_ids present.
    bad["capabilities"]["diarization"] = False
    s3 = FakeS3({TRANSCRIPT_URI: bad})
    monkeypatch.setattr(h, "read_artifact", lambda client, ref: [])
    with pytest.raises(NodeContractError):
        _run(
            FakeCtx(s3=s3, config={"transcriptRef": TRANSCRIPT_URI}),
            NodeInput(data={"transcript_uri": TRANSCRIPT_URI}),
        )


# ---------------------------------------------------------------------------
# Vendored contract validator matches the source of truth
# ---------------------------------------------------------------------------


def test_vendored_contract_matches_the_source_of_truth() -> None:
    node_copy = Path(h.__file__).resolve().parent / "speech_transcript_contract.py"
    source = (
        Path(h.__file__).resolve().parents[5] / "contracts" / "speech-transcript" / "validate.py"
    )
    assert node_copy.read_text(encoding="utf-8") == source.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Regressions: window guard, unlinked-to-unlinked, final link labels
# ---------------------------------------------------------------------------


def test_never_joins_a_global_that_already_speaks_in_the_same_window(monkeypatch) -> None:
    # SPEAKER_00 spans windows 0 and 1 (overlap-linked). SPEAKER_01 is a DIFFERENT native
    # of window 1 that is unlinked. Even with an identical voiceprint it must not join
    # SPEAKER_00: MOSS labelled them as two people inside window 1.
    speakers = [
        _speaker("SPEAKER_00", "S01", 0, "overlap"),
        _speaker("SPEAKER_01", "S02", 1, "none"),
    ]
    segments = [
        _seg(0, 1.0, 40.0, "host", "SPEAKER_00", "S01", 0),
        _seg(1, 130.0, 170.0, "host again", "SPEAKER_00", "S01", 1),
        _seg(2, 200.0, 240.0, "someone else", "SPEAKER_01", "S02", 1),
    ]
    s3 = FakeS3({TRANSCRIPT_URI: _stitched(speakers, segments, "window_partial")})
    emb = _embeddings({(0, "S01"): 2.0, (1, "S01"): 2.0, (1, "S02"): 2.0})
    out = _run_with(monkeypatch, s3, emb, config={"similarityThreshold": 0.5})
    assert out.data["links"] == []
    assert out.data["speaker_count"] == 2


def test_two_unlinked_speakers_of_different_windows_are_joined(monkeypatch) -> None:
    speakers = [
        _speaker("SPEAKER_00", "S01", 0, "overlap"),
        _speaker("SPEAKER_01", "S02", 1, "none"),
        _speaker("SPEAKER_02", "S02", 2, "none"),
    ]
    segments = [
        _seg(0, 1.0, 40.0, "host", "SPEAKER_00", "S01", 0),
        _seg(1, 130.0, 170.0, "guest first visit", "SPEAKER_01", "S02", 1),
        _seg(2, 330.0, 370.0, "guest returns", "SPEAKER_02", "S02", 2),
    ]
    s3 = FakeS3({TRANSCRIPT_URI: _stitched(speakers, segments, "window_partial")})
    emb = _embeddings({(0, "S01"): 1.0, (1, "S02"): 5.0, (2, "S02"): 5.0})
    out = _run_with(monkeypatch, s3, emb, config={"similarityThreshold": 0.9})
    assert out.data["speaker_count"] == 2
    assert out.data["speaker_scope"] == "asset"
    doc = next(iter(s3.writes.values()))
    contract.assert_valid(doc)
    assert {s["link_method"] for s in doc["speakers"]} == {"overlap", "voiceprint"}


def test_links_name_the_final_speaker_ids(monkeypatch) -> None:
    s3 = FakeS3({TRANSCRIPT_URI: _window_partial_doc()})
    emb = _embeddings({(0, "S01"): 1.0, (0, "S02"): 3.0, (1, "S01"): 1.0, (1, "S02"): 3.0})
    out = _run_with(monkeypatch, s3, emb)
    doc = next(iter(s3.writes.values()))
    final = {
        (seg["window_index"], seg["native_speaker"]): seg["speaker_id"] for seg in doc["segments"]
    }
    for link in out.data["links"]:
        assert link["speaker_id"] == final[(link["window_index"], link["native_speaker"])]


def test_more_utterances_than_one_request_allows_are_batched() -> None:
    import embed_client

    utterances = [
        {"id": f"1:S02:{n}", "start": float(n * 5), "end": float(n * 5 + 3)} for n in range(450)
    ]
    models = FakeModels({u["id"]: _unit(1.0) for u in utterances}, statuses=("succeeded",))
    rows, skipped = embed_client.embed_utterances(
        models,
        utterances,
        audio_uri=AUDIO_URI,
        min_seconds=0.75,
        max_wait_seconds=10,
        poll_interval_seconds=1,
        sleep=lambda _s: None,
    )
    assert [len(c["input"]["regions"]) for c in models.invocations] == [200, 200, 50]
    assert len(rows) == 450 and skipped == []
