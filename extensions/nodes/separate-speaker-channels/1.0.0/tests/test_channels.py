"""The audio maths, against real WAV files built in the test.

Real files rather than mocks: the assertions that matter are about SAMPLE VALUES — that
silence is silence in the format's own terms, that a fade actually ramps, that a segment's
audio survives untouched — and none of those can be checked against a recorded fixture
without first trusting the code that produced it.

Built with `wave` so the format is exactly what a node receives.
"""

from __future__ import annotations

import array
import math
import wave
from pathlib import Path

import pytest
from channels import (
    DEFAULT_FADE_MS,
    Segment,
    SpeakerChannelError,
    group_segments,
    merge_segments,
    write_speaker_channel,
    write_speaker_channel_compact,
)

RATE = 8000  # Small enough to keep tests instant, real enough to exercise the arithmetic.


def _write_tone(
    path: Path, *, seconds: float, channels: int = 1, width: int = 2, value: int = 10000
) -> None:
    """A constant-amplitude signal, so any change in a sample is attributable."""
    frames = int(seconds * RATE)
    typecode = {1: "B", 2: "h", 4: "i"}[width]
    samples = array.array(typecode, [value] * (frames * channels))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(RATE)
        handle.writeframes(samples.tobytes())


def _read(path: Path) -> tuple[array.array, int, int, int]:
    with wave.open(str(path), "rb") as handle:
        channels, width, rate = handle.getnchannels(), handle.getsampwidth(), handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    samples = array.array({1: "B", 2: "h", 4: "i"}[width])
    samples.frombytes(raw)
    return samples, channels, width, rate


class TestGrouping:
    def test_rows_are_grouped_by_speaker_in_time_order(self) -> None:
        rows = [
            {"id": "2", "start": 8.0, "end": 9.0, "speaker_id": "SPEAKER_00"},
            {"id": "0", "start": 1.0, "end": 2.0, "speaker_id": "SPEAKER_00"},
            {"id": "1", "start": 4.0, "end": 5.0, "speaker_id": "SPEAKER_01"},
        ]

        grouped = group_segments(rows)

        assert sorted(grouped) == ["SPEAKER_00", "SPEAKER_01"]
        assert [s.start for s in grouped["SPEAKER_00"]] == [1.0, 8.0]

    def test_an_unlabelled_sentence_lands_in_no_channel(self) -> None:
        """Its speaker is genuinely unknown. Putting it in one channel would attribute a
        voice to someone who may not have spoken it; putting it in all of them would do
        that repeatedly."""
        rows = [
            {"id": "0", "start": 1.0, "end": 2.0, "speaker_id": "SPEAKER_00"},
            {"id": "1", "start": 3.0, "end": 4.0, "speaker_id": ""},
        ]

        grouped = group_segments(rows)

        assert list(grouped) == ["SPEAKER_00"]
        assert len(grouped["SPEAKER_00"]) == 1

    def test_a_labelled_row_with_no_time_is_refused(self) -> None:
        """0.0 cannot be defaulted: it would silence real audio and put a segment at the
        head of the file."""
        with pytest.raises(SpeakerChannelError, match="no usable start/end"):
            group_segments([{"id": "0", "speaker_id": "SPEAKER_00"}])

    def test_a_zero_length_row_is_dropped(self) -> None:
        assert group_segments([{"start": 5.0, "end": 5.0, "speaker_id": "SPEAKER_00"}]) == {}

    def test_a_non_list_is_refused(self) -> None:
        with pytest.raises(SpeakerChannelError, match="must be a list"):
            group_segments({"not": "a list"})


