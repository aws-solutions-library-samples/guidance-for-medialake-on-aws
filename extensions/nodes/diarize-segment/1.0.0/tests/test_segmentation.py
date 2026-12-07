"""Tests for the speech/overlap timeline derivation.

WHAT CHANGED AND WHY THESE TESTS LOOK DIFFERENT

An earlier revision derived per-speaker TURNS from a concatenated logit array. That was
wrong, and it was wrong in a way no test of it could have caught, because the tests and
the code shared the same mistaken model of the input. m2cv6 runs the segmentation as a
sliding window (``duration: 10.0``, ``step: 1.0``, from its bundled
``pyannote_community-1/pipeline_config.json``) and the local speaker indices are scoped
to ONE window — so a turn derived across windows merges different people.

What survives the window boundary is the COUNT of concurrent speakers, because that is a
function of the class alone. So these tests assert two things above all:

* the count mapping is derived from the powerset and matches the model's own
  ``config.json`` ``id2label`` ordering, and
* the RLE the serving image sends expands losslessly, because a dropped run shifts every
  region after it.

Window aggregation itself lives in the `onnx-audio-inference` IMAGE, not here: the logits
for a 360-second chunk are ~1.4 M floats, which fits no Step Functions payload, and a
zip-packaged node has no numpy to read them with. The image sends run-length-encoded
per-frame speaker COUNTS and this module applies the configurable vad_cfg durations. The
permutation-invariance property is pinned on the image side, where the fold happens.
"""

from __future__ import annotations

import pytest
from segmentation import (
    MAX_CONCURRENT,
    NUM_CLASSES,
    POWERSET,
    SPEAKER_COUNTS,
    Region,
    SegmentConfig,
    counts_to_regions,
    runs_to_counts,
)


class TestTheLabelSet:
    def test_the_counts_are_derived_from_the_powerset(self) -> None:
        """Written out, the two could disagree; derived, they cannot."""
        assert tuple(len(s) for s in POWERSET) == SPEAKER_COUNTS
        assert SPEAKER_COUNTS == (0, 1, 1, 1, 2, 2, 2)

    def test_the_ordering_matches_the_models_own_config(self) -> None:
        """``config.json``'s ``id2label`` for the pinned graph is NO_SPEAKER,
        SPEAKER_1..3, SPEAKERS_1_AND_2, SPEAKERS_1_AND_3, SPEAKERS_2_AND_3. Which pair
        is which matters: 5 is A+C, not B+C."""
        assert POWERSET[0] == frozenset()
        assert POWERSET[1:4] == (frozenset({0}), frozenset({1}), frozenset({2}))
        assert POWERSET[4] == frozenset({0, 1})
        assert POWERSET[5] == frozenset({0, 2})
        assert POWERSET[6] == frozenset({1, 2})

    def test_two_is_the_ceiling_the_label_set_can_express(self) -> None:
        """``max_speakers_per_frame: 2``. A ceiling on what can be OBSERVED — three
        people at once is reported as two, not as three."""
        assert MAX_CONCURRENT == 2
        assert NUM_CLASSES == 7


class TestTheFrameDecisionIsNotMadeHere:
    def test_this_module_exposes_no_frame_decoder(self) -> None:
        """A ``decode_frames`` used to live here, argmaxing the 7-class powerset, and it was
        called from nothing but this test. It is not the shipped rule: the serving image
        collapses the 7 classes into 3 marginal speaker-count probabilities, averages those
        across overlapping windows, and argmaxes the counts — which is strictly more
        speech-permissive (``P(silence)=0.30`` against three 0.20 speaker classes is silence
        one way and speech the other, 0.60 > 0.30).

        It was deleted rather than corrected because it had already been read as authoritative:
        ``feature-parity-gaps.md`` concluded "there is no activation threshold to raise" from
        inspecting it. This test stands in its place so the function does not come back without
        the reason it left.
        """
        import segmentation

        assert not hasattr(segmentation, "decode_frames")
        assert "decode_frames" not in segmentation.__all__

    def test_the_powerset_is_still_pinned_for_the_image_to_agree_with(self) -> None:
        """The class layout stays here even though the decision does not — it is the contract
        the image's collapse-to-counts step indexes into."""
        assert len(POWERSET) == NUM_CLASSES == 7
        assert POWERSET[4] == frozenset({0, 1})


