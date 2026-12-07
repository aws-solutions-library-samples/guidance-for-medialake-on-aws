"""Tests for CTC forced alignment — the step that produces word timings.

WHAT THESE EXIST TO CATCH

The failure mode here is never an exception. A wrong trellis, a wrong blank id or a
wrong frame duration all return a full set of plausible, monotonic word timings that
are uniformly wrong, and downstream that surfaces as diffuse DER confusion which reads
like a clustering problem. So these tests pin the arithmetic against hand-constructed
logits where the correct answer is known by construction, rather than asserting that
output merely exists.

The synthetic-logits approach is deliberate: a fixture recorded from the real graph
would pin whatever the code did on the day it was recorded, including a bug.

"""

from __future__ import annotations

import align as align_mod
import numpy as np
import pytest

# a-z plus the pieces a wav2vec2 CTC vocabulary carries.
VOCAB = {
    "<pad>": 0,
    "<s>": 1,
    "</s>": 2,
    "<unk>": 3,
    "|": 4,
    "'": 5,
    "-": 6,
    **{chr(ord("a") + i): 7 + i for i in range(26)},
}
BLANK = 0


def one_hot_logprobs(sequence: list[int], vocab_size: int = 33) -> np.ndarray:
    """Logits that make one token overwhelmingly likely per frame."""
    frames = np.full((len(sequence), vocab_size), -20.0, dtype=np.float32)
    for frame, token in enumerate(sequence):
        frames[frame, token] = 20.0
    return frames


class TestTokenize:
    def test_words_survive_verbatim_while_alignment_uses_the_acoustic_alphabet(self):
        """The caller's output must carry the transcript's words as WRITTEN.

        Alignment can only score a-z, apostrophe and hyphen, so the ids are lowercased
        and stripped — but returning the stripped form as the word would silently
        rewrite the transcript.
        """
        ids, words, owner = align_mod.tokenize("Hello, World!", VOCAB)

        assert words == ["Hello,", "World!"]
        # hello | world  → 5 + 1 + 5 ids
        assert len(ids) == 11
        assert ids[5] == VOCAB["|"]
        assert owner[5] == -1
        assert owner[0] == 0 and owner[6] == 1

    def test_a_word_with_no_alignable_character_is_dropped_not_guessed(self):
        """`42` has nothing for a boundary to land on; a guessed time would be a lie."""
        _, words, _ = align_mod.tokenize("say 42 now", VOCAB)

        assert words == ["say", "now"]

    def test_a_transcript_with_nothing_alignable_is_refused(self):
        with pytest.raises(align_mod.AlignmentRequestError, match="no characters"):
            align_mod.tokenize("42 ... 99", VOCAB)

    def test_a_vocabulary_without_the_delimiter_is_refused(self):
        with pytest.raises(align_mod.AlignmentRequestError, match="word delimiter"):
            align_mod.tokenize("hi there", {k: v for k, v in VOCAB.items() if k != "|"})


class TestTheBlankIsReadNotAssumed:
    def test_the_blank_comes_from_the_vocabulary(self):
        assert align_mod.blank_id(VOCAB) == 0
        assert align_mod.blank_id({**VOCAB, "<pad>": 31}) == 31

    def test_a_vocabulary_with_no_pad_is_refused(self):
        with pytest.raises(align_mod.AlignmentRequestError, match="CTC blank"):
            align_mod.blank_id({k: v for k, v in VOCAB.items() if k != "<pad>"})


