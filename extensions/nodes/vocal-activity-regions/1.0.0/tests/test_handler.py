"""Tests for vocal-activity-regions.

Every case here is a failure mode the node exists to prevent, not a restatement of the
implementation. The node's whole purpose is that a transcription window begins and ends where
nobody is singing, so the tests are about where boundaries land.
"""

from __future__ import annotations

import math
import pathlib
import struct
import sys
import wave

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

import handler as h  # noqa: E402

FRAME = h.FRAME_MS


def frames(*runs: tuple[float, int]) -> list[float]:
    """Build an energy series from ``(level, frame_count)`` runs."""
    out: list[float] = []
    for level, count in runs:
        out.extend([level] * count)
    return out


def ms(frame_count: int) -> int:
    return frame_count * FRAME


class TestSilenceIsReportedAsSilence:
    def test_all_silent_audio_yields_no_spans(self):
        # NOT one span covering everything: an empty list already means "no detector ran"
        # to the transcriber, so returning the whole file would make silence and
        # no-detection indistinguishable.
        assert h.compute_regions(frames((0.0, 200))) == []

    def test_empty_input_yields_no_spans(self):
        assert h.compute_regions([]) == []

    def test_a_threshold_above_the_loudest_frame_yields_no_spans(self):
        # Reachable only when silenceRatio > 1.0, since the loudest frame otherwise always
        # clears its own relative threshold. Still has to report silence as silence rather
        # than fall back to one whole-file span, for the same reason as above.
        assert h.compute_regions(frames((0.5, 100)), silence_ratio=1.5) == []

    def test_a_single_loud_frame_is_dropped_as_too_brief(self):
        # A click or a cymbal bleeding through the separation. Transcribing it invites a
        # hallucinated word carrying a confident timestamp.
        regions = h.compute_regions(frames((0.0, 50), (1.0, 1), (0.0, 50)))

        assert regions == []


class TestBoundariesFollowThePhrases:
    def test_one_sustained_phrase_is_one_span(self):
        regions = h.compute_regions(frames((0.0, 25), (1.0, 100), (0.0, 25)))

        assert len(regions) == 1

    def test_a_long_gap_splits_the_span(self):
        # An instrumental rest between verse and chorus is a real boundary.
        gap = int((h.DEFAULT_MERGE_GAP_MS / FRAME) * 3)
        # Phrases longer than the minimum decoder window, so this tests the gap alone and not
        # the widening floor (which merges phrases too short to stand as their own window).
        regions = h.compute_regions(frames((1.0, 400), (0.0, gap), (1.0, 400)))

        assert len(regions) == 2

    def test_a_breath_does_not_split_the_span(self):
        # The failure this guards: splitting on a breath produces two windows whose halves
        # each begin mid-sentence, which is exactly what makes the decoder loop.
        breath = max(1, int((h.DEFAULT_MERGE_GAP_MS / FRAME) / 2))
        regions = h.compute_regions(frames((1.0, 100), (0.0, breath), (1.0, 100)))

        assert len(regions) == 1

    def test_fragments_either_side_of_a_breath_merge_before_the_length_filter(self):
        # Two 200 ms fragments split by a 100 ms breath are one 500 ms phrase. Filtering by
        # length first would discard both and lose the line entirely.
        short = max(1, int(200 / FRAME))
        breath = max(1, int(100 / FRAME))
        regions = h.compute_regions(frames((1.0, short), (0.0, breath), (1.0, short)))

        assert len(regions) == 1