class TestRegionDerivation:
    #: 1-second frames make the durations readable; the real value is 0.016875.
    CFG = SegmentConfig(
        frame_duration=1.0,
        min_speech_duration_sec=2.0,
        min_silence_duration_sec=2.0,
        speech_group_max_gap_sec=3.0,
    )

    def test_speech_is_at_least_one_and_overlap_at_least_two(self) -> None:
        speech, overlap = counts_to_regions([0, 1, 1, 2, 2, 1, 0], self.CFG)
        assert speech == [Region(1.0, 6.0, "speech")]
        assert overlap == [Region(3.0, 5.0, "overlap")]

    def test_overlap_is_not_subtracted_from_speech(self) -> None:
        """The embedding step needs both: it takes a sentence's speech and removes the
        overlapped parts. Subtracting here would discard what it needs."""
        speech, overlap = counts_to_regions([2, 2, 2, 2], self.CFG)
        assert speech and overlap
        assert speech[0].start == overlap[0].start

    def test_a_short_silence_does_not_split_a_region(self) -> None:
        """A breath is not a boundary. One frame of silence, min_silence 2 s."""
        speech, _ = counts_to_regions([1, 1, 0, 1, 1], self.CFG)
        assert speech == [Region(0.0, 5.0, "speech")]

    def test_a_flicker_is_dropped(self) -> None:
        speech, _ = counts_to_regions([0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0], self.CFG)
        assert speech == []

    def test_gap_closing_happens_before_flicker_dropping(self) -> None:
        """Two 1-frame runs split by a 1-frame gap: joined to 3 frames and KEPT. Drop
        first and both would be discarded, losing a real short utterance."""
        speech, _ = counts_to_regions([1, 0, 1], self.CFG)
        assert speech == [Region(0.0, 3.0, "speech")]

    def test_adjacent_regions_merge_within_the_group_gap(self) -> None:
        counts = [1, 1, 1] + [0, 0, 0] + [1, 1, 1]
        speech, _ = counts_to_regions(counts, self.CFG)
        assert speech == [Region(0.0, 9.0, "speech")]

    def test_a_wide_gap_keeps_two_regions(self) -> None:
        counts = [1, 1, 1] + [0] * 8 + [1, 1, 1]
        speech, _ = counts_to_regions(counts, self.CFG)
        assert len(speech) == 2
        assert speech[0].end == 3.0
        assert speech[1].start == 11.0

    def test_a_flicker_of_overlap_is_dropped_too(self) -> None:
        """A spurious overlap would cut a hole in audio that was never contaminated."""
        _, overlap = counts_to_regions([1, 1, 2, 1, 1], self.CFG)
        assert overlap == []

    def test_empty_counts_yield_nothing(self) -> None:
        assert counts_to_regions([]) == ([], [])

    def test_regions_report_seconds_on_the_frame_grid(self) -> None:
        speech, _ = counts_to_regions([1] * 100, SegmentConfig(min_speech_duration_sec=0.0))
        assert speech[0].start == 0.0
        assert speech[0].end == pytest.approx(100 * 0.016875)

    def test_duration_is_never_negative(self) -> None:
        assert Region(5.0, 3.0).duration == 0.0


class TestTheConfigDefaults:
    def test_they_are_m2cv6s_runtime_vad_cfg(self) -> None:
        cfg = SegmentConfig()
        assert cfg.min_speech_duration_sec == 0.5
        assert cfg.min_silence_duration_sec == 0.3
        assert cfg.speech_group_max_gap_sec == 1.0

    def test_the_frame_duration_is_the_pinned_one(self) -> None:
        """``270 / 16000``, from the model's own preprocessor_config and verified
        against the graph at nine input lengths."""
        assert SegmentConfig().frame_duration == 270 / 16000 == 0.016875

    def test_a_nonpositive_frame_duration_is_refused(self) -> None:
        with pytest.raises(ValueError, match="frame_duration must be positive"):
            SegmentConfig(frame_duration=0.0)

    @pytest.mark.parametrize(
        "field",
        ["min_speech_duration_sec", "min_silence_duration_sec", "speech_group_max_gap_sec"],
    )
    def test_negative_durations_are_refused(self, field: str) -> None:
        with pytest.raises(ValueError, match=f"{field} must be >= 0"):
            SegmentConfig(**{field: -1.0})


class TestTheRunLengthDecoder:
    """The wire shape the serving image sends.

    The image encodes because a 360-second chunk is 21,330 per-frame values and a Step
    Functions payload is 256 KiB shared with the whole execution. Lossless, so a
    malformed run must fail rather than be skipped: a skipped run shifts every region
    boundary after it, and nothing downstream could detect that.
    """

    def test_it_expands_runs(self) -> None:
        assert runs_to_counts([[0, 3], [1, 2], [2, 1]]) == [0, 0, 0, 1, 1, 2]

    def test_it_round_trips_the_images_encoding(self) -> None:
        counts = [0] * 40 + [1] * 15 + [2] * 2 + [1] * 8
        runs: list[list[int]] = [[counts[0], 1]]
        for value in counts[1:]:
            if value == runs[-1][0]:
                runs[-1][1] += 1
            else:
                runs.append([value, 1])
        assert runs_to_counts(runs) == counts

    def test_empty_is_empty(self) -> None:
        assert runs_to_counts([]) == []

    def test_a_malformed_pair_is_refused(self) -> None:
        with pytest.raises(ValueError, match=r"runs\[1\] is not a \[count, length\] pair"):
            runs_to_counts([[0, 3], [1]])

    def test_a_non_positive_length_is_refused(self) -> None:
        with pytest.raises(ValueError, match="non-positive length"):
            runs_to_counts([[0, 0]])

    def test_a_negative_count_is_refused(self) -> None:
        with pytest.raises(ValueError, match="negative count"):
            runs_to_counts([[-1, 3]])

    def test_it_composes_with_region_derivation(self) -> None:
        """The node's whole job from the wire shape: expand, then apply vad_cfg."""
        cfg = SegmentConfig(
            frame_duration=1.0, min_speech_duration_sec=2.0, min_silence_duration_sec=2.0
        )
        speech, overlap = counts_to_regions(runs_to_counts([[0, 2], [1, 4], [2, 3], [0, 2]]), cfg)
        assert speech == [Region(2.0, 9.0, "speech")]
        assert overlap == [Region(6.0, 9.0, "overlap")]
