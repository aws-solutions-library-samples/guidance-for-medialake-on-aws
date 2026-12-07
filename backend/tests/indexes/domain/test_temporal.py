"""Unit tests for temporal normalization.

Three properties carry this module, and all three fail quietly when broken:

* **Milliseconds are canonical and derivation is centralized.** Three encodings of
  one instant (ms, float seconds, SMPTE timecode) exist because each answers a
  question the others cannot. Redundancy across three encodings is a drift risk,
  so this module is the only place allowed to compute the derived two — and a
  caller supplying two that disagree is a 422 rather than a silent precedence rule.

* **Non-drop-frame timecode is a FRAME COUNTER, not a clock.** Its ``HH:MM:SS``
  fields advance at the nominal integer rate, so at 23.976 fps the label
  deliberately drifts from wall-clock time. Reading those fields as wall-clock
  seconds under-reads by ~0.1%, growing without bound — 41 ms by frame 1000, ~3.6 s
  by the first hour. :class:`TestFrameCounterSemantics` is the regression for
  exactly that bug, which this module shipped with on its first draft.

* **A missing bound is omitted, not nulled.** A ``None`` in a range filter is a
  footgun; an absent field simply does not match, which is the correct semantics for
  "we do not know this asset's duration".
"""

from __future__ import annotations

import pytest
from domain.temporal import (
    TemporalConflictError,
    TemporalError,
    format_timecode,
    normalize_temporal,
    seconds_to_ms,
    timecode_to_ms,
)

#: Rates worth covering: two fractional NTSC rates where the frame-counter
#: distinction bites, and integer rates where it does not.
_RATES = (23.976, 24, 25, 29.97, 30, 59.94)


class TestSecondsToMs:
    def test_rounds_to_the_nearest_millisecond(self) -> None:
        assert seconds_to_ms(12.5124) == 12512
        assert seconds_to_ms(12.5126) == 12513

    def test_zero(self) -> None:
        assert seconds_to_ms(0) == 0

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
    def test_non_finite_is_refused(self, bad: float) -> None:
        """A NaN offset would serialize into a document and break every range filter."""
        with pytest.raises(TemporalError, match="not finite"):
            seconds_to_ms(bad)

    def test_non_numeric_is_refused(self) -> None:
        with pytest.raises(TemporalError, match="not a number"):
            seconds_to_ms("twelve")  # type: ignore[arg-type]


class TestFrameCounterSemantics:
    """Regression: non-drop-frame timecode counts frames, it does not tell time.

    The first draft of this module formatted ``HH:MM:SS`` from the *nominal*
    integer rate but parsed it back as *wall-clock* seconds. Round-tripping frame
    1000 at 23.976 fps lost 41 ms, and the error grew linearly — the classic NTSC
    mistake, and invisible without a round-trip assertion.
    """

    @pytest.mark.parametrize("rate", _RATES)
    def test_every_frame_boundary_round_trips_exactly(self, rate: float) -> None:
        """The property the fix establishes: ms -> timecode -> ms is lossless
        whenever the offset lands on a frame.

        Failures are collected rather than asserted per iteration — partly because
        12k rewritten assertions in a loop is genuinely slow under xdist, and partly
        because "which frames drift" is the useful diagnostic. A modular bug drifts
        in a pattern; the first failing frame alone does not show it.
        """
        drifting: list[tuple[int, int]] = []
        for frame in range(0, 200_000, 97):
            ms = round(frame / rate * 1000)
            back = timecode_to_ms(format_timecode(ms, rate), rate)
            if back != ms:
                drifting.append((frame, back - ms))
        assert drifting == [], (
            f"{len(drifting)} frame boundaries drift at {rate} fps (first few: {drifting[:5]})"
        )

    @pytest.mark.parametrize("rate", _RATES)
    def test_consecutive_frames_never_share_a_label(self, rate: float) -> None:
        """Two adjacent frames must not format to the same timecode.

        A collision here would mean two distinct clip boundaries display identically
        — and at a fractional rate it is exactly what an off-by-one in the nominal
        wrap would produce.
        """
        labels = [format_timecode(round(f / rate * 1000), rate) for f in range(0, 5000)]
        assert len(set(labels)) == len(labels)

    def test_the_specific_offset_that_used_to_drift(self) -> None:
        """Frame 1000 at 23.976 fps — the case that exposed the bug."""
        assert format_timecode(41_708, 23.976) == "00:00:41:16"
        assert timecode_to_ms("00:00:41:16", 23.976) == 41_708

    def test_the_label_drifts_from_wall_clock_on_purpose(self) -> None:
        """One hour of 23.976 fps timecode is 3.6 s MORE than an hour of wall clock.

        This is correct NDF behaviour, and asserting it is what stops someone
        "fixing" it back into the wall-clock reading.
        """
        one_hour_of_labels = timecode_to_ms("01:00:00:00", 23.976)
        assert one_hour_of_labels == 3_603_604
        assert one_hour_of_labels > 3_600_000

    def test_frame_24_exists_at_23_976_fps(self) -> None:
        """The frame field wraps at the NOMINAL rate (24), not the actual one.

        An earlier bound of ``frames >= rate + 1`` admitted frame 24, which the
        label cannot hold.
        """
        assert format_timecode(round(24 / 23.976 * 1000), 23.976) == "00:00:01:00"
        with pytest.raises(TemporalError, match="labels frames 0-23"):
            timecode_to_ms("00:00:00:24", 23.976)

    def test_integer_rates_are_unaffected(self) -> None:
        assert format_timecode(1000, 25) == "00:00:01:00"
        assert timecode_to_ms("00:00:01:00", 25) == 1000


