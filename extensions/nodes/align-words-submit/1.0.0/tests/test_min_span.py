"""No planned span may be short enough for the image to refuse on its derived stride.

wav2vec2's feature extractor strides 320 samples, and the image sanity-checks the stride it
DERIVES from the graph's own shapes (``samples / frames``) against that nominal value with a
tolerance of 8. The derived value runs HIGH on short inputs because the final frame is partial,
so it approaches 320 from above as the input grows — and below roughly 1.7 s it exceeds 328 and
the whole bundle is refused.

Measured, not theorised. A 61-minute run failed alignment on exactly this:

    derived stride 332.8 samples/frame is not within 8 of wav2vec2's nominal 320:
    9984 samples produced 30 frames

9984 samples is 0.624 s — one short trailing cue that the grouping loop left as its own span.
It is a LATENT limit that a longer asset merely makes likely: the 20-minute run's 78 cues
happened not to leave a short remainder, the 61-minute run's 261 cues did.

"""

from __future__ import annotations

import handler as h
import pytest

#: wav2vec2's nominal stride and the image's tolerance, restated from
#: ``extensions/images/onnx-audio-inference/1.0.0/src/align.py``.
NOMINAL = 320
TOLERANCE = 8
SAMPLE_RATE = 16000

#: Effective receptive-field constant, SOLVED from the observed failure rather than assumed:
#: 9984 samples produced 30 frames, so 9984 - 29 * 320 = 704.
RECEPTIVE_FIELD = 704


def derived_stride(seconds: float) -> float:
    """The stride the image would derive for a crop of this length."""
    samples = int(seconds * SAMPLE_RATE)
    frames = (samples - RECEPTIVE_FIELD) // NOMINAL + 1
    assert frames > 0, f"{seconds}s produces no frames at all"
    return samples / frames


def _cue(start: float, end: float, text: str) -> dict:
    """A segment-plane row in the shape ``transcribe-speech`` emits: OTIO + payload.label."""
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1},
            "duration": {"value": end - start, "rate": 1},
        },
        "payload": {"label": text},
    }


class TestTheModelOfTheImagesGuard:
    """Anchor the arithmetic to the real failure before using it to justify a constant."""

    def test_it_reproduces_the_observed_refusal(self) -> None:
        stride = derived_stride(9984 / SAMPLE_RATE)
        assert round(stride, 1) == 332.8
        assert abs(stride - NOMINAL) > TOLERANCE, "0.624s must be refused, as it was in prod"

    def test_the_chosen_minimum_clears_the_tolerance(self) -> None:
        stride = derived_stride(h.MIN_SPAN_SECONDS)
        assert abs(stride - NOMINAL) <= TOLERANCE, (
            f"MIN_SPAN_SECONDS={h.MIN_SPAN_SECONDS} derives a stride of {stride:.1f}, outside "
            f"the image's tolerance of {TOLERANCE} around {NOMINAL}"
        )

    def test_the_minimum_has_real_margin(self) -> None:
        """Just clearing it is not enough — the constant should not be at the boundary."""
        assert abs(derived_stride(h.MIN_SPAN_SECONDS) - NOMINAL) <= TOLERANCE - 3

    @pytest.mark.parametrize("seconds", [0.2, 0.624, 1.0, 1.5])
    def test_lengths_below_the_minimum_would_be_refused(self, seconds: float) -> None:
        assert seconds < h.MIN_SPAN_SECONDS
        assert abs(derived_stride(seconds) - NOMINAL) > TOLERANCE