class TestMerging:
    def test_a_short_gap_merges(self) -> None:
        """m2cv6's merge_gap_sec exists because breaths inside one utterance would
        otherwise be silenced, making the result sound gated."""
        merged = merge_segments([Segment(1.0, 2.0), Segment(2.3, 3.0)], merge_gap_sec=0.5)

        assert merged == [Segment(1.0, 3.0)]

    def test_a_long_gap_does_not_merge(self) -> None:
        merged = merge_segments([Segment(1.0, 2.0), Segment(9.0, 10.0)], merge_gap_sec=0.5)

        assert merged == [Segment(1.0, 2.0), Segment(9.0, 10.0)]

    def test_the_parity_clip_collapse_is_reproduced(self) -> None:
        """m2cv6's manifest on the parity clip: SPEAKER_00's 4 sentences became 2 segments.
        The same input must collapse the same way, or the counts in our manifest mean
        something different from the counts in theirs."""
        sentences = [
            Segment(1.95, 2.97),
            Segment(3.25, 4.91),  # 0.28 s gap -> merges with the one before
            Segment(18.45, 21.19),
            Segment(21.63, 22.21),  # 0.44 s gap -> merges
        ]

        merged = merge_segments(sentences, merge_gap_sec=0.5)

        assert len(merged) == 2

    def test_an_overlap_is_absorbed_not_refused(self) -> None:
        """Two sentences of one speaker can overlap by milliseconds after independent
        boundary rounding; that is not worth failing an asset over."""
        merged = merge_segments([Segment(1.0, 3.0), Segment(2.5, 4.0)], merge_gap_sec=0.0)

        assert merged == [Segment(1.0, 4.0)]

    def test_a_contained_segment_does_not_shorten_the_merge(self) -> None:
        merged = merge_segments([Segment(1.0, 9.0), Segment(2.0, 3.0)], merge_gap_sec=0.0)

        assert merged == [Segment(1.0, 9.0)]

    def test_no_segments_is_no_segments(self) -> None:
        assert merge_segments([], merge_gap_sec=0.5) == []