class TestTimecodeParsing:
    def test_drop_frame_is_refused_not_approximated(self) -> None:
        """Reading drop-frame as non-drop shifts the boundary ~3.6 s per hour —
        a silently wrong clip, not a rounding error."""
        with pytest.raises(TemporalError, match="drop-frame"):
            timecode_to_ms("00:00:41;16", 29.97)

    def test_a_timecode_without_a_framerate_is_refused(self) -> None:
        """Guessing 25 or 30 would fabricate the offset."""
        with pytest.raises(TemporalError, match="positive frame_rate"):
            timecode_to_ms("00:00:01:00", 0)

    @pytest.mark.parametrize("bad", ["00:00:01", "00:00:01:00:00", "", "   "])
    def test_malformed_timecodes_are_refused(self, bad: str) -> None:
        with pytest.raises(TemporalError):
            timecode_to_ms(bad, 25)

    def test_a_non_integer_component_is_refused(self) -> None:
        with pytest.raises(TemporalError, match="non-integer"):
            timecode_to_ms("00:00:01.5:00", 25)

    @pytest.mark.parametrize("bad", ["00:60:00:00", "00:00:60:00"])
    def test_out_of_range_minutes_or_seconds_are_refused(self, bad: str) -> None:
        with pytest.raises(TemporalError, match="out-of-range"):
            timecode_to_ms(bad, 25)

    def test_a_negative_offset_cannot_be_formatted(self) -> None:
        with pytest.raises(TemporalError, match="negative offset"):
            format_timecode(-1, 25)


class TestEveryInputFormAgrees:
    """A caller may supply ms, seconds, or a timecode. All three must land identically.

    Otherwise "supply whichever you have" is a contract that silently produces
    different documents depending on which the producer happened to have.
    """

    def test_ms_and_seconds_produce_the_same_document(self) -> None:
        from_ms = normalize_temporal(granularity="segment", start_ms=12_512, end_ms=18_766)
        from_seconds = normalize_temporal(
            granularity="segment", start_seconds=12.512, end_seconds=18.766
        )
        assert from_ms == from_seconds

    def test_timecode_and_ms_produce_the_same_document(self) -> None:
        from_tc = normalize_temporal(
            granularity="segment",
            start_timecode="00:00:41:16",
            end_timecode="00:01:00:00",
            frame_rate=23.976,
        )
        from_ms = normalize_temporal(
            granularity="segment",
            start_ms=timecode_to_ms("00:00:41:16", 23.976),
            end_ms=timecode_to_ms("00:01:00:00", 23.976),
            frame_rate=23.976,
        )
        assert from_tc == from_ms

    def test_supplying_several_agreeing_encodings_is_accepted(self) -> None:
        """Agreement within a millisecond is fine — that is the resolution of the
        canonical unit, so rejecting it would make the contract unusable."""
        both = normalize_temporal(
            granularity="segment",
            start_ms=12_512,
            start_seconds=12.5124,
            end_ms=18_766,
        )
        assert both["start_ms"] == 12_512

    def test_the_canonical_encoding_wins_when_several_agree(self) -> None:
        """So a caller sending both gets byte-identical output to one sending only ms."""
        both = normalize_temporal(
            granularity="segment", start_ms=12_512, start_seconds=12.5124, end_ms=18_766
        )
        only_ms = normalize_temporal(granularity="segment", start_ms=12_512, end_ms=18_766)
        assert both == only_ms