class TestTheTrellis:
    def test_each_frame_lands_on_the_token_it_was_built_from(self):
        targets = [VOCAB["c"], VOCAB["a"], VOCAB["t"]]
        # blank, c, a, a, t, blank — `a` held for two frames.
        frames = [BLANK, VOCAB["c"], VOCAB["a"], VOCAB["a"], VOCAB["t"], BLANK]

        path = align_mod.align_path(one_hot_logprobs(frames), targets, BLANK)

        assert path == [-1, 0, 1, 1, 2, -1]

    def test_a_doubled_letter_does_not_collapse(self):
        """The skip guard is the whole reason the extended sequence exists.

        Without it, `ll` aligns to one `l` and every subsequent word shifts earlier.
        """
        targets = [VOCAB["a"], VOCAB["l"], VOCAB["l"], VOCAB["o"]]
        frames = [VOCAB["a"], VOCAB["l"], BLANK, VOCAB["l"], VOCAB["o"]]

        path = align_mod.align_path(one_hot_logprobs(frames), targets, BLANK)

        # Both `l`s are distinct targets, separated by the blank they require.
        assert path == [0, 1, -1, 2, 3]

    def test_alignment_is_monotonic_and_covers_every_target(self):
        targets = [VOCAB[c] for c in "hello"]
        frames = [BLANK, *[VOCAB[c] for c in "hel"], BLANK, *[VOCAB[c] for c in "lo"], BLANK]

        path = align_mod.align_path(one_hot_logprobs(frames), targets, BLANK)

        assigned = [t for t in path if t >= 0]
        assert assigned == sorted(assigned), "a forced alignment cannot go backwards"
        assert set(assigned) == set(range(len(targets))), "every target must be placed"

    def test_audio_shorter_than_the_transcript_is_refused_naming_the_cause(self):
        """Silently truncating would drop the tail of the transcript."""
        targets = [VOCAB[c] for c in "unalignable"]

        with pytest.raises(align_mod.AlignmentRequestError, match="cannot hold"):
            align_mod.align_path(one_hot_logprobs([BLANK, BLANK]), targets, BLANK)

    def test_the_repeated_symbol_blank_is_counted_in_the_minimum(self):
        """`aa` needs three frames, not two — the separating blank is mandatory."""
        targets = [VOCAB["a"], VOCAB["a"]]

        with pytest.raises(align_mod.AlignmentRequestError, match="minimum 3"):
            align_mod.align_path(one_hot_logprobs([VOCAB["a"], VOCAB["a"]]), targets, BLANK)


class TestFrameDuration:
    def test_the_stride_is_derived_from_the_graphs_own_shapes(self):
        # 65.02 s at 16 kHz produced 3250 frames on the real graph.
        assert align_mod.frame_duration_seconds(1_040_254, 3250) == pytest.approx(0.02, rel=1e-3)

    def test_the_derived_value_is_returned_not_the_nominal_one(self):
        """The assertion above cannot tell the two apart, which is how the bug survived: the
        function computed the stride, used it only for the bound check, and then returned the
        nominal constant. The test name said "derived" and the number 0.02 is what BOTH produce
        on the real bundle, so nothing failed.

        A stride of 328 is inside `_STRIDE_TOLERANCE = 8`, so it passes the check — and under
        the old code every word time was then scaled by 320/328, a 2.5% error that is 1.5 s of
        drift at the 60 s span budget and raises nothing.
        """
        # 328 samples/frame exactly: inside the tolerance, and not the nominal 320.
        assert align_mod.frame_duration_seconds(328_000, 1000) == pytest.approx(328 / 16000)
        # And the other side of nominal.
        assert align_mod.frame_duration_seconds(313_000, 1000) == pytest.approx(313 / 16000)

    def test_the_real_bundle_is_unaffected_beyond_rounding(self):
        """The correction must not move the shipped bundle's timings meaningfully: 320.078
        derived against 320 nominal is 0.024%."""
        derived = align_mod.frame_duration_seconds(1_040_254, 3250)
        assert abs(derived - 0.02) / 0.02 < 0.001

    def test_a_graph_with_a_different_downsampling_factor_is_refused(self):
        """A 2x stride error would scale every timing by 2 and never raise on its own."""
        with pytest.raises(align_mod.AlignmentRequestError, match="derived stride"):
            align_mod.frame_duration_seconds(1_040_254, 1625)

    def test_no_frames_is_refused(self):
        with pytest.raises(align_mod.AlignmentRequestError, match="no frames"):
            align_mod.frame_duration_seconds(16000, 0)


