"""Layer-tier tests for ``medialake_node_core.cues``.

WHY THIS FILE EXISTS SEPARATELY FROM THE NODE SUITES

``cues.py`` was consolidated into this layer out of two byte-identical node copies. The
58 tests in ``lyrics-transcribe`` and ``lyrics-collect`` do cover it — verified by
mutation: breaking ``clamp_segments`` here fails both node suites. But they cover it
THROUGH a handler, and they live in suites that ``make test-layers`` does not run. A
module whose only tests are in another suite makes the layer suite a false green for
anyone editing the layer, which is precisely how this session lost time four times over.

So these tests are deliberately NOT a copy of the node tests. They pin the arithmetic and
the output contracts directly, at the tier the module now lives in.
"""

from __future__ import annotations

from medialake_node_core.cues import (
    clamp_segments,
    range_bounds,
    transcript_extent_seconds,
    transcript_summary,
)


def _seg(start: float, end: float, text: str = "a line", **extra: object) -> dict:
    """A wire segment in the shape a transcription provider returns."""
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1.0},
            "duration": {"value": end - start, "rate": 1.0},
        },
        "text": text,
        **extra,
    }


class TestTheClampIsTheRealArithmetic:
    """The one piece of genuine computation, and the reason the module exists."""

    def test_a_cue_ending_past_the_media_is_trimmed_not_dropped(self) -> None:
        # The whole point: the segment plane validates ALL-OR-NOTHING, so trimming one
        # overshooting cue is what saves the entire transcript from being discarded.
        items, clamped, dropped = clamp_segments([_seg(9.0, 10.5)], 10.0)

        assert (clamped, dropped) == (1, 0)
        assert len(items) == 1
        start, end, _, _ = range_bounds(items[0]["timeRange"])
        assert (start, end) == (9.0, 10.0)

    def test_a_cue_starting_past_the_media_is_dropped(self) -> None:
        # There is no honest range to trim this to, so it cannot be kept.
        items, clamped, dropped = clamp_segments([_seg(11.0, 12.0)], 10.0)

        assert (items, clamped, dropped) == ([], 0, 1)

    def test_an_unprobed_duration_clamps_nothing(self) -> None:
        # None means "nobody probed the media", which is NOT the same as 0. Clamping to
        # an unknown bound would silently truncate a good transcript.
        items, clamped, dropped = clamp_segments([_seg(9.0, 10.5)], None)

        assert (len(items), clamped, dropped) == (1, 0, 0)

    def test_a_cue_clamped_to_zero_length_is_dropped(self) -> None:
        # Starting exactly at the boundary would trim to a zero duration, which the
        # segment plane rejects — so it must be dropped, not emitted as an empty range.
        items, _, dropped = clamp_segments([_seg(10.0, 11.0)], 10.0)

        assert (items, dropped) == ([], 1)


