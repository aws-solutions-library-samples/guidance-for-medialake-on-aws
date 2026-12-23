"""Tests for align-window-plan.

The plan decides how much audio one alignment job covers, and that is what has to stay under
the ~840 s worker ceiling. So these pin the batch extent, the 500-span cap, the whole-buffer
path for short audio, and the refusal of a batch budget past what a worker can finish.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import (
    MAX_BATCH_SECONDS,
    MAX_SINGLE_PASS_SECONDS,
    group_spans,
    handler,
    transcript_digest,
)
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContractError, NodeInput

_run = handler.__wrapped__
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)


def _cue(start: float, end: float, text: str) -> dict[str, Any]:
    """One segment-plane row in the shape `transcribe-speech` emits."""
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1.0},
            "duration": {"value": end - start, "rate": 1.0},
        },
        "payload": {"label": text},
    }


def _programme(seconds: float, every: float = 10.0) -> dict[str, Any]:
    cues = [_cue(i * every, i * every + 8.0, f"word{i}") for i in range(int(seconds // every))]
    return {
        "text": " ".join(c["payload"]["label"] for c in cues),
        "segments": cues,
        "duration_seconds": seconds,
    }


def _plan(data: dict[str, Any], **config: Any):
    return _run(FakeCtx(config=config), NodeInput(data=data)).data


class TestBatching:
    def test_a_long_programme_plans_into_bounded_batches(self) -> None:
        out = _plan(_programme(6418.0), batchSeconds=1200)

        assert out["item_count"] == 6
        assert len(out["items"]) == 6
        for item in out["items"]:
            assert item["end"] - item["start"] <= 1200
            assert len(item["spans"]) <= 500
            assert item["transcript"] == " ".join(s["transcript"] for s in item["spans"])
        assert [item["index"] for item in out["items"]] == list(range(6))
        assert out["span_count"] == sum(len(item["spans"]) for item in out["items"])
        assert out["batch_seconds"] == 1200

    def test_batches_are_in_time_order_and_do_not_overlap(self) -> None:
        items = _plan(_programme(6418.0))["items"]
        for before, after in zip(items, items[1:], strict=False):
            assert before["end"] <= after["start"]

    def test_the_default_budget_is_1200(self) -> None:
        assert _plan(_programme(6418.0))["batch_seconds"] == 1200

    def test_a_batch_never_holds_more_than_500_spans(self) -> None:
        spans = [{"start": float(i), "end": i + 0.5, "transcript": f"w{i}"} for i in range(1200)]
        items = group_spans(spans, batch_seconds=MAX_BATCH_SECONDS)
        assert [len(item["spans"]) for item in items] == [500, 500, 200]

    def test_the_output_matches_the_declared_schema(self) -> None:
        assert_output_matches_manifest(_plan(_programme(600.0)), _MANIFEST, handle="items")

    def test_the_whole_transcript_digest_is_reported(self) -> None:
        data = _programme(600.0)
        assert _plan(data)["transcript_sha256"] == transcript_digest(data["text"])


class TestWholeBuffer:
    def test_short_audio_is_one_item_with_no_spans(self) -> None:
        out = _plan({"text": "hello there", "segments": [], "duration_seconds": 100.0})

        assert out["items"] == [
            {"index": 0, "start": 0.0, "end": 100.0, "spans": None, "transcript": "hello there"}
        ]
        assert out["span_count"] == 0

    def test_exactly_one_pass_stays_whole_buffer(self) -> None:
        out = _plan({"text": "x", "segments": [], "duration_seconds": MAX_SINGLE_PASS_SECONDS})
        assert out["items"][0]["spans"] is None


class TestRefusals:
    def test_a_batch_past_the_worker_ceiling_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="840"):
            _plan(_programme(600.0), batchSeconds=3001)

    def test_a_batch_below_one_pass_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="minimum"):
            _plan(_programme(600.0), batchSeconds=60)

    def test_a_missing_transcript_is_refused(self) -> None:
        """No string at the path is a broken wire, not silence."""
        with pytest.raises(NodeContractError, match="no transcript"):
            _plan({"duration_seconds": 600.0})
        with pytest.raises(NodeContractError, match="no transcript"):
            _plan({"text": None, "duration_seconds": 600.0})


class TestNoSpeech:
    """Transcription ran and heard nothing: normal input, an empty plan, a note."""

    def test_an_empty_transcript_is_an_empty_plan_that_says_why(self) -> None:
        out = _plan({"text": "", "duration_seconds": 600.0})
        assert out["items"] == [] and out["item_count"] == 0
        assert out["no_speech"] is True
        assert "no speech" in out["note"]

    def test_a_blank_transcript_is_no_speech_too(self) -> None:
        assert _plan({"text": "  \n ", "segments": [], "duration_seconds": 600.0})["no_speech"]

    def test_the_empty_plan_matches_the_declared_schema(self) -> None:
        out = _plan({"text": "", "duration_seconds": 600.0})
        assert_output_matches_manifest(out, _MANIFEST, handle="items")

    def test_a_transcript_is_not_no_speech(self) -> None:
        out = _plan(_programme(600.0))
        assert out["no_speech"] is False and out["note"] is None

    def test_long_audio_without_cues_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="could not be read"):
            _plan({"text": "words", "segments": [], "duration_seconds": 600.0})

    def test_an_oversized_cue_is_left_out_and_counted(self) -> None:
        data = _programme(600.0)
        data["segments"].append(_cue(700.0, 830.0, "long monologue"))
        data["duration_seconds"] = 900.0
        out = _plan(data)
        assert out["oversized_cues_skipped"] == 1
        assert all(
            "long monologue" not in span["transcript"]
            for item in out["items"]
            for span in item["spans"]
        )
