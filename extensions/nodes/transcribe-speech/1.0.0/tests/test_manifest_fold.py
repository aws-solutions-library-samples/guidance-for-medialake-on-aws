"""Folding a ``map-items`` manifest into one transcript.

The third input shape, and the only one with no length ceiling: ``map-items`` fans
``transcribe-window`` out one window per iteration, so each window's decode gets its OWN
Lambda and its own timeout instead of N windows sharing one 870 s budget.

``map-items``' own ``concat`` reduce cannot do this — it reads ``results``/``items`` off the
chunk output ENVELOPE while the middleware writes ``{data, source_instance_id, source_handle,
artifacts}``, so it combines nothing. Folding the manifest is the idiom that works, and the one
``identity-apply``, ``separation-collect`` and ``face-track`` already use.

What these tests are really protecting is ORDER and HOLES: a fold that reorders cues produces
a transcript that reads as nonsense while every count looks right, and a fold that quietly
drops a failed window produces a transcript missing a minute of speech that is
indistinguishable from a complete one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__


def _otio(start: float, end: float, text: str) -> dict[str, Any]:
    """A cue in the shape ``extensions/images/onnx-asr`` emits."""
    return {
        "timeRange": {
            "startTime": {"value": round(start, 6), "rate": 1},
            "duration": {"value": round(end - start, 6), "rate": 1},
        },
        "text": text,
        "speaker": None,
        "confidence": 0.9,
    }


class FakeS3:
    """Serves a map manifest and its chunk output documents from a dict."""

    def __init__(self, documents: dict[str, Any]) -> None:
        self.documents = documents
        self.reads: list[str] = []

    def get_json(self, uri: str) -> Any:
        self.reads.append(uri)
        if uri not in self.documents:
            raise KeyError(f"no such object: {uri}")
        return self.documents[uri]


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    s3: Any = None
    models: Any = None
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "transcribe-speech"
    instance_id: str = "n_transcribe"
    version: str = "1.0.1"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


MANIFEST_URI = "s3://bucket/map-runs/mr-1/manifest.json"


def _chunk_doc(*cues: dict[str, Any], language: str = "en", confidence: float = 0.9999):
    return {
        "data": {
            "asr_output": {
                "segments": list(cues),
                "language": language,
                "languageConfidence": confidence,
            }
        },
        "source_instance_id": "n_transcribe_windows",
        "source_handle": "",
        "artifacts": {},
    }


def _three_window_run() -> FakeS3:
    """Three windows at 0, 400 and 800 seconds, as a Map would leave them."""
    return FakeS3(
        {
            MANIFEST_URI: {
                "map_run_id": "mr-1",
                "item_count": 3,
                "chunks": [
                    {"index": 0, "output_uri": "s3://bucket/c0.json"},
                    {"index": 1, "output_uri": "s3://bucket/c1.json"},
                    {"index": 2, "output_uri": "s3://bucket/c2.json"},
                ],
            },
            "s3://bucket/c0.json": _chunk_doc(_otio(1.0, 3.0, "window zero")),
            "s3://bucket/c1.json": _chunk_doc(_otio(401.0, 403.0, "window one")),
            "s3://bucket/c2.json": _chunk_doc(_otio(801.0, 803.0, "window two")),
        }
    )


def _map_output(**extra: Any) -> dict[str, Any]:
    """map-items' finalize output, which is this node's primary input on that path."""
    return {
        "empty": False,
        "outcome": "complete",
        "item_count": 3,
        "chunk_count": 3,
        "failed_chunk_count": 0,
        "manifest_uri": MANIFEST_URI,
        "reduce_strategy": "manifest",
        **extra,
    }


class TestTheFold:
    def test_every_window_reaches_the_transcript(self) -> None:
        s3 = _three_window_run()
        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3), NodeInput(data=_map_output())
        )

        assert out.data["folded_window_count"] == 3
        assert out.data["failed_window_count"] == 0
        assert out.data["segment_count"] == 3
        for expected in ("window zero", "window one", "window two"):
            assert expected in out.data["text"]

    def test_the_transcript_reads_in_asset_time_order(self) -> None:
        """The assertion that fails if an offset is ever reintroduced.

        The cues come back absolute from every window. With a per-window offset a later
        window's cues would land near zero and the text would interleave.
        """
        s3 = _three_window_run()
        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3), NodeInput(data=_map_output())
        )

        text = out.data["text"]
        positions = [text.index(w) for w in ("window zero", "window one", "window two")]
        assert positions == sorted(positions), f"windows out of order: {text}"

    def test_chunks_are_folded_in_index_order_even_if_the_manifest_is_not(self) -> None:
        s3 = _three_window_run()
        s3.documents[MANIFEST_URI]["chunks"].reverse()

        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3), NodeInput(data=_map_output())
        )

        text = out.data["text"]
        assert text.index("window zero") < text.index("window two")

    def test_cues_are_sorted_by_their_own_start_not_just_by_chunk(self) -> None:
        """Padded windows are left overlapping on purpose, so a later window's first cue
        can legitimately precede an earlier window's last."""
        s3 = FakeS3(
            {
                MANIFEST_URI: {
                    "chunks": [
                        {"index": 0, "output_uri": "s3://bucket/c0.json"},
                        {"index": 1, "output_uri": "s3://bucket/c1.json"},
                    ]
                },
                "s3://bucket/c0.json": _chunk_doc(
                    _otio(10.0, 12.0, "early"), _otio(105.0, 107.0, "late in window zero")
                ),
                "s3://bucket/c1.json": _chunk_doc(_otio(100.0, 102.0, "overlapping start")),
            }
        )

        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3),
            NodeInput(data=_map_output(chunk_count=2, item_count=2)),
        )

        text = out.data["text"]
        assert text.index("overlapping start") < text.index("late in window zero")

    def test_the_language_confidence_reported_is_the_lowest(self) -> None:
        """A mean would let one confident window mask a doubtful one."""
        s3 = _three_window_run()
        s3.documents["s3://bucket/c1.json"] = _chunk_doc(
            _otio(401.0, 403.0, "window one"), confidence=0.42
        )

        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3), NodeInput(data=_map_output())
        )

        assert out.data["language_confidence"] == 0.42