class TestNormalize:
    def test_zero_mean_unit_variance_over_the_whole_utterance(self):
        rng = np.random.default_rng(0)
        samples = rng.normal(3.0, 5.0, 16000).astype(np.float32)

        out = align_mod.normalize_waveform(samples)

        assert out.mean() == pytest.approx(0.0, abs=1e-5)
        assert out.std() == pytest.approx(1.0, abs=1e-3)

    def test_a_silent_buffer_does_not_divide_by_zero(self):
        out = align_mod.normalize_waveform(np.zeros(1600, dtype=np.float32))

        assert np.isfinite(out).all()


class TestAlignWords:
    @staticmethod
    def _logits_for(text: str, hold: int = 2) -> tuple[np.ndarray, np.ndarray]:
        """Build logits that spell `text` with each token held for `hold` frames."""
        ids, _, _ = align_mod.tokenize(text, VOCAB)
        sequence: list[int] = [BLANK]
        for token in ids:
            sequence.extend([token] * hold)
            sequence.append(BLANK)
        logits = one_hot_logprobs(sequence)
        samples = np.zeros(len(sequence) * 320, dtype=np.float32)
        return samples, logits

    def test_word_rows_carry_a_token_and_numeric_bounds(self):
        """This is the exact contract `split-sentences-submit.join_words` enforces."""
        samples, logits = self._logits_for("hello world")

        words = align_mod.align_words(samples, logits, "hello world", VOCAB)

        assert [w["word"] for w in words] == ["hello", "world"]
        for row in words:
            assert isinstance(row["start"], float) and isinstance(row["end"], float)
            assert row["end"] > row["start"], "a frame covers a span, not an instant"

    def test_words_do_not_overlap_and_advance_in_time(self):
        samples, logits = self._logits_for("the quick brown fox")

        words = align_mod.align_words(samples, logits, "the quick brown fox", VOCAB)

        assert len(words) == 4
        for earlier, later in zip(words, words[1:], strict=False):
            assert earlier["end"] <= later["start"]

    def test_a_missing_transcript_is_refused_rather_than_decoded(self):
        """This front end places a KNOWN transcript; it is not a recogniser."""
        samples, logits = self._logits_for("anything")

        with pytest.raises(align_mod.AlignmentRequestError, match="transcript is required"):
            align_mod.align_words(samples, logits, "   ", VOCAB)


class TestTheTrellisIsBounded:
    """A trellis too large for the function is refused, not allocated.

    `back` is one int8 per (frame, extended position) and BOTH axes scale with audio
    duration, so it grows with the SQUARE of duration. Measured on the 65 s validation
    clip — 3250 frames, 528 target tokens, 3.4 MB — the growth is about 0.8 GiB per
    1000 s squared: 15 min needs 0.6 GiB, 30 min 2.4 GiB, and the 3600 s the model
    registry advertises needs 9.8 GiB on a function configured with 4 GiB. Dense speech
    roughly doubles each figure.

    The failure without a bound is not a `MemoryError` that anything could report: the
    runtime kills the process, and the node middleware classifies an OOM kill as
    RETRYABLE, so the same impossible request is retried and paid for on every attempt.
    """

    @staticmethod
    def _targets(count: int) -> list[int]:
        """`count` non-repeating target ids, so no extra blanks are required."""
        letters = [VOCAB[c] for c in "abcdefghijklmnopqrstuvwxyz"]
        return [letters[i % len(letters)] for i in range(count)]

    def test_the_budget_tracks_the_functions_own_memory(self, monkeypatch):
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "4096")
        four_gib = align_mod.trellis_budget_bytes()

        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "1024")
        one_gib = align_mod.trellis_budget_bytes()

        assert four_gib == 4 * one_gib, (
            "the bound must follow the function's entitlement; a compiled-in number is "
            "silently invalidated by a memory-profile change"
        )

    def test_an_unset_or_unparseable_memory_size_falls_back(self, monkeypatch):
        """Every local and unit-test invocation has no such variable."""
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", raising=False)
        assert align_mod.trellis_budget_bytes() > 0

        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "not-a-number")
        assert align_mod.trellis_budget_bytes() > 0

        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "0")
        assert align_mod.trellis_budget_bytes() > 0

    def test_an_oversized_trellis_is_refused_before_allocating(self, monkeypatch):
        # 1 MB of budget against a trellis needing ~2000 frames x 4001 = 8 MB.
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "4")
        targets = self._targets(2000)
        logprobs = np.zeros((2000, len(VOCAB)), dtype=np.float64)

        with pytest.raises(align_mod.AlignmentRequestError, match="backpointer matrix"):
            align_mod.align_path(logprobs, targets, align_mod.blank_id(VOCAB))

    def test_the_refusal_says_how_to_fix_it(self, monkeypatch):
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "4")
        targets = self._targets(2000)
        logprobs = np.zeros((2000, len(VOCAB)), dtype=np.float64)

        with pytest.raises(align_mod.AlignmentRequestError) as excinfo:
            align_mod.align_path(logprobs, targets, align_mod.blank_id(VOCAB))

        message = str(excinfo.value)
        assert "per chunk" in message, "the message must name the one thing that fixes it"
        assert "SQUARE" in message, "and why a slightly shorter chunk is not enough"

    def test_a_trellis_within_budget_still_aligns(self, monkeypatch):
        """The bound must not reject the sizes this image actually serves.

        The validation clip's own shape: 3250 frames against 528 targets on the smallest
        profile this image is deployed under.
        """
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "2048")
        targets = self._targets(528)
        logprobs = np.zeros((3250, len(VOCAB)), dtype=np.float64)

        path = align_mod.align_path(logprobs, targets, align_mod.blank_id(VOCAB))

        assert len(path) == 3250