class TestTheWrittenChannel:
    def test_the_output_has_the_source_duration_and_format(self, tmp_path: Path) -> None:
        """ALIGNED, not concatenated: one clock serves the audio, the transcript and the
        VTT. A shorter file would invalidate every timecode already published."""
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=4.0, channels=2)

        write_speaker_channel(str(source), str(dest), [Segment(1.0, 2.0)], fade_ms=0.0)

        samples, channels, width, rate = _read(dest)
        assert (channels, width, rate) == (2, 2, RATE)
        assert len(samples) == int(4.0 * RATE) * 2

    def test_audio_outside_a_segment_is_silent(self, tmp_path: Path) -> None:
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=3.0, value=10000)

        write_speaker_channel(str(source), str(dest), [Segment(1.0, 2.0)], fade_ms=0.0)

        samples, _, _, _ = _read(dest)
        assert samples[0] == 0, "before the segment"
        assert samples[int(2.5 * RATE)] == 0, "after the segment"

    def test_audio_inside_a_segment_survives_untouched(self, tmp_path: Path) -> None:
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=3.0, value=10000)

        write_speaker_channel(str(source), str(dest), [Segment(1.0, 2.0)], fade_ms=0.0)

        samples, _, _, _ = _read(dest)
        assert samples[int(1.5 * RATE)] == 10000

    def test_the_fade_ramps_rather_than_stepping(self, tmp_path: Path) -> None:
        """A hard cut from silence to full amplitude is a step discontinuity, audible as a
        click twice per segment."""
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=3.0, value=10000)

        write_speaker_channel(str(source), str(dest), [Segment(1.0, 2.0)], fade_ms=DEFAULT_FADE_MS)

        samples, _, _, _ = _read(dest)
        start = int(1.0 * RATE)
        fade_frames = int(DEFAULT_FADE_MS / 1000.0 * RATE)
        ramp = [samples[start + i] for i in range(fade_frames)]
        assert ramp == sorted(ramp), "the lead-in must be monotonically increasing"
        assert 0 < ramp[0] < 10000, "the first frame is attenuated but not silent"
        assert samples[start + fade_frames + 1] == 10000, "unity gain past the ramp"

    def test_the_fade_is_applied_inside_the_segment(self, tmp_path: Path) -> None:
        """So it costs a few ms of that speaker's own audio rather than leaking audio from
        the silence either side — which would put another speaker in this channel."""
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=3.0, value=10000)

        write_speaker_channel(str(source), str(dest), [Segment(1.0, 2.0)], fade_ms=DEFAULT_FADE_MS)

        samples, _, _, _ = _read(dest)
        assert samples[int(1.0 * RATE) - 1] == 0, "the frame before the segment stays silent"

    def test_eight_bit_silence_is_the_midpoint_not_zero(self, tmp_path: Path) -> None:
        """8-bit WAV is UNSIGNED with a midpoint of 128. Writing zeros produces full-scale
        negative DC — inaudible on a synthetic test tone and very audible on real audio."""
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=2.0, width=1, value=200)

        write_speaker_channel(str(source), str(dest), [Segment(0.5, 1.0)], fade_ms=0.0)

        samples, _, width, _ = _read(dest)
        assert width == 1
        assert samples[0] == 128, "silence in 8-bit is the midpoint"
        assert samples[int(0.75 * RATE)] == 200, "the segment's audio is untouched"

    def test_every_channel_of_a_stereo_frame_is_silenced(self, tmp_path: Path) -> None:
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=2.0, channels=2, value=9000)

        write_speaker_channel(str(source), str(dest), [Segment(0.5, 1.0)], fade_ms=0.0)

        samples, channels, _, _ = _read(dest)
        assert channels == 2
        assert samples[0] == 0 and samples[1] == 0

    def test_the_stats_report_merged_segments_and_speech(self, tmp_path: Path) -> None:
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=10.0)

        stats = write_speaker_channel(
            str(source), str(dest), [Segment(1.0, 2.0), Segment(5.0, 6.5)], fade_ms=0.0
        )

        assert stats.num_segments == 2
        assert stats.total_speech_sec == pytest.approx(2.5, abs=0.01)

    def test_a_segment_past_the_end_is_trimmed_not_refused(self, tmp_path: Path) -> None:
        """A segment can end a hair past the last frame after the segmenter's own rounding.
        Failing a whole asset over a sub-millisecond overhang would be worse."""
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=2.0)

        stats = write_speaker_channel(str(source), str(dest), [Segment(1.0, 2.5)], fade_ms=0.0)

        assert stats.total_speech_sec == pytest.approx(1.0, abs=0.01)

    def test_a_speaker_with_no_segments_yields_a_silent_full_length_file(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=2.0, value=10000)

        stats = write_speaker_channel(str(source), str(dest), [], fade_ms=0.0)

        samples, _, _, _ = _read(dest)
        assert len(samples) == int(2.0 * RATE)
        assert set(samples) == {0}
        assert stats.total_speech_sec == 0.0

    def test_an_unsupported_sample_width_is_refused(self, tmp_path: Path) -> None:
        """24-bit has no array typecode, and approximating it would rescale every sample."""
        source = tmp_path / "in.wav"
        with wave.open(str(source), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(3)
            handle.setframerate(RATE)
            handle.writeframes(b"\x00\x00\x00" * RATE)

        with pytest.raises(SpeakerChannelError, match="24-bit"):
            write_speaker_channel(str(source), str(tmp_path / "out.wav"), [], fade_ms=0.0)

    def test_a_file_longer_than_one_block_is_handled(self, tmp_path: Path) -> None:
        """Memory is bounded by the block size, so the block boundary is a real seam and
        a segment straddling it must survive."""
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        # _BLOCK_FRAMES is 65536; at 8 kHz this is comfortably several blocks.
        _write_tone(source, seconds=25.0, value=10000)
        straddle = Segment(7.9, 8.5)  # spans the first 65536-frame boundary

        write_speaker_channel(str(source), str(dest), [straddle], fade_ms=0.0)

        samples, _, _, _ = _read(dest)
        assert samples[int(8.2 * RATE)] == 10000, "audio across the block seam survives"
        assert samples[int(9.0 * RATE)] == 0

    def test_total_speech_never_exceeds_the_source(self, tmp_path: Path) -> None:
        """A property worth stating: the channel cannot claim more speech than exists."""
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        _write_tone(source, seconds=3.0)

        stats = write_speaker_channel(
            str(source),
            str(dest),
            [Segment(0.0, 3.0), Segment(1.0, 2.0)],
            fade_ms=0.0,
        )

        assert stats.total_speech_sec <= 3.0 + 1e-6


class TestNoAudioIsInventedOrLost:
    def test_the_union_of_all_channels_is_at_most_the_source(self, tmp_path: Path) -> None:
        """Across speakers, every frame of the source is claimed by at most one channel at
        full gain — because the segments came from a diarization that assigns one speaker
        per sentence. A frame appearing at full amplitude in two channels would mean the
        same audio was attributed to two people.
        """
        source = tmp_path / "in.wav"
        _write_tone(source, seconds=6.0, value=10000)
        rows = [
            {"start": 0.5, "end": 2.0, "speaker_id": "SPEAKER_00"},
            {"start": 3.0, "end": 4.5, "speaker_id": "SPEAKER_01"},
        ]
        grouped = group_segments(rows)

        written: dict[str, array.array] = {}
        for speaker, segments in grouped.items():
            dest = tmp_path / f"{speaker}.wav"
            write_speaker_channel(
                str(source),
                str(dest),
                merge_segments(segments, merge_gap_sec=0.5),
                fade_ms=0.0,
            )
            written[speaker], _, _, _ = _read(dest)

        loud = [sum(1 for s in samples if abs(s) > 0) for samples in written.values()]
        assert all(count > 0 for count in loud), "each speaker has audio"
        for frame in range(int(6.0 * RATE)):
            speaking = [s for s in written.values() if s[frame] != 0]
            assert len(speaking) <= 1, f"frame {frame} is loud in more than one channel"

    def test_a_speakers_own_audio_is_bit_exact_away_from_the_fades(self, tmp_path: Path) -> None:
        """Silencing must not touch the audio it keeps. A channel that rescaled the kept
        samples would be quietly lossy, and nothing downstream would notice."""
        source = tmp_path / "in.wav"
        dest = tmp_path / "out.wav"
        frames = int(4.0 * RATE)
        # A varying signal, so a constant-value test cannot pass by accident.
        samples = array.array("h", [int(8000 * math.sin(i / 40.0)) for i in range(frames)])
        with wave.open(str(source), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(samples.tobytes())

        write_speaker_channel(str(source), str(dest), [Segment(1.0, 3.0)], fade_ms=DEFAULT_FADE_MS)

        written, _, _, _ = _read(dest)
        fade_frames = int(DEFAULT_FADE_MS / 1000.0 * RATE)
        lo = int(1.0 * RATE) + fade_frames + 1
        hi = int(3.0 * RATE) - fade_frames - 1
        assert written[lo:hi] == samples[lo:hi]


class TestCompactMode:
    """m2cv6's ``channel_mode: "compact"`` — only the speaker's speech, concatenated.

    The properties worth pinning are arithmetic, because the compact file is on its OWN
    timeline and the ``time_map`` is the only thing relating it back to the asset. A map
    that does not add up is worse than no compact mode at all: it is audio that LOOKS
    alignable and is not.
    """

    def test_the_file_is_as_long_as_the_speech_plus_the_gaps(self, tmp_path: Path) -> None:
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=10.0)
        dest = tmp_path / "out.wav"

        stats, time_map = write_speaker_channel_compact(
            str(source),
            str(dest),
            [Segment(1.0, 2.0), Segment(5.0, 6.5)],
            fade_ms=0.0,
            gap_sec=0.1,
        )

        samples, channels, width, rate = _read(dest)
        frames = len(samples) // channels
        # 1.0 s + 1.5 s of speech, one 0.1 s gap between the two segments.
        assert frames == int(round(2.5 * RATE)) + int(round(0.1 * RATE))
        assert stats.num_segments == 2
        assert stats.total_speech_sec == pytest.approx(2.5, abs=1e-6)
        # The SOURCE's duration, not the compact file's: a consumer comparing the two is
        # how compaction is detected.
        assert stats.source_duration_sec == pytest.approx(10.0, abs=1e-6)
        assert len(time_map) == 2

    def test_the_time_map_positions_are_where_the_audio_actually_is(self, tmp_path: Path) -> None:
        """The load-bearing claim. Each entry's compact span must be the byte range the
        writer really wrote, or the map silently mis-locates every word."""
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=10.0)
        dest = tmp_path / "out.wav"

        _, time_map = write_speaker_channel_compact(
            str(source),
            str(dest),
            [Segment(1.0, 2.0), Segment(5.0, 6.5)],
            fade_ms=0.0,
            gap_sec=0.1,
        )

        first, second = time_map
        assert first.original_start == pytest.approx(1.0)
        assert first.original_end == pytest.approx(2.0)
        assert first.compact_start == pytest.approx(0.0)
        assert first.compact_end == pytest.approx(1.0)

        # The second segment starts after the first plus exactly one gap.
        assert second.compact_start == pytest.approx(1.1)
        assert second.compact_end == pytest.approx(2.6)
        # Its length is preserved in both timelines — compaction moves audio, never
        # stretches it.
        assert (second.compact_end - second.compact_start) == pytest.approx(
            second.original_end - second.original_start
        )

    def test_every_segment_keeps_its_duration_in_both_timelines(self, tmp_path: Path) -> None:
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=30.0)
        dest = tmp_path / "out.wav"

        _, time_map = write_speaker_channel_compact(
            str(source),
            str(dest),
            [Segment(0.5, 1.25), Segment(4.0, 9.0), Segment(20.0, 20.3)],
            fade_ms=0.0,
            gap_sec=0.1,
        )

        for entry in time_map:
            assert (entry.compact_end - entry.compact_start) == pytest.approx(
                entry.original_end - entry.original_start, abs=1.0 / RATE
            )

    def test_the_gap_is_silence_in_the_formats_own_terms(self, tmp_path: Path) -> None:
        """8-bit WAV is UNSIGNED with a midpoint of 128, so zeros are full-scale negative
        DC rather than silence — inaudible in a test on a synthetic tone, very audible on
        real audio."""
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=10.0, width=1, value=200)
        dest = tmp_path / "out.wav"

        _, time_map = write_speaker_channel_compact(
            str(source),
            str(dest),
            [Segment(1.0, 2.0), Segment(5.0, 6.0)],
            fade_ms=0.0,
            gap_sec=0.1,
        )

        samples, channels, _, _ = _read(dest)
        gap_start = int(round(time_map[0].compact_end * RATE))
        gap_end = int(round(time_map[1].compact_start * RATE))
        assert gap_end > gap_start
        assert set(samples[gap_start * channels : gap_end * channels]) == {128}

    def test_the_speech_itself_is_unmodified_without_a_fade(self, tmp_path: Path) -> None:
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=10.0, value=12345)
        dest = tmp_path / "out.wav"

        _, time_map = write_speaker_channel_compact(
            str(source), str(dest), [Segment(2.0, 4.0)], fade_ms=0.0, gap_sec=0.1
        )

        samples, channels, _, _ = _read(dest)
        start = int(round(time_map[0].compact_start * RATE))
        end = int(round(time_map[0].compact_end * RATE))
        assert set(samples[start * channels : end * channels]) == {12345}

    def test_a_fade_ramps_at_each_segments_own_edges(self, tmp_path: Path) -> None:
        """The cuts are guaranteed here — the silence between segments is discarded — so a
        hard edge would click on every join."""
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=10.0, value=1000)
        dest = tmp_path / "out.wav"

        _, time_map = write_speaker_channel_compact(
            str(source),
            str(dest),
            [Segment(1.0, 3.0), Segment(5.0, 7.0)],
            fade_ms=10.0,
            gap_sec=0.1,
        )

        samples, channels, _, _ = _read(dest)
        for entry in time_map:
            first = int(round(entry.compact_start * RATE))
            last = int(round(entry.compact_end * RATE)) - 1
            assert 0 < samples[first * channels] < 1000
            assert 0 < samples[last * channels] < 1000
        # And the middle of a segment is at full gain.
        middle = int(round(((time_map[0].compact_start + time_map[0].compact_end) / 2) * RATE))
        assert samples[middle * channels] == 1000

    def test_no_gap_is_inserted_before_the_first_segment(self, tmp_path: Path) -> None:
        """Leading silence would offset the whole map by one gap."""
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=10.0)
        dest = tmp_path / "out.wav"

        _, time_map = write_speaker_channel_compact(
            str(source), str(dest), [Segment(3.0, 4.0)], fade_ms=0.0, gap_sec=0.5
        )
        assert time_map[0].compact_start == 0.0

    def test_overlapping_segments_are_coalesced_not_double_written(self, tmp_path: Path) -> None:
        """Same reason the aligned writer coalesces: summing overlapping spans
        double-counts the speech, and here it would also duplicate the audio."""
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=10.0)
        dest = tmp_path / "out.wav"

        stats, time_map = write_speaker_channel_compact(
            str(source),
            str(dest),
            [Segment(1.0, 3.0), Segment(2.0, 4.0)],
            fade_ms=0.0,
            gap_sec=0.1,
        )

        assert len(time_map) == 1
        assert stats.total_speech_sec == pytest.approx(3.0, abs=1e-6)

    def test_no_segments_yields_an_empty_file_and_an_empty_map(self, tmp_path: Path) -> None:
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=5.0)
        dest = tmp_path / "out.wav"

        stats, time_map = write_speaker_channel_compact(
            str(source), str(dest), [], fade_ms=0.0, gap_sec=0.1
        )

        samples, channels, _, _ = _read(dest)
        assert len(samples) == 0
        assert time_map == []
        assert stats.num_segments == 0
        assert stats.total_speech_sec == 0.0

    def test_a_zero_gap_concatenates_directly(self, tmp_path: Path) -> None:
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=10.0)
        dest = tmp_path / "out.wav"

        _, time_map = write_speaker_channel_compact(
            str(source),
            str(dest),
            [Segment(1.0, 2.0), Segment(5.0, 6.0)],
            fade_ms=0.0,
            gap_sec=0.0,
        )
        assert time_map[1].compact_start == pytest.approx(time_map[0].compact_end)

    def test_a_negative_gap_is_refused(self, tmp_path: Path) -> None:
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=5.0)

        with pytest.raises(SpeakerChannelError, match="negative"):
            write_speaker_channel_compact(
                str(source), str(tmp_path / "out.wav"), [Segment(1.0, 2.0)], gap_sec=-0.1
            )

    def test_it_preserves_the_sources_geometry(self, tmp_path: Path) -> None:
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=6.0, channels=2, width=2)
        dest = tmp_path / "out.wav"

        write_speaker_channel_compact(
            str(source), str(dest), [Segment(1.0, 2.0)], fade_ms=0.0, gap_sec=0.1
        )

        _, channels, width, rate = _read(dest)
        assert (channels, width, rate) == (2, 2, RATE)

    def test_a_segment_past_the_end_is_clamped_not_fatal(self, tmp_path: Path) -> None:
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=3.0)
        dest = tmp_path / "out.wav"

        stats, time_map = write_speaker_channel_compact(
            str(source), str(dest), [Segment(2.0, 9.0)], fade_ms=0.0, gap_sec=0.1
        )

        assert time_map[0].original_end == pytest.approx(3.0)
        assert stats.total_speech_sec == pytest.approx(1.0, abs=1e-6)

    def test_the_payload_keys_are_m2cv6s(self, tmp_path: Path) -> None:
        """Published in the manifest and read by consumers, so the names are contract."""
        source = tmp_path / "src.wav"
        _write_tone(source, seconds=5.0)

        _, time_map = write_speaker_channel_compact(
            str(source), str(tmp_path / "out.wav"), [Segment(1.0, 2.0)], gap_sec=0.1
        )

        assert set(time_map[0].to_payload()) == {
            "original_start",
            "original_end",
            "compact_start",
            "compact_end",
        }