class TestRebasingStemTimeIntoAssetTime:
    """``offset_seconds`` is the one place a cropped stem's timeline is corrected."""

    def test_the_offset_shifts_every_cue(self) -> None:
        # A stem cropped from 20s into the asset returns cues starting at 0. Published
        # unshifted they claim the song starts at the top of the asset — which is exactly
        # the "lyrics start 20 seconds in but the metadata says 0" symptom.
        items, clamped, dropped = clamp_segments(
            [_seg(0.0, 2.0), _seg(2.0, 4.0)], 120.0, offset_seconds=20.0
        )

        assert (clamped, dropped) == (0, 0)
        starts = [range_bounds(i["timeRange"])[0] for i in items]
        assert starts == [20.0, 22.0]

    def test_the_offset_is_applied_before_the_media_bound(self) -> None:
        # Order matters and is easy to get backwards. The duration is the ASSET's, so a
        # stem-local 5s cue on a stem starting at 118s lands at 123s and must be clamped
        # or dropped. Testing the bound first would keep it and then move it past the end.
        items, clamped, _ = clamp_segments([_seg(0.0, 5.0)], 120.0, offset_seconds=118.0)

        assert len(items) == 1
        start, end, _, _ = range_bounds(items[0]["timeRange"])
        assert (start, end) == (118.0, 120.0)
        assert clamped == 1

    def test_a_cue_pushed_entirely_past_the_media_is_dropped(self) -> None:
        items, _, dropped = clamp_segments([_seg(0.0, 2.0)], 120.0, offset_seconds=125.0)

        assert (items, dropped) == ([], 1)

    def test_no_offset_leaves_times_untouched(self) -> None:
        # The default has to be a true no-op: every existing caller relies on it, and the
        # inline lyrics node passes nothing.
        with_none, _, _ = clamp_segments([_seg(3.0, 5.0)], 120.0)
        with_zero, _, _ = clamp_segments([_seg(3.0, 5.0)], 120.0, offset_seconds=0.0)

        assert with_none == with_zero
        assert range_bounds(with_none[0]["timeRange"])[0] == 3.0

    def test_the_offset_is_expressed_in_the_producers_timebase(self) -> None:
        # The shift is computed in seconds but written back at the producer's rate, or a
        # non-seconds timebase silently rescales the offset itself.
        segment = {
            "timeRange": {
                "start_time": {"value": 0.0, "rate": 24.0},
                "duration": {"value": 24.0, "rate": 24.0},
            },
            "text": "a line",
        }
        items, _, _ = clamp_segments([segment], 120.0, offset_seconds=10.0)

        written = items[0]["timeRange"]
        assert written["start_time"]["rate"] == 24.0
        # 10s at rate 24 => 240.
        assert written["start_time"]["value"] == 240.0

    def test_the_producers_timebase_survives_the_clamp(self) -> None:
        # A clamp computed in seconds must be written back in the producer's own rate,
        # or a non-seconds timebase silently rescales every cue.
        segment = {
            "timeRange": {
                "start_time": {"value": 240.0, "rate": 24.0},
                "duration": {"value": 48.0, "rate": 24.0},
            },
            "text": "a line",
        }
        items, clamped, _ = clamp_segments([segment], 11.0)

        assert clamped == 1
        written = items[0]["timeRange"]
        assert written["start_time"]["rate"] == 24.0
        assert written["duration"]["rate"] == 24.0
        # 10s..11s at rate 24 => start 240, duration 24.
        assert written["start_time"]["value"] == 240.0
        assert written["duration"]["value"] == 24.0


class TestWhatGetsDroppedAndWhatSurvives:
    def test_an_empty_line_is_dropped(self) -> None:
        assert clamp_segments([_seg(0.0, 1.0, text="   ")], 10.0) == ([], 0, 1)

    def test_a_non_dict_segment_is_dropped_not_raised(self) -> None:
        # A provider returning junk costs that cue, never the whole run.
        items, _, dropped = clamp_segments(["nonsense", _seg(0.0, 1.0)], 10.0)

        assert (len(items), dropped) == (1, 1)

    def test_a_malformed_confidence_costs_the_field_not_the_cue(self) -> None:
        items, _, dropped = clamp_segments([_seg(0.0, 1.0, confidence="not-a-number")], 10.0)

        assert dropped == 0
        assert "confidence" not in items[0]["payload"]
        assert items[0]["payload"]["label"] == "a line"

    def test_the_lyric_line_lands_in_label_because_there_is_no_text_field(self) -> None:
        # The seeded transcript schema has no `text` field; a test in the schema domain
        # asserts its absence. Writing `text` here would 422 the whole batch.
        items, _, _ = clamp_segments([_seg(0.0, 1.0, text="hello")], 10.0)

        assert items[0]["payload"]["label"] == "hello"
        assert "text" not in items[0]["payload"]

    def test_no_id_is_invented(self) -> None:
        # The server derives content-addressed deterministic ids; inventing one defeats
        # the dedup that gives.
        items, _, _ = clamp_segments([_seg(0.0, 1.0)], 10.0)

        assert "id" not in items[0]
        assert "id" not in items[0]["payload"]

    def test_a_per_cue_language_beats_the_run_wide_default(self) -> None:
        items, _, _ = clamp_segments(
            [_seg(0.0, 1.0, language="fr"), _seg(1.0, 2.0)], 10.0, language="en"
        )

        assert [i["payload"]["language"] for i in items] == ["fr", "en"]