class TestConflictingInputIsRefused:
    def test_disagreeing_start_encodings_raise(self) -> None:
        """Not a precedence rule — a 422.

        A caller sending ``start_ms=5000`` and ``start_seconds=5.5`` has a bug, and
        preferring one would hide it.
        """
        with pytest.raises(TemporalConflictError, match="conflicting start bounds"):
            normalize_temporal(granularity="segment", start_ms=5000, start_seconds=5.5, end_ms=9000)

    def test_disagreeing_end_encodings_raise(self) -> None:
        with pytest.raises(TemporalConflictError, match="conflicting end bounds"):
            normalize_temporal(granularity="segment", start_ms=0, end_ms=5000, end_seconds=6.0)

    def test_the_error_names_both_values(self) -> None:
        """An operator must be able to tell which producer field is wrong."""
        with pytest.raises(TemporalConflictError, match="start_ms=5000"):
            normalize_temporal(granularity="segment", start_ms=5000, start_seconds=5.5, end_ms=9000)

    def test_a_disagreeing_timecode_raises(self) -> None:
        with pytest.raises(TemporalConflictError):
            normalize_temporal(
                granularity="segment",
                start_ms=0,
                start_timecode="00:00:10:00",
                end_ms=20_000,
                frame_rate=25,
            )

    def test_a_conflict_error_is_a_temporal_error(self) -> None:
        """Callers that only care about "bad temporal input" need one except clause."""
        assert issubclass(TemporalConflictError, TemporalError)


class TestDerivedFieldsAreNeverAccepted:
    def test_duration_is_computed(self) -> None:
        fields = normalize_temporal(granularity="segment", start_ms=12_512, end_ms=18_766)
        assert fields["duration_ms"] == 6254

    def test_seconds_are_computed_from_ms(self) -> None:
        fields = normalize_temporal(granularity="segment", start_ms=12_512, end_ms=18_766)
        assert fields["start_seconds"] == 12.512
        assert fields["end_seconds"] == 18.766

    def test_timecodes_are_computed_when_the_framerate_is_known(self) -> None:
        fields = normalize_temporal(
            granularity="segment", start_ms=12_512, end_ms=18_766, frame_rate=23.976
        )
        assert fields["start_timecode"] == "00:00:12:12"
        assert fields["end_timecode"] == "00:00:18:18"
        assert fields["frame_rate"] == 23.976

    def test_timecodes_are_omitted_without_a_framerate_rather_than_guessed(self) -> None:
        """Guessing 25 or 30 would put a wrong, authoritative-looking timecode on
        every document."""
        fields = normalize_temporal(granularity="segment", start_ms=12_512, end_ms=18_766)
        assert "start_timecode" not in fields
        assert "end_timecode" not in fields
        assert "frame_rate" not in fields