class TestLongAudioIsRefusedBeforeTheEncoderKillsIt:
    """A 206 s asset was killed with `Runtime.OutOfMemory` at `Max Memory Used: 10240 MB` —
    the most a Lambda can have — and the trellis guard did not fire, because that asset's
    trellis is only ~90 MB.

    The process died in the wav2vec2 FORWARD PASS, whose self-attention is quadratic in
    frames: at 50 frames per second, 206 s is ~10 300 frames and one attention matrix is
    10 300² × 4 bytes ≈ 424 MB before any multiple for heads and layers. Two different bounds
    on two different allocations, and this is the one that fires first.

    Found only by testing an asset longer than the 65 s parity clip, which fits.
    """

    def test_the_validation_clip_still_aligns(self):
        """65 s is measured to work; the guard must not move the goalposts under it."""
        align_mod.check_alignable_duration(65.016)

    def test_the_length_that_was_killed_is_refused(self):
        with pytest.raises(align_mod.AlignmentRequestError, match="QUADRATIC in frames"):
            align_mod.check_alignable_duration(206.05)

    def test_the_refusal_names_the_fix_that_works_today(self):
        """An OOM kill carries no message and the middleware retries it as transient, so the
        same impossible request is paid for three times and says nothing."""
        with pytest.raises(align_mod.AlignmentRequestError, match="per speech chunk"):
            align_mod.check_alignable_duration(608.0)

    def test_the_boundary_is_inclusive(self):
        align_mod.check_alignable_duration(align_mod.MAX_ALIGN_SECONDS_PER_PASS)

    def test_just_over_the_boundary_is_refused(self):
        with pytest.raises(align_mod.AlignmentRequestError):
            align_mod.check_alignable_duration(align_mod.MAX_ALIGN_SECONDS_PER_PASS + 0.001)

    def test_the_limit_is_configurable_for_a_larger_function(self):
        """The real ceiling depends on the pinned graph's heads and layers, which this module
        does not inspect — so the number is conservative and overridable rather than derived."""
        align_mod.check_alignable_duration(200.0, limit=300.0)