class TestTheExtentIsALowerBound:
    def test_the_extent_is_the_end_of_the_last_cue(self) -> None:
        items, _, _ = clamp_segments([_seg(0.0, 1.0), _seg(4.0, 6.5)], None)

        assert transcript_extent_seconds(items) == 6.5

    def test_an_unreadable_range_yields_none_not_zero(self) -> None:
        # 0 beside a completed status and a non-empty transcript describes something
        # that did not happen.
        assert transcript_extent_seconds([{"timeRange": {}}]) is None
        assert transcript_extent_seconds([]) is None


class TestTheSummaryContractHoldsOnEveryPath:
    _ALWAYS = (
        "transcriptStatus",
        "transcriptLanguage",
        "transcriptModel",
        "transcriptCueCount",
        "transcriptCharacterCount",
        "transcriptDurationSeconds",
        "transcriptClampedCount",
        "transcriptDroppedCount",
    )

    def _summary(self, **over: object) -> dict:
        base: dict = {
            "status": "COMPLETED",
            "language": "en",
            "model_id": "whisper-small-onnx",
            "cue_count": 2,
            "character_count": 12,
            "duration_seconds": 10.0,
            "clamped_count": 0,
            "dropped_count": 0,
        }
        base.update(over)
        return transcript_summary(**base)  # type: ignore[arg-type]

    def test_every_key_is_present_even_on_an_empty_transcript(self) -> None:
        # A pipeline reads this with ONE sourcePath; a missing key resolves to the
        # literal placeholder string and 422s the governed write.
        summary = self._summary(
            status="EMPTY",
            language=None,
            cue_count=0,
            character_count=0,
            duration_seconds=None,
        )

        for key in self._ALWAYS:
            assert key in summary, key

    def test_an_absent_language_degrades_to_und_not_none(self) -> None:
        # The field is filterable; None is an unfilterable hole.
        assert self._summary(language=None)["transcriptLanguage"] == "und"

    def test_the_duration_is_always_a_number(self) -> None:
        value = self._summary(duration_seconds=None)["transcriptDurationSeconds"]

        assert isinstance(value, float)
        assert value == 0.0

    def test_transcript_layer_is_deliberately_absent(self) -> None:
        # The producer cannot know whether the pipeline writes audio.lyrics or
        # audio.transcript. The template supplies it — that is what lets one producer
        # feed either lane with no code change.
        assert "transcriptLayer" not in self._summary()

    def test_quality_is_flattened_so_each_signal_is_facetable(self) -> None:
        summary = self._summary(
            quality={"score": 0.42, "compressionRatio": 3.5, "probableLoop": True}
        )

        assert summary["transcriptQualityScore"] == 0.42
        assert summary["transcriptCompressionRatio"] == 3.5
        assert summary["transcriptProbableLoop"] is True

    def test_probable_loop_false_is_still_written(self) -> None:
        # A filter for "show me the loops" matches nothing if the good rows omit it.
        summary = self._summary(quality={"probableLoop": False})

        assert summary["transcriptProbableLoop"] is False

    def test_no_quality_block_means_no_quality_keys(self) -> None:
        summary = self._summary(quality=None)

        assert "transcriptQualityScore" not in summary
        assert "transcriptProbableLoop" not in summary


class TestBothImportPathsAreTheSameModule:
    def test_the_node_facing_alias_resolves(self) -> None:
        # Nodes import `from node_middleware import cues`; the layer implements it in
        # medialake_node_core. If the sys.modules alias is dropped, every lyrics node
        # breaks at import — this is the layer-tier guard for that.
        import medialake_node_core.cues as core_cues
        from node_middleware import cues as aliased

        assert aliased is core_cues
