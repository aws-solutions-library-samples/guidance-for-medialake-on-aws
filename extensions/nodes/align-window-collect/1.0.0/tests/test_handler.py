"""The alignment collect node's contract: walk the manifest, fetch each batch, emit one list.

Nothing here waits. Every iteration was resumed by its completion event before this runs, so a
job that is not ``succeeded`` is a fault, and a missing batch fails rather than leaving a
hole in the word list.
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
from node_middleware.artifact_io import read_artifact, write_artifact

_run = h.handler.__wrapped__
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

MANIFEST = "s3://data/executions/t/p/e/maps/mr-1/manifest.json"
AUDIO = "s3://derived/asset/asr.wav"


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class FakeS3Client:
    """Stores the real artifact bytes, so `read_artifact` verifies for real."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _Bytes(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        return {}


class FakeS3:
    def __init__(self, documents: dict[str, Any]):
        self.documents = documents
        self.client = FakeS3Client()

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
    node_id: str = "align-window-collect"
    version: str = "1.0.1"
    data_bucket: str = "data"
    tenant_id: str = "t-1"
    node_run_id: str = "nr-1"


def _words(base: float, *tokens: str) -> list[dict[str, Any]]:
    return [
        {"word": t, "start": base + i * 0.5, "end": base + i * 0.5 + 0.4}
        for i, t in enumerate(tokens)
    ]


def _fixture(batches: list[tuple[int, str, list[dict[str, Any]]]], *, status: str = "succeeded"):
    docs: dict[str, Any] = {}
    jobs: dict[str, dict[str, Any]] = {}
    chunks = []
    for index, job_id, words in batches:
        uri = f"s3://data/maps/mr-1/chunks/{index}/output.json"
        docs[uri] = {
            "data": {
                "event_source": "media-lake.models",
                "job_id": job_id,
                "index": index,
                "metadata": {"model": "wav2vec2-align-en-onnx", "audio_uri": AUDIO},
            },
            "callback": {"status": "completed"},
        }
        jobs[job_id] = {
            "status": status,
            "result": {"words": words, "audioDurationSec": 3600.0, "frameDurationSec": 0.02},
        }
        chunks.append({"index": index, "output_uri": uri})
    docs[MANIFEST] = {"chunks": list(reversed(chunks))}  # out of order on purpose
    return FakeS3(docs), FakeModels(jobs)


def _three() -> list[tuple[int, str, list[dict[str, Any]]]]:
    return [
        (0, "job-a", _words(0.0, "one", "two")),
        (1, "job-b", _words(1200.0, "three", "four")),
        (2, "job-c", _words(2400.0, "five")),
    ]


def _collect(s3: FakeS3, models: FakeModels, **config: Any):
    return _run(
        FakeCtx(s3=s3, models=models, config=config),
        NodeInput(data={"manifest_uri": MANIFEST, "map_run_id": "mr-1", "chunk_count": 3}),
    )


class TestCollect:
    def test_concatenates_every_batch_in_chunk_order(self) -> None:
        s3, models = _fixture(_three())
        out = _collect(s3, models)

        assert models.fetched == ["job-a", "job-b", "job-c"]
        words = list(read_artifact(s3.client, out.data["words_artifact"]))
        assert [w["word"] for w in words] == ["one", "two", "three", "four", "five"]
        starts = [w["start"] for w in words]
        assert starts == sorted(starts)
        assert out.data["word_count"] == 5
        assert out.data["job_ids"] == ["job-a", "job-b", "job-c"]
        assert out.data["window_count"] == 3

    def test_the_output_has_align_words_keys(self) -> None:
        s3, models = _fixture(_three())
        out = _collect(s3, models)

        assert {
            "words_artifact",
            "output",
            "word_count",
            "asr_probability_coverage",
            "asr_probability_matches",
        } <= set(out.data)
        assert set(out.data["output"]) == {
            "words_artifact",
            "word_count",
            "audio_uri",
            "audio_duration_sec",
            "frame_duration_sec",
            "job_id",
            "model_id",
            "asr_probability_coverage",
            "asr_probability_matches",
            "asr_probability_unavailable",
        }
        assert out.data["output"]["job_id"] == "job-a"
        assert out.data["output"]["audio_uri"] == AUDIO
        assert out.data["output"]["model_id"] == "wav2vec2-align-en-onnx"
        assert_output_matches_manifest(out.data, _MANIFEST, handle="words")

    def test_a_job_that_did_not_succeed_fails_the_node(self) -> None:
        s3, models = _fixture(_three(), status="failed")
        with pytest.raises(NodeContractError, match="not 'succeeded'"):
            _collect(s3, models)

    def test_a_missing_output_document_fails_the_node(self) -> None:
        s3, models = _fixture(_three())
        del s3.documents["s3://data/maps/mr-1/chunks/1/output.json"]
        with pytest.raises(NodeContractError, match="unreadable"):
            _collect(s3, models)

    def test_a_missing_manifest_names_the_wiring(self) -> None:
        with pytest.raises(NodeContractError, match="manifest_uri"):
            h.resolve_manifest_uri({"words": []})