class TestNormalizeSpans:
    """Validation of the long-audio request, whose failures are all silent otherwise."""

    def test_orders_spans_by_time(self):
        spans = align_mod.normalize_spans(
            [
                {"start": 10.0, "end": 20.0, "transcript": "second"},
                {"start": 0.0, "end": 5.0, "transcript": "first"},
            ],
            duration_sec=30.0,
        )

        assert [s["transcript"] for s in spans] == ["first", "second"]

    def test_clamps_a_span_that_ends_just_past_the_audio(self):
        """The ASR's last cue can end milliseconds past the decoded duration."""
        spans = align_mod.normalize_spans(
            [{"start": 0.0, "end": 30.004, "transcript": "x"}], duration_sec=30.0
        )

        assert spans[0]["end"] == 30.0

    def test_refuses_a_span_starting_past_the_audio(self):
        """Wrong asset, not a wrong bound — clamping this would hide the pairing bug."""
        with pytest.raises(align_mod.AlignmentRequestError, match="do not belong to this asset"):
            align_mod.normalize_spans(
                [{"start": 40.0, "end": 50.0, "transcript": "x"}], duration_sec=30.0
            )

    def test_refuses_a_span_with_no_transcript(self):
        with pytest.raises(align_mod.AlignmentRequestError, match="carries no transcript"):
            align_mod.normalize_spans(
                [{"start": 0.0, "end": 5.0, "transcript": "  "}], duration_sec=30.0
            )

    def test_refuses_a_span_longer_than_one_pass(self):
        """The per-pass ceiling still applies; it just applies per SPAN now."""
        over = align_mod.MAX_ALIGN_SECONDS_PER_PASS + 1.0
        with pytest.raises(align_mod.AlignmentRequestError, match="exceeds the"):
            align_mod.normalize_spans(
                [{"start": 0.0, "end": over, "transcript": "x"}], duration_sec=over + 10
            )

    def test_refuses_an_empty_list_rather_than_aligning_nothing(self):
        with pytest.raises(align_mod.AlignmentRequestError, match="non-empty list"):
            align_mod.normalize_spans([], duration_sec=30.0)


class TestAlignWordsInSpans:
    """One encoder pass per span, with each span's times offset into asset time."""

    @staticmethod
    def _forward_for(text: str, hold: int = 2):
        """A fake forward pass returning logits that spell `text`, ignoring the crop."""
        ids, _, _ = align_mod.tokenize(text, VOCAB)
        sequence: list[int] = [BLANK]
        for token in ids:
            sequence.extend([token] * hold)
            sequence.append(BLANK)
        logits = one_hot_logprobs(sequence)
        # The crop must have the frames the logits claim, or frame_duration_seconds
        # refuses the pair — which is the guard doing its job.
        return logits, len(sequence) * 320

    def test_words_come_back_in_asset_time_not_crop_time(self):
        """The whole point: a span at 100 s must not report its words at 0 s."""
        logits, samples_needed = self._forward_for("hello world")
        offset = 100.0
        samples = np.zeros(int(offset * align_mod.SAMPLE_RATE) + samples_needed, np.float32)
        span_end = offset + samples_needed / align_mod.SAMPLE_RATE

        words = align_mod.align_words_in_spans(
            samples,
            [{"start": offset, "end": span_end, "transcript": "hello world"}],
            VOCAB,
            lambda crop: logits,
        )

        assert [w["word"] for w in words] == ["hello", "world"]
        assert words[0]["start"] >= offset, "a span's words must be offset into asset time"

    def test_the_offset_is_exactly_the_span_start(self):
        """Compared against the same alignment done at zero — the difference IS the offset."""
        logits, samples_needed = self._forward_for("hello world")
        crop = np.zeros(samples_needed, np.float32)
        at_zero = align_mod.align_words(crop, logits, "hello world", VOCAB)

        offset = 42.5
        samples = np.zeros(int(offset * align_mod.SAMPLE_RATE) + samples_needed, np.float32)
        shifted = align_mod.align_words_in_spans(
            samples,
            [
                {
                    "start": offset,
                    "end": offset + samples_needed / align_mod.SAMPLE_RATE,
                    "transcript": "hello world",
                }
            ],
            VOCAB,
            lambda c: logits,
        )

        for base, moved in zip(at_zero, shifted, strict=True):
            assert moved["start"] == pytest.approx(base["start"] + offset, abs=1e-3)
            assert moved["end"] == pytest.approx(base["end"] + offset, abs=1e-3)

    def test_each_span_is_encoded_separately_and_sees_only_its_own_audio(self):
        """Per-span passes are the reason long audio works at all — assert the crops."""
        logits, samples_needed = self._forward_for("hello world")
        seen: list[int] = []

        def forward(crop):
            seen.append(int(crop.size))
            return logits

        per_span = samples_needed / align_mod.SAMPLE_RATE
        samples = np.zeros(samples_needed * 4, np.float32)
        spans = [
            {"start": 0.0, "end": per_span, "transcript": "hello world"},
            {"start": per_span, "end": per_span * 2, "transcript": "hello world"},
        ]

        words = align_mod.align_words_in_spans(samples, spans, VOCAB, forward)

        assert len(seen) == 2, "one forward pass per span, never one over the whole asset"
        assert seen == [samples_needed, samples_needed]
        assert len(words) == 4, "both spans contribute their words"

    def test_words_stay_in_time_order_across_spans(self):
        logits, samples_needed = self._forward_for("hello world")
        per_span = samples_needed / align_mod.SAMPLE_RATE
        samples = np.zeros(samples_needed * 3, np.float32)

        words = align_mod.align_words_in_spans(
            samples,
            [
                {"start": 0.0, "end": per_span, "transcript": "hello world"},
                {"start": per_span, "end": per_span * 2, "transcript": "hello world"},
            ],
            VOCAB,
            lambda c: logits,
        )

        for earlier, later in zip(words, words[1:], strict=False):
            assert earlier["start"] <= later["start"]

    def test_refuses_a_span_selecting_no_samples_rather_than_dropping_it(self):
        """A short buffer means a different asset; contributing zero words would hide it."""
        samples = np.zeros(1600, np.float32)

        with pytest.raises(align_mod.AlignmentRequestError, match="selects no samples"):
            align_mod.align_words_in_spans(
                samples,
                [{"start": 0.5, "end": 0.6, "transcript": "hello"}],
                VOCAB,
                lambda c: np.zeros((0, len(VOCAB))),
            )