class TestSpansStayInsideWhispersWindow:
    def test_a_span_longer_than_the_ceiling_is_split(self):
        # Left whole, the runner would chunk it at fixed offsets and reintroduce the
        # arbitrary cut this node removes.
        long_frames = int((h.DEFAULT_MAX_SPAN_SECONDS + 20) * 1000 / FRAME)
        regions = h.compute_regions(frames((1.0, long_frames)))

        assert len(regions) > 1
        assert all(
            r["endMs"] - r["startMs"] <= h.DEFAULT_MAX_SPAN_SECONDS * 1000 + FRAME for r in regions
        )

    def test_the_split_lands_at_the_quietest_point_not_the_midpoint(self):
        # The point of the node is that cuts land where nobody is singing. A span this long
        # has no gap wide enough to have split it, but there is still a least-bad moment.
        span = int((h.DEFAULT_MAX_SPAN_SECONDS + 10) * 1000 / FRAME)
        quiet_at = int(span * 0.75)
        energies = frames((1.0, quiet_at), (0.05, 3), (1.0, span - quiet_at - 3))

        regions = h.compute_regions(energies)
        boundaries = {r["startMs"] for r in regions[1:]}
        quiet_ms = quiet_at * FRAME
        midpoint_ms = (span // 2) * FRAME

        nearest = min(boundaries, key=lambda b: abs(b - quiet_ms))
        assert abs(nearest - quiet_ms) < abs(nearest - midpoint_ms)


class TestTheOutputIsInAssetTime:
    def test_the_offset_is_applied_to_every_span(self):
        offset = 45_000
        plain = h.compute_regions(frames((0.0, 20), (1.0, 100), (0.0, 20)))
        shifted = h.compute_regions(frames((0.0, 20), (1.0, 100), (0.0, 20)), offset_ms=offset)

        assert [r["startMs"] + offset for r in plain] == [r["startMs"] for r in shifted]
        assert [r["endMs"] + offset for r in plain] == [r["endMs"] for r in shifted]

    def test_the_offset_is_applied_once_not_twice(self):
        # A double-applied offset is invisible in the output — the cues simply sit at the
        # wrong time — which is why the arithmetic happens in exactly one place.
        offset = 30_000
        regions = h.compute_regions(frames((0.0, 10), (1.0, 50)), offset_ms=offset, total_ms=1200)

        assert regions[0]["startMs"] < offset + 1200


class TestEdgesArePaddedButNeverOutOfRange:
    def test_a_span_is_padded_on_both_edges(self):
        # A sung onset ramps up from under the threshold, so a boundary exactly at the
        # crossing clips the first consonant.
        lead_in = 40
        regions = h.compute_regions(frames((0.0, lead_in), (1.0, 60), (0.0, 40)), pad_ms=200)

        assert regions[0]["startMs"] < ms(lead_in)

    def test_padding_cannot_produce_a_negative_start(self):
        regions = h.compute_regions(frames((1.0, 60), (0.0, 40)), pad_ms=5_000)

        assert regions[0]["startMs"] >= 0

    def test_padding_cannot_run_past_the_audio(self):
        total = 2_000
        regions = h.compute_regions(frames((0.0, 10), (1.0, 60)), total_ms=total, pad_ms=5_000)

        assert all(r["endMs"] <= total for r in regions)


class TestTheThresholdIsRelativeToTheStem:
    def test_a_quiet_stem_is_still_segmented(self):
        # Absolute dBFS would be right for one track and wrong for the next: a stem's level
        # depends on the mix and on the separator.
        loud = h.compute_regions(frames((0.0, 20), (1.0, 80), (0.0, 20)))
        quiet = h.compute_regions(frames((0.0, 20), (0.01, 80), (0.0, 20)))

        assert quiet == loud

    def test_energy_is_rms_so_one_clipped_sample_is_not_a_phrase(self):
        rate = 16_000
        frame_len = int(rate * FRAME / 1000)
        spike = [0] * frame_len
        spike[0] = 32_767
        energies = h.frame_energies(spike, sample_rate=rate)

        # One full-scale sample in an otherwise silent frame must not read as full energy.
        assert energies[0] < 32_767 / 4

    def test_frame_energy_of_a_constant_tone_is_its_amplitude(self):
        rate = 16_000
        amplitude = 1000
        samples = [amplitude] * (rate // 10)
        energies = h.frame_energies(samples, sample_rate=rate)

        assert all(math.isclose(e, amplitude, rel_tol=1e-6) for e in energies)


class TestConfigurationChangesBehaviour:
    def test_the_ratio_decides_whether_a_quiet_phrase_counts_as_singing(self):
        # The threshold is relative to the LOUDEST frame, so a uniform signal is detected at
        # any ratio — the ratio only matters when levels differ. A loud phrase and a much
        # quieter one, far enough apart not to merge: a high ratio keeps only the loud one,
        # a low ratio admits both.
        gap = int((h.DEFAULT_MERGE_GAP_MS / FRAME) * 3)
        energies = frames((1.0, 400), (0.0, gap), (0.05, 400))

        strict = h.compute_regions(energies, silence_ratio=0.5)
        permissive = h.compute_regions(energies, silence_ratio=0.01)

        assert len(strict) == 1
        assert len(permissive) == 2

    def test_a_wider_merge_gap_joins_phrases_a_narrow_one_separates(self):
        gap = int(1_000 / FRAME)
        energies = frames((1.0, 400), (0.0, gap), (1.0, 400))

        assert len(h.compute_regions(energies, merge_gap_ms=400)) == 2
        assert len(h.compute_regions(energies, merge_gap_ms=1_500)) == 1


class FakeS3Client:
    """Writes a real WAV wherever the handler asks for one.

    Deliberately records the (bucket, key) it was called with: the handler has to split the
    s3:// URI correctly, and a URI passed through unsplit would still "work" against a mock
    that ignored its arguments.
    """

    def __init__(self, samples: list[int], *, rate: int = 16_000, channels: int = 1):
        self.samples = samples
        self.rate = rate
        self.channels = channels
        self.calls: list[tuple[str, str, str]] = []

    def download_file(self, bucket: str, key: str, local_path: str) -> None:
        self.calls.append((bucket, key, local_path))
        with wave.open(local_path, "wb") as out:
            out.setnchannels(self.channels)
            out.setsampwidth(2)
            out.setframerate(self.rate)
            out.writeframes(struct.pack(f"<{len(self.samples)}h", *self.samples))


class FakeS3:
    def __init__(self, client: FakeS3Client):
        self.client = client


class FakeCtx:
    def __init__(self, client: FakeS3Client, config: dict | None = None):
        self.s3 = FakeS3(client)
        self.config = config or {}
        self.correlation_id = "corr-test"


def sung(seconds: float, *, rate: int = 16_000, level: int = 8000) -> list[int]:
    """A crude buzz — alternating sign so RMS is `level` and it is not DC."""
    count = int(seconds * rate)
    return [level if i % 2 == 0 else -level for i in range(count)]


def silent(seconds: float, *, rate: int = 16_000) -> list[int]:
    return [0] * int(seconds * rate)


def call_handler(ctx, data: dict) -> h.NodeOutput:
    """Invoke the undecorated handler; the decorator wraps the Lambda protocol, not logic."""
    return h.handler.__wrapped__(ctx, h.NodeInput(data=data))


class TestHandlerWiring:
    def test_it_reads_the_asr_derivative_from_upstream_and_emits_regions(self):
        # The key contract: `regions` is exactly what lyrics-transcribe-submit already looks
        # for on upstream data, so this node needs no wiring beyond an edge.
        client = FakeS3Client(silent(0.5) + sung(3.0) + silent(0.5))
        ctx = FakeCtx(client)

        out = call_handler(
            ctx,
            {"asr_derivative": {"uri": "s3://derived-bucket/tenant/x/asr-16k-mono.wav"}},
        )

        assert out.data["regions"]
        assert out.data["region_count"] == len(out.data["regions"])
        assert all({"startMs", "endMs"} == set(r) for r in out.data["regions"])

    def test_it_splits_the_s3_uri_into_bucket_and_key(self):
        client = FakeS3Client(sung(1.0))
        ctx = FakeCtx(client)

        call_handler(ctx, {"asr_derivative": {"uri": "s3://my-bucket/a/b/c.wav"}})

        bucket, key, _ = client.calls[0]
        assert bucket == "my-bucket"
        assert key == "a/b/c.wav"

    def test_config_audio_uri_overrides_the_upstream_one(self):
        client = FakeS3Client(sung(1.0))
        ctx = FakeCtx(client, {"audioS3Uri": "s3://override/o.wav"})

        call_handler(ctx, {"asr_derivative": {"uri": "s3://upstream/u.wav"}})

        assert client.calls[0][0] == "override"

    def test_a_missing_audio_uri_fails_loudly_rather_than_emitting_no_regions(self):
        # Silently returning [] would read downstream as "no detector ran" and fall back to
        # 30 s windows — the pipeline would look like it worked and change nothing.
        ctx = FakeCtx(FakeS3Client(sung(1.0)))

        with pytest.raises(ValueError, match="s3://"):
            call_handler(ctx, {"asr_derivative": {}})

    def test_a_non_s3_uri_is_rejected(self):
        ctx = FakeCtx(FakeS3Client(sung(1.0)))

        with pytest.raises(ValueError, match="s3://"):
            call_handler(ctx, {"uri": "https://example.com/a.wav"})

    def test_an_instrumental_stem_yields_no_regions(self):
        # A track with no vocals must not produce a span. Reporting one would send the
        # transcriber at silence and invite a hallucinated line.
        client = FakeS3Client(silent(4.0))
        ctx = FakeCtx(client)

        out = call_handler(ctx, {"asr_derivative": {"uri": "s3://b/k.wav"}})

        assert out.data["regions"] == []
        assert out.data["voiced_ms"] == 0

    def test_the_offset_reaches_the_output(self):
        client = FakeS3Client(silent(0.2) + sung(2.0))
        ctx = FakeCtx(client, {"offsetMs": 60_000})

        out = call_handler(ctx, {"asr_derivative": {"uri": "s3://b/k.wav"}})

        assert out.data["regions"][0]["startMs"] >= 60_000

    def test_a_stereo_file_is_mixed_down_rather_than_misread(self):
        # Read as mono, a stereo file has every second sample land in the wrong frame and the
        # energies become meaningless with nothing reporting it.
        mono_seconds = 2.0
        interleaved = []
        for value in sung(mono_seconds):
            interleaved.extend([value, value])
        client = FakeS3Client(interleaved, channels=2)
        ctx = FakeCtx(client)

        out = call_handler(ctx, {"asr_derivative": {"uri": "s3://b/k.wav"}})

        assert out.data["total_ms"] == pytest.approx(mono_seconds * 1000, abs=40)

    def test_an_8_bit_file_is_rejected_with_a_clear_message(self):
        class EightBit(FakeS3Client):
            def download_file(self, _bucket, _key, local_path):
                with wave.open(local_path, "wb") as out:
                    out.setnchannels(1)
                    out.setsampwidth(1)
                    out.setframerate(16_000)
                    out.writeframes(b"\x80" * 1000)

        ctx = FakeCtx(EightBit([]))

        with pytest.raises(ValueError, match="16-bit"):
            call_handler(ctx, {"asr_derivative": {"uri": "s3://b/k.wav"}})

    def test_coverage_is_reported_for_observability(self):
        client = FakeS3Client(silent(1.0) + sung(2.0) + silent(1.0))
        ctx = FakeCtx(client)

        out = call_handler(ctx, {"asr_derivative": {"uri": "s3://b/k.wav"}})

        assert 0 < out.data["voiced_ms"] <= out.data["total_ms"]
        assert out.data["total_ms"] == pytest.approx(4000, abs=60)


class TestSpansAreLongEnoughToBeADecoderWindow:
    """The regression that made this floor necessary.

    Whisper pads anything shorter than its 30 s window with silence. A 1 s span therefore
    arrives as 1 s of singing and 29 s of nothing, and a near-empty window is the same
    hallucination trigger this node exists to remove — so short spans made the metric worse,
    not better, until they were widened.
    """

    def test_a_short_phrase_is_widened_to_the_minimum_window(self):
        energies = frames((0.0, 100), (1.0, 30), (0.0, 400))  # 600 ms of singing

        regions = h.compute_regions(energies, min_window_ms=6_000)

        assert regions[0]["endMs"] - regions[0]["startMs"] >= 6_000

    def test_a_short_phrase_is_widened_not_dropped(self):
        # Dropping would lose a real sung line. The audio around a phrase is instrumental the
        # decoder will not transcribe, so widening costs nothing.
        energies = frames((0.0, 100), (1.0, 30), (0.0, 400))

        assert len(h.compute_regions(energies, min_window_ms=6_000)) == 1

    def test_widening_stays_inside_the_audio(self):
        total = 4_000
        energies = frames((0.0, 5), (1.0, 30), (0.0, 5))

        regions = h.compute_regions(energies, total_ms=total, min_window_ms=20_000)

        assert all(r["startMs"] >= 0 and r["endMs"] <= total for r in regions)

    def test_a_phrase_at_the_very_start_still_reaches_the_floor(self):
        # It cannot borrow from before itself, so the deficit has to come from after — a
        # symmetric-only widening would leave this span short.
        energies = frames((1.0, 20), (0.0, 400))

        regions = h.compute_regions(energies, min_window_ms=6_000)

        assert regions[0]["endMs"] - regions[0]["startMs"] >= 6_000

    def test_a_phrase_at_the_very_end_still_reaches_the_floor(self):
        energies = frames((0.0, 400), (1.0, 20))

        regions = h.compute_regions(energies, min_window_ms=6_000)

        assert regions[-1]["endMs"] - regions[-1]["startMs"] >= 6_000

    def test_spans_that_overlap_after_widening_are_merged(self):
        # Overlapping spans hand the same audio to the decoder twice, which duplicates cues
        # instead of improving them.
        gap = int((h.DEFAULT_MERGE_GAP_MS / FRAME) * 2)
        energies = frames((1.0, 20), (0.0, gap), (1.0, 20))

        regions = h.compute_regions(energies, min_window_ms=10_000)

        assert all(
            regions[i]["endMs"] <= regions[i + 1]["startMs"] for i in range(len(regions) - 1)
        )

    def test_no_two_spans_ever_overlap(self):
        energies = frames(
            (1.0, 20), (0.0, 40), (1.0, 15), (0.0, 50), (1.0, 25), (0.0, 30), (1.0, 10)
        )

        regions = h.compute_regions(energies, min_window_ms=8_000)

        assert all(
            regions[i]["endMs"] <= regions[i + 1]["startMs"] for i in range(len(regions) - 1)
        )

    def test_a_long_phrase_is_left_alone(self):
        # The floor must not disturb spans that are already a sane window.
        energies = frames((0.0, 20), (1.0, 600), (0.0, 20))

        widened = h.compute_regions(energies, min_window_ms=6_000)
        without = h.compute_regions(energies, min_window_ms=0)

        assert widened == without

    def test_the_ceiling_still_holds_after_widening(self):
        # Widening then merging could in principle push a span past Whisper's window.
        energies = frames(*[(1.0, 15), (0.0, 20)] * 12)

        regions = h.compute_regions(energies, min_window_ms=10_000)

        assert all(
            r["endMs"] - r["startMs"] <= h.DEFAULT_MAX_SPAN_SECONDS * 1000 + FRAME for r in regions
        )


class TestTheWindowFloorOverridesGapSplittingForShortPhrases:
    """Pinning an interaction found by running this, not one designed up front.

    Two short phrases separated by a real gap get merged, because widening each to a usable
    window makes them overlap. That is the right outcome — one 7 s window containing two
    phrases and the gap between them is a better thing to hand a decoder than two windows
    that are each mostly silence — but it does mean the gap boundary is lost, so it belongs in
    a test rather than being rediscovered later as a surprise.
    """

    def test_two_short_phrases_across_a_real_gap_become_one_window(self):
        gap = int((h.DEFAULT_MERGE_GAP_MS / FRAME) * 3)
        energies = frames((0.0, 20), (1.0, 60), (0.0, gap), (1.0, 60), (0.0, 20))

        merged = h.compute_regions(energies, min_window_ms=6_000)
        unmerged = h.compute_regions(energies, min_window_ms=0)

        assert len(unmerged) == 2
        assert len(merged) == 1

    def test_the_same_gap_still_splits_two_long_phrases(self):
        gap = int((h.DEFAULT_MERGE_GAP_MS / FRAME) * 3)
        energies = frames((1.0, 400), (0.0, gap), (1.0, 400))

        assert len(h.compute_regions(energies, min_window_ms=6_000)) == 2

    def test_a_widened_phrase_sits_near_the_middle_of_its_window(self):
        # Widening forward only would reach the floor just as well, but it would put the
        # phrase at the window's leading edge with all the context after it. Centring gives
        # the decoder lead-in as well as lead-out, which is the point of widening at all.
        lead_in = 250  # 5 s of silence before the phrase, so there is room on both sides
        energies = frames((0.0, lead_in), (1.0, 30), (0.0, 400))

        region = h.compute_regions(energies, min_window_ms=6_000)[0]
        phrase_mid = (lead_in * FRAME) + (30 * FRAME) // 2
        window_mid = (region["startMs"] + region["endMs"]) // 2

        assert abs(phrase_mid - window_mid) < 1_500

    def test_splitting_a_long_span_never_carves_out_a_sliver(self):
        # The split step runs AFTER widening and so can undo it: a cut near an edge produces a
        # piece below the floor, which is the mostly-silence window the floor exists to
        # prevent. Found on an asset whose singing is nearly continuous — widening merged it
        # into one long span and the split then produced a 0.7 s piece.
        floor = 6_000
        span = int((h.DEFAULT_MAX_SPAN_SECONDS * 3) * 1000 / FRAME)
        # Quietest point deliberately close to the start, where a naive margin would cut.
        energies = frames((1.0, 20), (0.02, 4), (1.0, span))

        regions = h.compute_regions(energies, min_window_ms=floor)

        assert len(regions) > 1, "expected the ceiling to force at least one split"
        assert all(r["endMs"] - r["startMs"] >= floor for r in regions)

    def test_every_span_is_at_least_the_floor_on_continuous_singing(self):
        # Near-continuous vocals: widening merges nearly everything, so the ceiling forces
        # splits and those splits are the only thing that could breach the floor.
        energies = frames(*[(1.0, 200), (0.1, 3)] * 10)

        regions = h.compute_regions(energies, min_window_ms=6_000)

        assert min(r["endMs"] - r["startMs"] for r in regions) >= 6_000

    def test_a_configured_floor_reaches_the_split_not_just_the_widening(self):
        # Uses a floor DIFFERENT from the default on purpose. With the default the plumbing is
        # untestable: the split's own default would satisfy the assertion even if the
        # configured value never arrived, so a broken pass-through would look correct.
        floor = 11_000
        span = int((h.DEFAULT_MAX_SPAN_SECONDS * 3) * 1000 / FRAME)
        energies = frames((1.0, 20), (0.02, 4), (1.0, span))

        regions = h.compute_regions(energies, min_window_ms=floor)

        assert len(regions) > 1
        assert all(r["endMs"] - r["startMs"] >= floor for r in regions)

    @pytest.mark.parametrize("floor", [6_000, 8_000, 11_000, 14_000])
    def test_the_floor_holds_at_every_recursion_depth(self, floor):
        # A span several times the ceiling splits recursively, so the floor has to be carried
        # down each level. Quiet dips are scattered at uneven spacing so that some of them are
        # tempting cut points close to a piece edge, which is where a floor that stops being
        # passed down shows up as a short piece.
        runs: list[tuple[float, int]] = []
        for i in range(14):
            runs.append((1.0, 90 + i * 17))
            runs.append((0.02, 3))
        energies = frames(*runs)

        regions = h.compute_regions(energies, min_window_ms=floor)

        assert regions
        shortest = min(r["endMs"] - r["startMs"] for r in regions)
        assert shortest >= floor, f"floor {floor} breached by a {shortest} ms span"

    def test_the_floor_is_carried_into_the_recursive_split(self):
        """A trap laid specifically for the recursive call.

        The span is three times the ceiling, so it splits, and each half splits again. The
        deepest dip sits where the FIRST cut lands; a second, shallower dip sits 7 s from the
        start — inside what a 6 s floor would allow but outside what an 11 s floor allows. If
        the configured floor stops being passed down, the second-level split takes that 7 s dip
        and returns a 7 s piece.
        """
        floor = 11_000
        energies = frames(
            (1.0, 350),  # 0-7 s
            (0.01, 3),  # the trap: a dip at 7 s, legal under a 6 s floor only
            (1.0, 897),  # 7-25 s
            (0.05, 3),  # a legal cut point for the second-level split
            (1.0, 747),  # 25-40 s
            (0.001, 3),  # deepest dip: where the first cut lands
            (1.0, 2497),  # 40-90 s
        )

        pieces = h._split_long_span(0, 90_000, energies, max_span_ms=28_000, min_piece_ms=floor)

        assert len(pieces) > 2, "expected recursion past the first split"
        shortest = min(e - s for s, e in pieces)
        assert shortest >= floor, f"recursive split produced a {shortest} ms piece"