class TestEmpty:
    def test_an_empty_map_fails_when_fail_on_empty(self) -> None:
        with pytest.raises(NodeContractError, match="no aligned words"):
            _run(
                FakeCtx(s3=FakeS3({}), models=FakeModels({})),
                NodeInput(data={"empty": True}),
            )

    def test_an_empty_map_is_an_empty_word_list_otherwise(self) -> None:
        out = _run(
            FakeCtx(s3=FakeS3({}), models=FakeModels({}), config={"failOnEmpty": False}),
            NodeInput(data={"empty": True}),
        )
        assert out.data["words_artifact"] is None
        assert out.data["word_count"] == 0
        assert out.data["window_count"] == 0


class TestAsrJoin:
    def test_whisper_probabilities_join_across_batches(self) -> None:
        s3, models = _fixture(_three())
        asr = [{"word": w, "probability": 0.8} for w in ("one", "two", "three", "four", "five")]
        artifact = write_artifact(
            s3.client,
            bucket="data",
            tenant_id="t-1",
            run_id="asr",
            stage="asr-words",
            items=asr,
            producer={"node_id": "transcribe-speech"},
        ).to_payload()
        out = _collect(s3, models, asrWordsArtifact=artifact)
        assert out.data["asr_probability_matches"] == 5
        assert out.data["asr_probability_coverage"] == 1.0

    def test_an_unresolved_reference_is_refused(self) -> None:
        s3, models = _fixture(_three())
        with pytest.raises(NodeContractError, match="did not resolve"):
            _collect(s3, models, asrWordsArtifact="{{nodes.transcribe.output.missing}}")

    def test_sparse_coverage_on_a_real_transcript_is_refused_by_default(self) -> None:
        s3, models = _fixture(_programme_batches())
        artifact = write_artifact(
            s3.client,
            bucket="data",
            tenant_id="t-1",
            run_id="asr",
            stage="asr-words",
            items=[{"word": "zzz", "probability": 0.8}],
            producer={"node_id": "transcribe-speech"},
        ).to_payload()
        with pytest.raises(NodeContractError, match="below the required"):
            _collect(s3, models, asrWordsArtifact=artifact)


def _programme_batches(words: int = 120) -> list[tuple[int, str, list[dict[str, Any]]]]:
    """One batch of ``words`` distinct words: a real transcript, past the
    too-little-speech floor."""
    return [(0, "job-a", _words(0.0, *(f"word{i}" for i in range(words))))]


def _asr(s3: FakeS3, items: list[dict[str, Any]]) -> dict[str, Any]:
    return write_artifact(
        s3.client,
        bucket="data",
        tenant_id="t-1",
        run_id="asr",
        stage="asr-words",
        items=items,
        producer={"node_id": "transcribe-speech"},
    ).to_payload()