class TestAssetGranularity:
    def test_starts_at_the_origin(self) -> None:
        fields = normalize_temporal(granularity="asset")
        assert fields["start_ms"] == 0

    def test_closes_the_range_when_the_duration_is_known(self) -> None:
        fields = normalize_temporal(granularity="asset", asset_duration_ms=90_000)
        assert fields["end_ms"] == 90_000
        assert fields["duration_ms"] == 90_000

    def test_omits_the_end_when_the_duration_is_unknown(self) -> None:
        """OMITTED, not None.

        A null in a range filter is a footgun; a missing field simply does not
        match, which is the correct semantics for an unknown duration.
        """
        fields = normalize_temporal(granularity="asset")
        assert "end_ms" not in fields
        assert "end_seconds" not in fields
        assert "duration_ms" not in fields

    def test_no_key_is_ever_none(self) -> None:
        """The whole document contract: absent rather than null."""
        for fields in (
            normalize_temporal(granularity="asset"),
            normalize_temporal(granularity="asset", asset_duration_ms=90_000),
            normalize_temporal(granularity="segment", start_ms=0, end_ms=1),
        ):
            assert all(value is not None for value in fields.values())

    def test_a_non_zero_start_is_a_contradiction(self) -> None:
        """A whole-asset vector covers the asset from its origin by definition."""
        with pytest.raises(TemporalError, match="cannot start at"):
            normalize_temporal(granularity="asset", start_ms=5000)


class TestSegmentGranularity:
    def test_both_bounds_are_required(self) -> None:
        """Half a range cannot be a searchable timecode, and inventing the other
        bound would fabricate data."""
        with pytest.raises(TemporalError, match="needs both bounds"):
            normalize_temporal(granularity="segment", start_ms=1000)

    def test_a_missing_start_is_also_refused(self) -> None:
        with pytest.raises(TemporalError, match="needs both bounds"):
            normalize_temporal(granularity="segment", end_ms=1000)

    def test_an_inverted_range_is_refused(self) -> None:
        with pytest.raises(TemporalError, match="inverted"):
            normalize_temporal(granularity="segment", start_ms=9000, end_ms=1000)

    def test_a_negative_start_is_refused(self) -> None:
        with pytest.raises(TemporalError, match="cannot be negative"):
            normalize_temporal(granularity="segment", start_ms=-1, end_ms=1000)

    def test_a_zero_length_segment_is_allowed(self) -> None:
        """Marengo can emit a degenerate clip; refusing it would drop a real vector."""
        fields = normalize_temporal(granularity="segment", start_ms=1000, end_ms=1000)
        assert fields["duration_ms"] == 0


class TestFrameGranularity:
    def test_an_instant_is_accepted(self) -> None:
        fields = normalize_temporal(granularity="frame", start_ms=1000, end_ms=1000)
        assert fields["duration_ms"] == 0

    def test_a_span_is_refused(self) -> None:
        """A frame is an instant; a span means the producer meant `segment`."""
        with pytest.raises(TemporalError, match="must be an instant"):
            normalize_temporal(granularity="frame", start_ms=1000, end_ms=2000)

    def test_the_frame_number_rides_through(self) -> None:
        fields = normalize_temporal(
            granularity="frame", start_ms=1000, end_ms=1000, frame_number=24
        )
        assert fields["frame_number"] == 24


class TestRegionGranularity:
    def test_bounds_are_optional(self) -> None:
        """A crop of a still image has no time range at all."""
        assert normalize_temporal(granularity="region") == {}

    def test_bounds_are_carried_when_supplied(self) -> None:
        """A crop of a video frame does have an instant."""
        fields = normalize_temporal(granularity="region", start_ms=1000, end_ms=1000)
        assert fields["start_ms"] == 1000


class TestInputValidation:
    def test_granularity_is_required(self) -> None:
        with pytest.raises(TemporalError, match="granularity is required"):
            normalize_temporal(granularity="")

    def test_granularity_is_case_insensitive(self) -> None:
        assert normalize_temporal(granularity="ASSET")["start_ms"] == 0

    @pytest.mark.parametrize("bad", [12.5, "12512", True])
    def test_a_non_integer_ms_is_refused(self, bad: object) -> None:
        """`start_ms` is the canonical unit; a float there would defeat the reason
        ms is canonical, and `True` is an `int` in Python."""
        with pytest.raises(TemporalError, match="must be an integer"):
            normalize_temporal(granularity="segment", start_ms=bad, end_ms=9)  # type: ignore[arg-type]