class TestAHoleIsNeverSilent:
    def test_a_chunk_with_no_output_is_counted_not_dropped(self) -> None:
        """Under `failure_policy.mode: tolerate` map-items continues past a failed window.

        That window is a minute of missing speech, and the text alone cannot show it — so it
        has to be a number in the output.
        """
        s3 = _three_window_run()
        del s3.documents["s3://bucket/c1.json"]

        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3),
            NodeInput(data=_map_output(failed_chunk_count=1, outcome="partial_success")),
        )

        assert out.data["folded_window_count"] == 2
        assert out.data["failed_window_count"] == 1
        assert "window one" not in out.data["text"]
        assert "window zero" in out.data["text"] and "window two" in out.data["text"]

    def test_the_finalize_count_wins_when_it_is_higher(self) -> None:
        """map-items already established the failure; the probe is only corroboration."""
        s3 = _three_window_run()

        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3),
            NodeInput(data=_map_output(failed_chunk_count=2)),
        )

        assert out.data["failed_window_count"] == 2

    def test_a_chunk_naming_no_output_document_raises(self) -> None:
        """Distinct from a failed chunk: this is a malformed manifest, not a lost window."""
        s3 = _three_window_run()
        s3.documents[MANIFEST_URI]["chunks"][1]["output_uri"] = ""

        with pytest.raises(NodeContractError, match="names no output document"):
            _run(FakeCtx(config={}, s3=s3), NodeInput(data=_map_output()))

    def test_a_chunk_output_without_an_asr_output_block_names_the_wiring_mistake(self) -> None:
        s3 = _three_window_run()
        s3.documents["s3://bucket/c1.json"] = {
            "data": {"entities": []},
            "source_instance_id": "n_other",
        }

        with pytest.raises(NodeContractError, match="must be transcribe-window"):
            _run(FakeCtx(config={}, s3=s3), NodeInput(data=_map_output()))

    def test_a_chunk_output_with_no_data_envelope_raises(self) -> None:
        s3 = _three_window_run()
        s3.documents["s3://bucket/c1.json"] = {"segments": []}

        with pytest.raises(NodeContractError, match="no 'data' envelope"):
            _run(FakeCtx(config={}, s3=s3), NodeInput(data=_map_output()))

    def test_a_manifest_with_no_chunks_is_a_broken_wire_not_a_silent_asset(self) -> None:
        """The distinction matters: a genuinely silent asset reports `empty: true` instead."""
        s3 = FakeS3({MANIFEST_URI: {"chunks": []}})

        with pytest.raises(NodeContractError, match="broken wire"):
            _run(FakeCtx(config={}, s3=s3), NodeInput(data=_map_output(chunk_count=0)))