class TestTooLittleSpeech:
    """A few words over music or effects: the join fails because there is next to nothing
    to join. The run ends empty and says why; a real transcript keeps the gate."""

    def test_a_few_unjoinable_words_are_an_empty_result_that_says_why(self) -> None:
        s3, models = _fixture(_three())
        out = _collect(s3, models, asrWordsArtifact=_asr(s3, [{"word": "zzz", "probability": 0.8}]))
        assert out.data["no_speech"] is True
        assert "Too little speech" in out.data["note"]
        assert out.data["words_artifact"] is None and out.data["word_count"] == 0
        assert out.data["output"]["words_artifact"] is None
        assert_output_matches_manifest(out.data, _MANIFEST, handle="words")

    def test_the_cutoff_is_100_joinable_words(self) -> None:
        """99 joinable words with a missed floor end empty; 100 still fail the gate."""
        miss = [{"word": "zzz", "probability": 0.8}]
        s3, models = _fixture(_programme_batches(99))
        assert _collect(s3, models, asrWordsArtifact=_asr(s3, miss)).data["no_speech"] is True
        s3, models = _fixture(_programme_batches(100))
        with pytest.raises(NodeContractError, match="below the required"):
            _collect(s3, models, asrWordsArtifact=_asr(s3, miss))

    def test_the_floor_is_configurable(self) -> None:
        s3, models = _fixture(_three())
        with pytest.raises(NodeContractError, match="below the required"):
            _collect(
                s3,
                models,
                asrWordsArtifact=_asr(s3, [{"word": "zzz", "probability": 0.8}]),
                tooLittleSpeechWords=0,
            )

    def test_a_bad_floor_is_refused(self) -> None:
        s3, models = _fixture(_three())
        with pytest.raises(NodeContractError, match="tooLittleSpeechWords"):
            _collect(s3, models, tooLittleSpeechWords="many")

    def test_full_coverage_is_not_no_speech(self) -> None:
        s3, models = _fixture(_three())
        asr = [{"word": w, "probability": 0.8} for w in ("one", "two", "three", "four", "five")]
        out = _collect(s3, models, asrWordsArtifact=_asr(s3, asr))
        assert out.data["no_speech"] is False and out.data["note"] is None


class TestUnmeasuredWords:
    """Words the decoder produced no score for (an empty word alignment)."""

    def _artifact(self, s3: FakeS3, items: list[dict[str, Any]]) -> dict[str, Any]:
        return write_artifact(
            s3.client,
            bucket="data",
            tenant_id="t-1",
            run_id="asr",
            stage="asr-words",
            items=items,
            producer={"node_id": "transcribe-speech"},
        ).to_payload()

    def test_they_are_left_out_of_coverage_instead_of_refusing_the_transcript(self) -> None:
        s3, models = _fixture(_three())
        asr = [{"word": w, "probability": 0.8} for w in ("one", "two", "three")] + [
            {"word": w, "unmeasured": True} for w in ("four", "five")
        ]
        out = _collect(s3, models, asrWordsArtifact=self._artifact(s3, asr))
        # 3 of 5 scored would be 60% and refused; 3 of the 3 the decoder scored is 100%.
        assert out.data["asr_probability_coverage"] == 1.0
        assert out.data["asr_probability_matches"] == 3
        assert out.data["asr_probability_unavailable"] == 2

    def test_they_get_no_probability(self) -> None:
        from node_middleware.artifact_io import read_artifact

        s3, models = _fixture(_three())
        asr = [{"word": w, "probability": 0.8} for w in ("one", "two", "three", "four")] + [
            {"word": "five", "unmeasured": True}
        ]
        out = _collect(s3, models, asrWordsArtifact=self._artifact(s3, asr))
        words = list(read_artifact(s3.client, out.data["words_artifact"]))
        assert "probability" not in words[-1] and words[0]["probability"] == 0.8

    def test_a_lost_join_is_still_refused(self) -> None:
        s3, models = _fixture(_programme_batches())
        asr = [{"word": "zzz", "probability": 0.8}, {"word": "word119", "unmeasured": True}]
        with pytest.raises(NodeContractError, match="below the required"):
            _collect(s3, models, asrWordsArtifact=self._artifact(s3, asr))
