"""The collect node's contract, and the two parity gaps it closes.

Both gaps existed because the diarization pipeline borrowed ``lyrics-collect``: the language
confidence was reported as 0.0 rather than unknown, and cues the model split across a breath
were never merged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__


def _cue(start: float, end: float, text: str) -> dict[str, Any]:
    """A RAW model segment, as `build_result` emits it: camelCase range and a flat `text`.

    Distinct from what this node returns, which is the segment-plane shape with the line under
    `payload.label`. Building the fixture in the output shape instead makes `clamp_segments`
    drop every row for having no text, and the node then looks like it transcribed nothing.
    """
    return {
        "timeRange": {
            "startTime": {"value": start, "rate": 1.0},
            "duration": {"value": end - start, "rate": 1.0},
        },
        "text": text,
    }


class FakeModels:
    def __init__(self, job: dict[str, Any]) -> None:
        self.job = job

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self.job


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    node_id: str = "transcribe-speech"
    instance_id: str = "n_transcribe"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    models: Any = None


def _job(segments: list[dict[str, Any]], **output: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"language": "en", "segments": segments}
    body.update(output)
    return {"status": "succeeded", "result": {"output": body}}


def _ctx(job: dict[str, Any], **config: Any) -> FakeCtx:
    return FakeCtx(config=config, models=FakeModels(job))


def _data(**extra: Any) -> dict[str, Any]:
    base = {"job_id": "job-1", "language": "en", "translate": False, "model": "m"}
    base.update(extra)
    return base


class TestLanguageConfidenceIsCarriedOrUnknown:
    """m2cv6 reports 0.9999; the native document reported 0.0.

    Not because the model disagreed — because nothing filled the field in and
    `build-diarization-output` defaulted it. A default of 0.0 is a CLAIM, that the language is
    almost certainly wrong, and it was published as fact in a document diffed against m2cv6.
    """

    def test_a_reported_confidence_is_carried_through(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "hello")], languageConfidence=0.9999))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["language_confidence"] == pytest.approx(0.9999)

    def test_an_absent_confidence_is_None_and_not_zero(self):
        """The distinction the bug erased: absent must not look like certainly-not."""
        ctx = _ctx(_job([_cue(1.0, 2.0, "hello")]))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["language_confidence"] is None

    def test_it_is_read_from_the_quality_block_too(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "hi")], quality={"languageProbability": 0.87}))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["language_confidence"] == pytest.approx(0.87)

    def test_an_out_of_range_confidence_is_ignored(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "hi")], languageConfidence=42.0))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["language_confidence"] is None

    def test_a_real_zero_is_still_reported(self):
        """Zero from the MODEL is a measurement and must survive; only the default was wrong."""
        ctx = _ctx(_job([_cue(1.0, 2.0, "hi")], languageConfidence=0.0))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["language_confidence"] == pytest.approx(0.0)

    def test_the_empty_path_reports_unknown_too(self):
        ctx = _ctx(_job([]))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["language_confidence"] is None


class TestCuesClosertThanTheThresholdAreMerged:
    """m2cv6's ``asr_cfg.merge_gap_threshold_sec: 0.2``, which the lyrics node had no reason
    to carry.

    Whisper opens a new cue at any pause it notices, including the breath inside one clause,
    and those fragments otherwise reach the sentence splitter as separate rows — part of why
    the native run emitted 23 sentences where m2cv6 emitted 21 on the same audio.
    """

    def test_a_breath_length_gap_is_joined(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "I'm your host,"), _cue(2.1, 3.0, "Alex Bartholomew")]))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["segment_count"] == 1
        assert out.data["segments"][0]["payload"]["label"] == "I'm your host, Alex Bartholomew"
        assert out.data["merged_count"] == 1

    def test_the_merged_cue_spans_both(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "one"), _cue(2.1, 3.0, "two")]))

        out = _run(ctx, NodeInput(data=_data()))

        rng = out.data["segments"][0]["timeRange"]
        assert rng["start_time"]["value"] == pytest.approx(1.0)
        assert rng["duration"]["value"] == pytest.approx(2.0)

    def test_a_real_pause_is_left_alone(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "one"), _cue(4.0, 5.0, "two")]))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["segment_count"] == 2
        assert out.data["merged_count"] == 0

    def test_the_threshold_is_configurable(self):
        ctx = _ctx(
            _job([_cue(1.0, 2.0, "one"), _cue(2.5, 3.0, "two")]),
            mergeGapThresholdSeconds=1.0,
        )

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["segment_count"] == 1

    def test_zero_disables_merging_rather_than_merging_everything(self):
        """Zero should mean 'do not do this', not 'do it maximally' — abutting cues would all
        collapse under a >= 0 comparison."""
        ctx = _ctx(
            _job([_cue(1.0, 2.0, "one"), _cue(2.0, 3.0, "two")]),
            mergeGapThresholdSeconds=0,
        )

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["segment_count"] == 2

    def test_three_fragments_collapse_into_one(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "a"), _cue(2.1, 3.0, "b"), _cue(3.05, 4.0, "c")]))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["segment_count"] == 1
        assert out.data["segments"][0]["payload"]["label"] == "a b c"
        assert out.data["merged_count"] == 2

    def test_the_text_field_reflects_the_merged_cues(self):
        """`text` is joined from the cues rather than tracked separately, so the two cannot
        disagree about what was said."""
        ctx = _ctx(_job([_cue(1.0, 2.0, "one"), _cue(2.1, 3.0, "two")]))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["text"] == "one two"


class TestTheMergeIsBounded:
    """The merge is TRANSITIVE, and continuous speech offers no pause to stop it.

    Measured on a real broadcast news programme: with no bound the merge chained whole minutes
    into single cues (132 s, 106 s, 88 s). ``align-words-submit`` plans alignment spans by
    grouping cues and cuts ONLY at cue boundaries, so a cue over the alignment image's 120 s
    per-pass ceiling is unsplittable — the run died at the alignment wait with "aligning
    132.0s in one pass exceeds the 120s this function can encode", after twelve minutes of
    successful work and identically on every retry.
    """

    def _gapless(self, count: int, *, seconds: float) -> list[dict[str, Any]]:
        """``count`` cues that each abut the next with a breath-length gap."""
        out = []
        t = 0.0
        for i in range(count):
            out.append(_cue(t, t + seconds, f"w{i}"))
            t += seconds + 0.05
        return out

    def test_continuous_speech_does_not_collapse_into_one_giant_cue(self):
        # 40 x 5 s of gapless speech = 200 s, well past any per-pass ceiling.
        ctx = _ctx(_job(self._gapless(40, seconds=5.0), durationSeconds=250.0))

        out = _run(ctx, NodeInput(data=_data(duration_seconds=250.0)))

        assert out.data["segment_count"] > 1
        longest = max(seg["timeRange"]["duration"]["value"] for seg in out.data["segments"])
        assert longest <= h.DEFAULT_MAX_MERGED_CUE_SECONDS

    def test_no_cue_exceeds_the_cap_that_align_words_can_encode(self):
        ctx = _ctx(_job(self._gapless(60, seconds=4.0), durationSeconds=300.0))

        out = _run(ctx, NodeInput(data=_data(duration_seconds=300.0)))

        for seg in out.data["segments"]:
            assert seg["timeRange"]["duration"]["value"] <= h.DEFAULT_MAX_MERGED_CUE_SECONDS

    def test_the_cap_is_configurable(self):
        ctx = _ctx(
            _job(self._gapless(10, seconds=5.0), durationSeconds=60.0),
            maxMergedCueSeconds=12.0,
        )

        out = _run(ctx, NodeInput(data=_data(duration_seconds=60.0)))

        for seg in out.data["segments"]:
            assert seg["timeRange"]["duration"]["value"] <= 12.0
        assert out.data["segment_count"] > 1

    def test_zero_means_unbounded_so_an_explicit_caller_keeps_the_old_behaviour(self):
        ctx = _ctx(
            _job(self._gapless(40, seconds=5.0), durationSeconds=250.0),
            maxMergedCueSeconds=0,
        )

        out = _run(ctx, NodeInput(data=_data(duration_seconds=250.0)))

        assert out.data["segment_count"] == 1

    def test_the_cap_does_not_break_up_a_short_clause(self):
        """The bound must not change the behaviour it was added around: two fragments of one
        clause still merge."""
        ctx = _ctx(_job([_cue(1.0, 2.0, "I'm your host,"), _cue(2.1, 3.0, "Alex Bartholomew")]))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["segment_count"] == 1
        assert out.data["merged_count"] == 1

    def test_a_single_model_cue_already_over_the_cap_is_left_alone(self):
        """A cue longer than the cap on its own has no boundary to cut at. Merging its
        neighbour in would make it worse; the neighbour is kept separate instead."""
        ctx = _ctx(
            _job(
                [_cue(0.0, 90.0, "a long uninterrupted stretch"), _cue(90.05, 95.0, "then more")],
                durationSeconds=120.0,
            )
        )

        out = _run(ctx, NodeInput(data=_data(duration_seconds=120.0)))

        assert out.data["segment_count"] == 2
        assert out.data["merged_count"] == 0


class TestOverlappingWindowsDoNotProduceImpossibleCues:
    """The windowed fold concatenates per-window cue lists by WINDOW order, and adjacent
    windows overlap — so the list reaching the merge is not in time order.

    Measured on a real broadcast programme: window 21's last cue was ``2188.219 +0.001`` (a
    degenerate 1 ms cue carrying 39 characters, the decoder running out of crop) and window
    22's FIRST cue was ``2187.220 +29.980``, which starts 1.0 s EARLIER. Merging in fold order
    and storing the last cue's end truncated the published range to 15.50 s while accumulating
    890 characters of text. The span planner cuts only at cue boundaries, so that became one
    span, and the aligner refused it outright — "774 frames cannot hold 877 target tokens
    (minimum 889 including the blank)" — failing the whole run after all the ASR work.
    """

    def _measured_seam(self) -> list[dict[str, Any]]:
        """The three cues from the measured failure, in the order the fold produced them."""
        return [
            _cue(2172.719, 2180.619, "A" * 159),
            _cue(2180.619, 2188.219, "B" * 131),
            # window 21's degenerate tail: 39 chars in 1 ms
            _cue(2188.219, 2188.220, "C" * 39),
            # window 22's first cue — starts BEFORE the cue above ends
            _cue(2187.220, 2217.200, "D" * 558),
        ]

    def test_the_published_range_is_not_truncated_by_an_out_of_order_cue(self):
        ctx = _ctx(_job(self._measured_seam(), durationSeconds=2516.0))

        out = _run(ctx, NodeInput(data=_data(duration_seconds=2516.0)))

        for seg in out.data["segments"]:
            chars = len(seg["payload"]["label"])
            seconds = seg["timeRange"]["duration"]["value"]
            # 40 characters per second is already twice the fastest real speech; anything
            # above it is a range that cannot hold its own text.
            assert chars / max(seconds, 1e-6) <= 40.0, (
                f"published a cue of {chars} chars in {seconds:.3f}s — the aligner refuses "
                "a span whose frames cannot hold its tokens, and the run dies"
            )

    def test_the_text_is_all_still_there(self):
        """Fixing the range must not fix it by dropping words."""
        ctx = _ctx(_job(self._measured_seam(), durationSeconds=2516.0))

        out = _run(ctx, NodeInput(data=_data(duration_seconds=2516.0)))

        joined = " ".join(seg["payload"]["label"] for seg in out.data["segments"])
        for marker, count in (("A", 159), ("B", 131), ("C", 39), ("D", 558)):
            assert joined.count(marker) == count

    def test_cues_are_published_in_time_order(self):
        ctx = _ctx(_job(self._measured_seam(), durationSeconds=2516.0))

        out = _run(ctx, NodeInput(data=_data(duration_seconds=2516.0)))

        starts = [seg["timeRange"]["start_time"]["value"] for seg in out.data["segments"]]
        assert starts == sorted(starts)

    def test_a_cue_wholly_inside_the_open_one_does_not_pull_the_end_back(self):
        ctx = _ctx(
            _job(
                [_cue(10.0, 40.0, "long " * 20), _cue(12.0, 13.0, "inside")],
                durationSeconds=60.0,
            )
        )

        out = _run(ctx, NodeInput(data=_data(duration_seconds=60.0)))

        seg = out.data["segments"][0]
        assert seg["timeRange"]["start_time"]["value"] == pytest.approx(10.0)
        assert seg["timeRange"]["duration"]["value"] == pytest.approx(30.0)


class TestTheRegionCountSurvivesTheWait:
    """It was reported as 0 on every diarization run.

    `wait-for-async-job` does not forward the submit node's data, so a count 'carried across
    the wait' never arrives — the borrowed node read a key the wait had dropped. It has to come
    from config, as a template reference to the submit node's output.
    """

    def test_it_is_read_from_config(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "hi")]), regionCount=5)

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["region_count"] == 5

    def test_config_wins_over_the_payload(self):
        ctx = _ctx(_job([_cue(1.0, 2.0, "hi")]), regionCount=5)

        out = _run(ctx, NodeInput(data=_data(region_count=0)))

        assert out.data["region_count"] == 5

    def test_an_unreadable_count_does_not_fail_the_node(self):
        """It is reporting only. Losing the transcript over a bad display value would be the
        wrong trade."""
        ctx = _ctx(_job([_cue(1.0, 2.0, "hi")]), regionCount="many")

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["region_count"] == 0


class TestClampingAndOffsets:
    def test_cue_ends_are_clamped_to_the_media(self):
        ctx = _ctx(_job([_cue(1.0, 99.0, "over")]), durationSeconds=10.0)

        out = _run(ctx, NodeInput(data=_data()))

        rng = out.data["segments"][0]["timeRange"]
        end = rng["start_time"]["value"] + rng["duration"]["value"]
        assert end == pytest.approx(10.0)

    def test_no_region_offset_is_applied(self):
        """The lyrics path rebases by a stem offset. Here the ASR crops per region and returns
        cues in asset time already, so applying one would double it."""
        ctx = _ctx(_job([_cue(30.0, 31.0, "late")]), regionStartMs=5000, durationSeconds=65.0)

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["segments"][0]["timeRange"]["start_time"]["value"] == pytest.approx(30.0)


class TestWhatItRefusesAndWhatItSkips:
    def test_an_upstream_skip_is_not_an_error(self):
        ctx = _ctx(_job([]))

        out = _run(
            ctx,
            NodeInput(data={"skipped": True, "skipped_reason": "no_speech_detected"}),
        )

        assert out.data["skipped"] is True
        assert out.data["skipped_reason"] == "no_speech_detected"

    def test_a_missing_job_id_is_refused_by_name(self):
        ctx = _ctx(_job([]))

        with pytest.raises(NodeContractError, match="no job_id"):
            _run(ctx, NodeInput(data={"language": "en"}))

    def test_an_unsucceeded_job_is_refused(self):
        ctx = FakeCtx(models=FakeModels({"status": "failed", "error": "boom"}))

        with pytest.raises(RuntimeError, match="not 'succeeded'"):
            _run(ctx, NodeInput(data=_data()))

    def test_an_empty_transcript_skips_by_default(self):
        ctx = _ctx(_job([]))

        out = _run(ctx, NodeInput(data=_data()))

        assert out.data["skipped"] is True
        assert out.data["skipped_reason"] == "no_speech_transcribed"

    def test_fail_on_empty_turns_it_into_an_error(self):
        """Worth enabling here in a way it is not for lyrics: the segmenter said there was
        speech, so an empty transcript means the decoder disagreed with the VAD."""
        ctx = _ctx(_job([]), failOnEmpty=True)

        with pytest.raises(RuntimeError, match="no usable cues"):
            _run(ctx, NodeInput(data=_data()))

    def test_the_empty_output_carries_every_success_key(self):
        empty = _run(_ctx(_job([])), NodeInput(data=_data())).data

        full = _run(_ctx(_job([_cue(1.0, 2.0, "hi")])), NodeInput(data=_data())).data

        assert set(full) - set(empty) == {"transcript_summary"}


class TestUnmeasuredAsrWords:
    """A segment the ASR flags as having no decoder scores (an empty word alignment)."""

    def test_its_words_are_written_unmeasured_from_the_text(self) -> None:
        import handler as h

        rows = h.collect_asr_words(
            [
                {
                    "text": "Good evening.",
                    "words": [
                        {"word": "Good", "probability": 0.99},
                        {"word": "evening.", "probability": 0.98},
                    ],
                },
                {"text": "Bram Okafor.", "wordProbabilities": "unavailable"},
            ]
        )
        assert rows == [
            {"word": "Good", "probability": 0.99},
            {"word": "evening.", "probability": 0.98},
            {"word": "Bram", "unmeasured": True},
            {"word": "Okafor.", "unmeasured": True},
        ]

    def test_a_segment_without_words_or_flag_still_contributes_nothing(self) -> None:
        import handler as h

        assert h.collect_asr_words([{"text": "no scores at all"}]) == []


class TestOutputContract:
    """The declared output_schema is the handler's real return, on both paths."""

    def test_a_completed_run_matches_the_manifest(self) -> None:
        from pathlib import Path

        from medialake_node_core.output_contract import (
            assert_output_matches_manifest,
            load_manifest,
        )

        manifest = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
        out = _run(_ctx(_job([_cue(1.0, 2.0, "hello")])), NodeInput(data=_data()))
        assert_output_matches_manifest(out.data, manifest, handle="transcript")

    def test_a_skipped_run_matches_the_manifest(self) -> None:
        from pathlib import Path

        from medialake_node_core.output_contract import (
            assert_output_matches_manifest,
            load_manifest,
        )

        manifest = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
        out = _run(
            _ctx(_job([])),
            NodeInput(data={"skipped": True, "skipped_reason": "no_speech_detected"}),
        )
        assert_output_matches_manifest(
            out.data, manifest, handle="transcript", absent_ok=["transcript_summary"]
        )