class TestAZeroItemMapIsNotAnError:
    def test_empty_true_is_the_no_speech_answer(self) -> None:
        """The planner emits no windows for an asset with no speech regions.

        It must not fall through to the fold, which would raise on a chunk-less manifest.
        """
        s3 = FakeS3({})

        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3),
            NodeInput(data={"empty": True, "manifest_uri": MANIFEST_URI, "item_count": 0}),
        )

        assert out.data["skipped"] is True
        assert out.data["skipped_reason"] == "no_windows_planned"
        assert out.data["segment_count"] == 0
        assert s3.reads == [], "must not read a manifest for a run that had no items"


class TestTheOtherTwoShapesStillWork:
    def test_a_single_job_id_is_unaffected(self) -> None:
        """The whole-asset path must not be reachable by accident from the new branch."""
        with pytest.raises(NodeContractError, match="no job_id in the upstream output"):
            _run(FakeCtx(config={}, s3=FakeS3({})), NodeInput(data={"region_count": 2}))

    def test_an_inline_asr_output_takes_precedence_over_a_manifest(self) -> None:
        """transcribe-window handling every window itself emits `asr_output` and no
        manifest; if both ever appeared, the already-merged block is the more specific fact
        and must not trigger a second fold."""
        s3 = _three_window_run()
        out = _run(
            FakeCtx(config={"durationSeconds": 1215.7}, s3=s3),
            NodeInput(
                data={
                    **_map_output(),
                    "asr_output": {
                        "segments": [_otio(5.0, 6.0, "already merged")],
                        "language": "en",
                        "languageConfidence": 0.99,
                    },
                }
            ),
        )

        assert out.data["text"] == "already merged"
        assert out.data["folded_window_count"] == 0
        assert s3.reads == []


class TestTheRegionCountIsTruthfulOnTheMapPath:
    """`region_count` cannot come from config here, and 0 is a quietly-wrong metric.

    map-items' output has no region count and a template reference cannot add up N chunks.
    Reporting 0 for a fanned-out asset is the same class of fault as the lyrics collect
    reporting `region_count: 0` on every diarization run — a number that looks like an answer.
    """

    def _run_with_regions(self, counts: list[int], **extra: Any) -> Any:
        chunks = []
        documents: dict[str, Any] = {}
        for index, count in enumerate(counts):
            uri = f"s3://bucket/r{index}.json"
            chunks.append({"index": index, "output_uri": uri})
            doc = _chunk_doc(_otio(index * 100.0 + 1.0, index * 100.0 + 2.0, f"w{index}"))
            doc["data"]["region_count"] = count
            documents[uri] = doc
        documents[MANIFEST_URI] = {"chunks": chunks}
        s3 = FakeS3(documents)
        return _run(
            FakeCtx(config={"durationSeconds": 1215.7, **extra}, s3=s3),
            NodeInput(data=_map_output(chunk_count=len(counts), item_count=len(counts))),
        )

    def test_it_sums_every_windows_regions(self) -> None:
        out = self._run_with_regions([7, 5, 7, 8])
        assert out.data["region_count"] == 27

    def test_an_explicit_config_reference_still_wins(self) -> None:
        """An author who wires regionCount deliberately is not overridden by the sum."""
        out = self._run_with_regions([7, 5], regionCount=99)
        assert out.data["region_count"] == 99

    def test_a_chunk_without_a_region_count_does_not_break_the_sum(self) -> None:
        chunks = [
            {"index": 0, "output_uri": "s3://bucket/a.json"},
            {"index": 1, "output_uri": "s3://bucket/b.json"},
        ]
        a = _chunk_doc(_otio(1.0, 2.0, "a"))
        a["data"]["region_count"] = 4
        b = _chunk_doc(_otio(50.0, 51.0, "b"))  # no region_count at all
        s3 = FakeS3(
            {MANIFEST_URI: {"chunks": chunks}, "s3://bucket/a.json": a, "s3://bucket/b.json": b}
        )

        out = _run(
            FakeCtx(config={"durationSeconds": 100.0}, s3=s3),
            NodeInput(data=_map_output(chunk_count=2, item_count=2)),
        )

        assert out.data["region_count"] == 4
        assert out.data["segment_count"] == 2