class TestNoPlannedSpanIsTooShort:
    def test_a_short_trailing_cue_is_absorbed_backwards(self) -> None:
        """The exact shape that failed: a long span then one 0.6s remainder."""
        cues = [_cue(0.0, 40.0, "the long part"), _cue(80.0, 80.624, "and")]
        spans = h.plan_transcript_spans(cues, span_seconds=60.0)

        assert len(spans) == 1
        assert spans[0]["end"] == 80.624
        assert spans[0]["transcript"] == "the long part and"

    def test_a_short_leading_cue_is_absorbed_forwards(self) -> None:
        """It has no predecessor, so it must take the next span instead."""
        cues = [_cue(0.0, 0.5, "hi"), _cue(20.0, 50.0, "the long part")]
        spans = h.plan_transcript_spans(cues, span_seconds=60.0)

        assert len(spans) == 1
        assert spans[0]["start"] == 0.0
        assert spans[0]["transcript"] == "hi the long part"

    def test_a_leading_short_cue_is_widened_when_merging_would_break_the_ceiling(self) -> None:
        """Coalescing must not trade a stride refusal for a per-pass refusal.

        0.0-0.5 merged into a span ending at 140 would be a 140s crop against the image's
        120s per-pass ceiling, so the head is widened in place and both spans survive.
        """
        cues = [_cue(0.0, 0.5, "hi"), _cue(100.0, 140.0, "the long part")]
        spans = h.plan_transcript_spans(cues, span_seconds=60.0)

        assert len(spans) == 2
        assert spans[0]["end"] - spans[0]["start"] == pytest.approx(h.MIN_SPAN_SECONDS)
        assert spans[0]["transcript"] == "hi"
        assert all((s["end"] - s["start"]) <= h.MAX_SINGLE_PASS_SECONDS for s in spans)

    def test_a_lone_short_cue_is_widened_rather_than_refused(self) -> None:
        """Nothing to merge with, so the crop grows — the same remedy the ASR path applies."""
        spans = h.plan_transcript_spans([_cue(10.0, 10.624, "word")], span_seconds=60.0)

        assert len(spans) == 1
        assert spans[0]["start"] == 10.0
        assert spans[0]["end"] - spans[0]["start"] == pytest.approx(h.MIN_SPAN_SECONDS)
        assert spans[0]["transcript"] == "word"

    def test_the_concatenated_transcript_is_unchanged(self) -> None:
        """What keeps the submitted digest meaningful — no words gained or lost."""
        cues = [
            _cue(0.0, 30.0, "alpha"),
            _cue(31.0, 55.0, "beta"),
            _cue(100.0, 130.0, "gamma"),
            _cue(200.0, 200.4, "delta"),
        ]
        spans = h.plan_transcript_spans(cues, span_seconds=60.0)

        assert " ".join(s["transcript"] for s in spans) == "alpha beta gamma delta"

    def test_every_span_of_a_realistic_long_transcript_clears_the_minimum(self) -> None:
        """261 cues over an hour, deliberately including sub-second fragments."""
        cues = []
        t = 1.0
        for index in range(261):
            length = 0.3 if index % 17 == 0 else 8.0
            cues.append(_cue(t, t + length, f"cue{index}"))
            t += length + 4.0
        spans = h.plan_transcript_spans(cues, span_seconds=60.0)

        assert spans
        short = [
            (s["start"], s["end"]) for s in spans if s["end"] - s["start"] < h.MIN_SPAN_SECONDS
        ]
        assert short == [], f"spans below the minimum would be refused by the image: {short}"

    def test_absorbing_keeps_spans_within_the_images_per_pass_ceiling(self) -> None:
        """A coalesced span grows, and must not grow past what one pass can encode."""
        cues = [_cue(0.0, 59.0, "long"), _cue(59.5, 60.0, "tail")]
        spans = h.plan_transcript_spans(cues, span_seconds=60.0)

        assert all((s["end"] - s["start"]) <= h.MAX_SINGLE_PASS_SECONDS for s in spans), (
            "a coalesced span exceeded the image's per-pass ceiling"
        )

    def test_spans_stay_in_time_order_and_do_not_overlap(self) -> None:
        cues = [_cue(i * 20.0, i * 20.0 + 15.0, f"c{i}") for i in range(12)]
        cues.append(_cue(500.0, 500.2, "fragment"))
        spans = h.plan_transcript_spans(cues, span_seconds=60.0)

        for earlier, later in zip(spans, spans[1:], strict=False):
            assert earlier["end"] <= later["start"], f"{earlier} overlaps {later}"

    def test_no_cues_still_returns_no_spans(self) -> None:
        assert h.plan_transcript_spans([], span_seconds=60.0) == []