class TestTheProbabilitySurvivesEveryPath:
    """`probability` reached production as 0.0 on every asset, and this is why.

    `align_words` emitted it; `align_words_in_spans` rebuilt each row from a listed set of
    fields and dropped it. The span path is the one every asset long enough to need it takes,
    so the field was present in exactly the code path nothing used.
    """

    @staticmethod
    def _logits_for(text: str, hold: int = 2):
        ids, _, _ = align_mod.tokenize(text, VOCAB)
        sequence = [BLANK]
        for token in ids:
            sequence.extend([token] * hold)
            sequence.append(BLANK)
        logits = one_hot_logprobs(sequence)
        return np.zeros(len(sequence) * 320, dtype=np.float32), logits

    def test_align_words_reports_a_probability_per_word(self):
        samples, logits = self._logits_for("hello world")

        words = align_mod.align_words(samples, logits, "hello world", VOCAB)

        assert words
        for word in words:
            assert "probability" in word, word
            assert 0.0 <= word["probability"] <= 1.0

    def test_the_span_path_carries_it_through_the_shift(self):
        """Only the times are span-relative, so only the times may be rewritten."""
        _, logits = self._logits_for("hello world")
        # The span's length has to match the logits the fake forward returns, or the
        # aligner rejects the implied stride as a different model.
        span_seconds = logits.shape[0] * 320 / align_mod.SAMPLE_RATE
        offset = 1.0
        samples = np.zeros(
            int((offset + span_seconds + 1.0) * align_mod.SAMPLE_RATE), dtype=np.float32
        )

        words = align_mod.align_words_in_spans(
            samples,
            [{"start": offset, "end": offset + span_seconds, "transcript": "hello world"}],
            VOCAB,
            lambda crop: logits,
        )

        assert words
        for word in words:
            assert "probability" in word, word
            assert 0.0 <= word["probability"] <= 1.0
        assert all(w["start"] >= 1.0 for w in words), "times still shifted into asset time"
