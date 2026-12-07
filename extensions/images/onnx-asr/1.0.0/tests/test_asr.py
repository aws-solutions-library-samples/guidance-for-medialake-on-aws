"""Tests for the Whisper ONNX runner.

WHAT THESE EXIST TO CATCH

Every failure mode in an ASR front end is SILENT. A wrong mel filterbank, an unpadded
frame grid, a per-token UTF-8 decode, a duplicated overlap, an off-by-one on timestamp
tokens — none of them raises. Each one returns a plausible transcript that is worse than
it should be, and "worse" is invisible without a reference. So the properties asserted
here are the ones that have no runtime symptom:

* the frame grid is exactly 3000 frames for 30 s, because the encoder's input is fixed;
* the mel filterbank is Slaney-scaled AND area-normalised, because both are silent;
* timestamp tokens round-trip to seconds at 0.02 s, and a closing stamp opens the next
  cue (dropping every second cue is the alternative);
* multi-byte characters survive, because joining in text space corrupts only non-ASCII;
* the overlap is deduplicated by TIME and repeated lyrics are NOT deduplicated, because
  a text matcher deletes real repetition in music;
* cues in the zero-padding are dropped, because the pad is not part of the asset.

NOT covered here, and only observable in the built image: that onnxruntime loads the
int8 graphs on arm64, that the merged decoder's cache wiring is right end to end, and
that the transcripts are good. The first is a build-time smoke test; the last is the WER
baseline the story's AC requires and no unit test can stand in for.

"""

from __future__ import annotations

import array
import importlib.util
import json
import logging
import math
import pathlib
import struct
import sys
import wave

import numpy as np
import pytest

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"onnx_asr_{name}", _SRC / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"onnx_asr_{name}"] = module
    spec.loader.exec_module(module)
    return module


audio_io = _load("audio_io")
mel = _load("mel")
tokens_mod = _load("tokens")
seg = _load("segments")
assets = _load("asr_assets")


# ---------------------------------------------------------------------------
# Fixtures: a minimal but REAL Whisper-shaped vocabulary
# ---------------------------------------------------------------------------


def _gpt2_byte_map() -> dict[int, str]:
    """Forward GPT-2 byte-level map, built the same way the model's vocabulary was.

    Written out rather than imported from the module under test: a fixture that shares
    the implementation it is checking cannot catch an error in it.
    """
    printable = (
        list(range(ord("!"), ord("~") + 1))
        + list(range(ord("\xa1"), ord("\xac") + 1))
        + list(range(ord("\xae"), ord("\xff") + 1))
    )
    mapping = {byte: chr(byte) for byte in printable}
    shift = 0
    for byte in range(256):
        if byte not in mapping:
            mapping[byte] = chr(256 + shift)
            shift += 1
    return mapping


_BYTE_MAP = _gpt2_byte_map()


def _encode_token(text: str) -> str:
    """A token as Whisper stores it: UTF-8 bytes remapped to printable codepoints."""
    return "".join(_BYTE_MAP[b] for b in text.encode("utf-8"))


def _byte_token(byte: int) -> str:
    """A single raw byte as a one-character token."""
    return _BYTE_MAP[byte]


@pytest.fixture
def tokenizer_json() -> dict:
    vocab = {
        _encode_token("hot"): 0,
        _encode_token(" to"): 1,
        _encode_token(" go"): 2,
        _encode_token(" caf"): 3,
        # 'é' is two UTF-8 bytes and BPE splits mid-codepoint freely — this is the
        # fixture that makes a per-token decode fail.
        _encode_token("\u00e9"): 4,
        _encode_token(" the"): 5,
        _encode_token(" light"): 6,
        # THE ACTUAL HAZARD: one codepoint split across two tokens, one BYTE each.
        # 'é' is 0xC3 0xA9, and neither byte is valid UTF-8 alone. A decoder that
        # decodes per token turns this into two replacement characters; only joining in
        # byte space and decoding once recovers it. The whole-token 'é' above does NOT
        # catch that — it decodes fine on its own — which is why both fixtures exist.
        _byte_token(0xC3): 7,
        _byte_token(0xA9): 8,
    }
    added = [
        {"id": 100, "content": "<|endoftext|>"},
        {"id": 101, "content": "<|startoftranscript|>"},
        {"id": 102, "content": "<|en|>"},
        # More than one language, and one THREE-letter code. A single-language fixture
        # cannot tell a language-tag scan from a hardcoded `<|en|>` lookup, and a
        # two-letter-only fixture passes a `[a-z]{2}` pattern that would drop turbo's `yue`.
        {"id": 106, "content": "<|fr|>"},
        {"id": 107, "content": "<|yue|>"},
        {"id": 103, "content": "<|transcribe|>"},
        {"id": 104, "content": "<|translate|>"},
        {"id": 105, "content": "<|notimestamps|>"},
    ]
    # Timestamps at 0.02 s, ids contiguous from 200 — the real layout.
    added += [{"id": 200 + step, "content": f"<|{step * 0.02:.2f}|>"} for step in range(1501)]
    return {"model": {"vocab": vocab}, "added_tokens": added}


@pytest.fixture
def generation_config() -> dict:
    return {"eos_token_id": 100, "decoder_start_token_id": 101}


@pytest.fixture
def tokens(tokenizer_json: dict, generation_config: dict):
    return tokens_mod.WhisperTokens(tokenizer_json, generation_config)


@pytest.fixture
def preprocessor_config() -> dict:
    return {
        "feature_size": 80,
        "n_fft": 400,
        "hop_length": 160,
        "sampling_rate": 16000,
        "chunk_length": 30,
    }


# ---------------------------------------------------------------------------


def _remote_bundle(files: dict[str, bytes]):
    """A canonical manifest under a content-addressed root, and an S3 stub serving it."""
    import hashlib
    import io
    import json as _json

    entries = sorted(
        (
            {"path": p, "sha256": hashlib.sha256(d).hexdigest(), "size": len(d)}
            for p, d in files.items()
        ),
        key=lambda e: e["path"].encode(),
    )
    raw = _json.dumps(
        {"files": entries, "version": 1}, sort_keys=True, separators=(",", ":")
    ).encode()
    digest = hashlib.sha256(raw).hexdigest()
    prefix = f"models/i/1.0.0/bundles/sha256/{digest}/"

    class _S3:
        def get_object(self, Bucket, Key):  # noqa: N803
            assert (Bucket, Key) == ("art", prefix + "_bundle.json")
            return {"Body": io.BytesIO(raw)}

    env = {"MEDIALAKE_BUNDLE_URI": f"s3://art/{prefix}", "MEDIALAKE_BUNDLE_DIGEST": digest}
    return env, _S3()


class RunnerStub:
    """What ``transcribe_file`` needs from a runner beyond the decode itself.

    Six fakes in this file stand in for :class:`WhisperRunner`, and none of them cares about
    the repetition ban's counters. Declaring that once here, rather than copying a stub method
    into each, keeps the runner CONTRACT in one place — and keeps the production code from
    reaching for ``getattr`` defaults that would hide a real wiring mistake.
    """

    def repeat_ban_counters(self) -> tuple[int, int, int]:
        return (0, 0, 0)


class TestTheFrameGridIsFixedBecauseTheEncoderInputIs:
    """3000 frames for 30 s. Not approximately — the encoder's shape is fixed."""

    def test_thirty_seconds_gives_exactly_three_thousand_frames(self, preprocessor_config):
        params = mel.mel_params(preprocessor_config)
        samples = np.zeros(30 * 16000, dtype=np.float32)
        spec = mel.log_mel_spectrogram(
            samples,
            n_mels=params["n_mels"],
            n_fft=params["n_fft"],
            hop_length=params["hop_length"],
            sampling_rate=params["sampling_rate"],
        )
        assert spec.shape == (80, 3000)

    def test_pad_or_trim_forces_the_window_both_ways(self):
        assert len(mel.pad_or_trim(np.zeros(100, dtype=np.float32), 480_000)) == 480_000
        assert len(mel.pad_or_trim(np.zeros(600_000, dtype=np.float32), 480_000)) == 480_000

    def test_a_missing_preprocessor_key_is_refused_not_defaulted(self):
        with pytest.raises(mel.MelConfigError, match="refusing to guess"):
            mel.mel_params({"feature_size": 80, "n_fft": 400})


class TestTheMelFilterbankIsSlaneyAndAreaNormalised:
    """Both properties are silent if wrong — the model consumes the array either way."""

    def test_shape_and_nonnegativity(self):
        filters = mel.mel_filterbank(n_mels=80, n_fft=400, sampling_rate=16000)
        assert filters.shape == (80, 201)
        assert (filters >= 0).all()

    def test_band_spacing_is_narrow_low_and_wide_high(self):
        """Slaney is linear below 1 kHz and logarithmic above — so bands widen."""
        filters = mel.mel_filterbank(n_mels=80, n_fft=400, sampling_rate=16000)
        widths = [(row > 0).sum() for row in filters]
        assert widths[70] > widths[5], "high bands must be wider than low ones"

    def test_area_normalisation_shrinks_the_wide_bands_peaks(self):
        """Unnormalised triangles all peak at 1.0; Slaney-normalised ones do not.

        This is the assertion that fails if the `2 / (f_hi - f_lo)` scaling is dropped —
        the spectrogram would keep its shape and lose its balance.
        """
        filters = mel.mel_filterbank(n_mels=80, n_fft=400, sampling_rate=16000)
        assert filters[70].max() < filters[5].max()
        assert not np.allclose(filters.max(axis=1), 1.0)

    def test_the_reflect_pad_centres_frame_zero_on_sample_zero(self):
        """Without the pad every timestamp is uniformly 12.5 ms early.

        A click at sample 0 must show up in frame 0. Unpadded, frame 0 starts at sample
        0 and the click sits at its very edge; padded, the click is centred there — so
        frame 0 carries more energy than frame 2 either way, but the ENERGY RATIO is
        what shifts. Asserting the peak frame is 0 is the stable form of that.
        """
        samples = np.zeros(16000, dtype=np.float32)
        samples[0] = 1.0
        spec = mel.log_mel_spectrogram(
            samples, n_mels=80, n_fft=400, hop_length=160, sampling_rate=16000
        )
        assert int(np.argmax(spec.sum(axis=0))) == 0

    def test_the_floor_is_relative_to_the_whole_clip_not_each_frame(self):
        """A quiet frame beside a loud one must not read as silence."""
        samples = np.zeros(16000, dtype=np.float32)
        samples[:800] = 0.9  # loud burst, then near-silence
        samples[8000:8010] = 0.001
        spec = mel.log_mel_spectrogram(
            samples, n_mels=80, n_fft=400, hop_length=160, sampling_rate=16000
        )
        loud = spec[:, 2].mean()
        quiet = spec[:, 51].mean()
        assert loud > quiet, "a global floor must still rank loud above quiet"


class TestTokenDecodingWorksInByteSpace:
    """Joining in text space corrupts every non-ASCII transcript and no ASCII one."""

    def test_a_multibyte_character_survives_being_split_across_tokens(self, tokens):
        # ' caf' + 'é' — the é arrives as its own token whose bytes are half a codepoint
        # away from being valid on their own.
        assert tokens.decode([3, 4]) == " caf\u00e9"

    def test_a_codepoint_split_ACROSS_two_tokens_is_reassembled(self, tokens):
        """The join must happen in BYTE space, not text space.

        Tokens 7 and 8 hold 0xC3 and 0xA9 — the two bytes of 'é', neither valid UTF-8
        alone. Decoding per token yields replacement characters; decoding once over the
        joined bytes yields the character. BPE splits mid-codepoint routinely, so this is
        the normal case for any non-ASCII lyric, not a pathological one.
        """
        assert tokens.decode([7, 8]) == "\u00e9"
        assert tokens.decode([3, 7, 8]) == " caf\u00e9"

    def test_a_truncated_final_codepoint_costs_one_glyph_not_the_transcript(self, tokens):
        """A chunk boundary can cut a codepoint. Replace, never raise."""
        decoded = tokens.decode([0, 7])
        assert decoded.startswith("hot")
        assert "\ufffd" in decoded

    def test_plain_ascii_round_trips(self, tokens):
        assert tokens.decode([0, 1, 2]) == "hot to go"

    def test_timestamp_and_special_tokens_are_skipped_not_rendered(self, tokens):
        assert tokens.decode([101, 102, 103, 0, 1, 2, 100]) == "hot to go"
        assert "<|" not in tokens.decode([200, 0, 236])

    def test_timestamp_ids_map_to_seconds_at_two_centisecond_precision(self, tokens):
        assert tokens.timestamp_begin == 200
        assert tokens.timestamp_seconds(200) == pytest.approx(0.0)
        assert tokens.timestamp_seconds(201) == pytest.approx(0.02)
        assert tokens.timestamp_seconds(1700) == pytest.approx(30.0)

    def test_special_ids_come_from_the_config_not_from_hardcoded_numbers(self, tokens):
        assert tokens.eos_id == 100
        assert tokens.sot_id == 101
        assert tokens.language_id("en") == 102
        assert tokens.language_id("xx") is None

    def test_a_vocabulary_without_timestamps_is_fatal(self, generation_config):
        with pytest.raises(tokens_mod.TokenizerError, match="no <\\|0.00\\|> token"):
            tokens_mod.WhisperTokens(
                {
                    "model": {"vocab": {"a": 0}},
                    "added_tokens": [{"id": 100, "content": "<|endoftext|>"}],
                },
                generation_config,
            )


class TestCuesComeOutOfTheTokenStreamInAssetTime:
    def test_a_closing_timestamp_opens_the_next_cue(self, tokens):
        """Whisper reuses the closing stamp as the next opening one.

        Resetting to None instead drops every second cue — a transcript with half its
        lines missing and no error.
        """
        chunk = seg.Chunk(0, 0.0, 30.0)
        # <|0.00|> hot to go <|1.00|> the light <|2.00|>
        stream = [200, 0, 1, 2, 250, 5, 6, 300]
        cues = seg.cues_from_tokens(stream, tokens, chunk=chunk)
        assert [c["text"] for c in cues] == ["hot to go", "the light"]
        assert cues[0]["start"] == pytest.approx(0.0)
        assert cues[0]["end"] == pytest.approx(1.0)
        assert cues[1]["start"] == pytest.approx(1.0)

    def test_cues_are_rebased_by_the_chunks_offset(self, tokens):
        chunk = seg.Chunk(2, 50.0, 80.0)
        cues = seg.cues_from_tokens([200, 0, 250], tokens, chunk=chunk)
        assert cues[0]["start"] == pytest.approx(50.0)
        assert cues[0]["end"] == pytest.approx(51.0)

    def test_a_cue_out_in_the_zero_padding_is_dropped(self, tokens):
        """The encoder input is padded to 30 s; the pad is not part of the asset.

        Two cues, on a chunk holding only 10 s of real audio: one starting at 0.00 s and
        one starting at 12.00 s — i.e. out in the zero padding, describing silence the
        front end invented. The second must vanish entirely rather than be clamped into
        existence at the boundary, which would put a phantom cue on the timeline.
        """
        chunk = seg.Chunk(0, 0.0, 10.0)
        # <|0.00|> hot to go <|1.00|> … <|12.00|> the light <|13.00|>
        stream = [200, 0, 1, 2, 250, 800, 5, 6, 850]
        cues = seg.cues_from_tokens(stream, tokens, chunk=chunk)
        assert [c["text"] for c in cues] == ["hot to go"]
        assert all(c["end"] <= 10.0 for c in cues)

    def test_a_cue_running_past_the_real_end_is_truncated_not_dropped(self, tokens):
        """Distinct from the case above: it STARTS in real audio, so it is real.

        Whisper routinely overshoots the media end by a few hundred milliseconds. The
        cue is genuine and its text belongs on the timeline; only its end is wrong.
        """
        chunk = seg.Chunk(0, 0.0, 10.0)
        # <|9.00|> the light <|20.00|> — starts inside, claims to end well outside.
        cues = seg.cues_from_tokens([650, 5, 6, 1200], tokens, chunk=chunk)
        assert [c["text"] for c in cues] == ["the light"]
        assert cues[0]["start"] == pytest.approx(9.0)
        assert cues[0]["end"] == pytest.approx(10.0)

    def test_an_unclosed_final_cue_is_kept_bounded_by_the_chunk(self, tokens):
        chunk = seg.Chunk(0, 0.0, 30.0)
        cues = seg.cues_from_tokens([200, 0, 1, 2], tokens, chunk=chunk)
        assert [c["text"] for c in cues] == ["hot to go"]
        assert cues[0]["end"] == pytest.approx(30.0)

    def test_text_before_the_first_timestamp_is_kept_not_discarded(self, tokens):
        """Whisper usually opens with a timestamp token, but nothing forces it to.

        The decode loop suppresses text at the first position only when the timestamp mass
        beats the best text token, so the model may legitimately start with a word. Those
        tokens used to be dropped on the floor — ``text_ids`` was only collected once a
        start had been seen — which discarded transcribed speech and left no trace of
        having done so. The words are attributed to the chunk start, which is the only
        time they can have: the model did not say when they began, and it cannot have been
        earlier than the chunk.
        """
        chunk = seg.Chunk(0, 0.0, 30.0)
        # hot to go <|1.00|> the light <|2.00|> — no opening timestamp at all.
        cues = seg.cues_from_tokens([0, 1, 2, 250, 5, 6, 300], tokens, chunk=chunk)

        assert [c["text"] for c in cues] == ["hot to go", "the light"]
        assert cues[0]["start"] == pytest.approx(0.0)
        assert cues[0]["end"] == pytest.approx(1.0)

    def test_leading_text_is_rebased_like_every_other_cue(self, tokens):
        """It must land in asset time, not at zero, or a span's first line jumps to the
        head of the file."""
        chunk = seg.Chunk(2, 50.0, 80.0)

        cues = seg.cues_from_tokens([0, 1, 2, 250], tokens, chunk=chunk)

        assert cues[0]["start"] == pytest.approx(50.0)
        assert cues[0]["end"] == pytest.approx(51.0)

    def test_an_opening_timestamp_still_yields_no_phantom_leading_cue(self, tokens):
        """The normal case must be unchanged: a stream that opens with a timestamp has no
        leading text, and inventing an empty cue for it would put a blank line on every
        span."""
        chunk = seg.Chunk(0, 0.0, 30.0)

        cues = seg.cues_from_tokens([200, 0, 1, 2, 250], tokens, chunk=chunk)

        assert [c["text"] for c in cues] == ["hot to go"]
        assert cues[0]["start"] == pytest.approx(0.0)


class TestChunkCuesAreNotDeduplicatedByText:
    def test_repeated_lyrics_are_NOT_deduplicated(self):
        """The reason nothing in this path compares cue TEXT.

        'hot to go' three times inside one chunk is what the singer sang. A
        text-similarity merge would delete two of them and call it cleanup — and the
        dynamic seek gives it no excuse to try, because no audio is decoded twice.
        """
        chunk = seg.Chunk(index=0, start_seconds=0.0, end_seconds=20.0)
        cues = [
            {"start": 1.0, "end": 2.0, "text": "hot to go"},
            {"start": 2.0, "end": 3.0, "text": "hot to go"},
            {"start": 3.0, "end": 4.0, "text": "hot to go"},
        ]
        kept = seg.advance_after_chunk(cues, chunk, total_seconds=20.0).keep
        assert len(kept) == 3


class TestDynamicChunkAdvance:
    """The rule that replaced the fixed stride. See `segments.advance_after_chunk`."""

    @staticmethod
    def _chunk(start: float, end: float, index: int = 0) -> seg.Chunk:
        return seg.Chunk(index=index, start_seconds=start, end_seconds=end)

    def test_the_seek_is_the_end_of_the_last_finished_cue(self):
        cues = [
            {"start": 1.0, "end": 12.0, "text": "one"},
            {"start": 12.5, "end": 27.7, "text": "two"},
        ]
        advance = seg.advance_after_chunk(cues, self._chunk(0.0, 30.0), total_seconds=100.0)
        assert advance.seek_seconds == pytest.approx(27.7)
        assert advance.reseeked
        assert [c["text"] for c in advance.keep] == ["one", "two"]

    def test_the_measured_regression_no_speech_falls_between_two_chunks(self):
        """The Brandon-608 seam, reproduced.

        Chunk 0 covered 0–30 s and stopped at 27.7 s because it could not finish the
        utterance beginning at 26.4 s. Under the fixed 25 s stride the next chunk was
        authoritative only from 30 s, so that utterance — transcribed by chunk 1 — was
        dropped for overlapping a cue chunk 0 never emitted. Nine words vanished, and the
        chunk that opened mid-utterance came back with no capitals or punctuation.

        The seek must land at or before 26.4 s so the next window OPENS on that utterance.
        """
        chunk0 = self._chunk(0.0, 30.0)
        cues = [
            {"start": 0.5, "end": 20.0, "text": "Yeah, it's an amazing evolution."},
            {"start": 20.5, "end": 27.7, "text": "to kind of break through."},
        ]
        advance = seg.advance_after_chunk(cues, chunk0, total_seconds=100.0)
        assert advance.seek_seconds == pytest.approx(27.7)

        # The next window opens on the declined utterance rather than 2.3 s inside it.
        chunk1 = seg.open_chunk(
            advance.seek_seconds, index=1, total_seconds=100.0, chunk_seconds=30.0
        )
        assert chunk1.start_seconds == pytest.approx(27.7)
        assert chunk1.start_seconds < 30.0

    def test_a_cue_flush_against_the_window_is_withheld_for_the_next_chunk(self):
        cues = [
            {"start": 1.0, "end": 22.0, "text": "finished"},
            {"start": 22.5, "end": 30.0, "text": "cut off"},
        ]
        advance = seg.advance_after_chunk(cues, self._chunk(0.0, 30.0), total_seconds=100.0)
        assert [c["text"] for c in advance.keep] == ["finished"]
        assert advance.dropped_truncated == 1
        # At or before the withheld cue's start, so it is re-decoded whole and not in halves.
        assert advance.seek_seconds <= 22.5

    def test_nothing_is_withheld_from_the_final_chunk(self):
        """There is no next window, so withholding would simply delete the text."""
        cues = [{"start": 1.0, "end": 30.0, "text": "the last thing said"}]
        advance = seg.advance_after_chunk(cues, self._chunk(70.0, 100.0), total_seconds=100.0)
        assert [c["text"] for c in advance.keep] == ["the last thing said"]
        assert advance.dropped_truncated == 0
        assert advance.seek_seconds == pytest.approx(100.0)

    def test_a_chunk_with_no_cues_advances_the_whole_window(self):
        advance = seg.advance_after_chunk([], self._chunk(0.0, 30.0), total_seconds=100.0)
        assert advance.seek_seconds == pytest.approx(30.0)
        assert not advance.reseeked

    def test_the_giveback_is_clamped_so_a_sparse_window_cannot_stall_the_loop(self):
        """The cost bound. Three seconds of speech then silence must not re-decode the rest.

        Without the clamp the seek would be 3.5 s and the loop would crawl forward in
        3.5-second steps, decoding the same audio over and over — the failure mode that makes
        a dynamic seek dangerous rather than merely different.
        """
        cues = [{"start": 1.0, "end": 3.5, "text": "brief"}]
        advance = seg.advance_after_chunk(cues, self._chunk(0.0, 30.0), total_seconds=100.0)
        assert advance.seek_seconds == pytest.approx(20.0)
        assert advance.keep and advance.keep[0]["text"] == "brief"

    def test_the_stride_never_falls_below_chunk_minus_giveback(self):
        """The invariant the cost bound rests on, over every shape of last-cue end."""
        for last_end in [0.1, 1.0, 5.0, 12.0, 19.9, 25.0, 29.0]:
            advance = seg.advance_after_chunk(
                [{"start": 0.0, "end": last_end, "text": "x"}],
                self._chunk(0.0, 30.0),
                total_seconds=1000.0,
            )
            assert advance.seek_seconds >= 20.0
            assert advance.seek_seconds <= 30.0

    def test_a_withheld_cue_is_restored_when_the_clamp_would_split_it(self):
        """Withholding is only correct if the cue is re-decoded IN FULL.

        Here the only cue is cut off at the window edge but starts before the earliest seek
        the giveback clamp allows. Withholding it would delete text the next window opens in
        the middle of, so the cue is kept and the window advances whole instead.
        """
        cues = [{"start": 2.0, "end": 30.0, "text": "one very long cut-off cue"}]
        advance = seg.advance_after_chunk(cues, self._chunk(0.0, 30.0), total_seconds=100.0)
        assert advance.dropped_truncated == 0
        assert [c["text"] for c in advance.keep] == ["one very long cut-off cue"]
        assert advance.seek_seconds == pytest.approx(30.0)

    def test_the_loop_terminates_on_every_shape_of_advance(self):
        """A guard on the property that matters more than any single seek value."""
        total = 300.0
        for last_offset in [0.0, 0.05, 1.0, 7.0, 29.0, 30.0]:
            seek, visited = 0.0, 0
            while seek < total:
                chunk = seg.open_chunk(seek, index=visited, total_seconds=total, chunk_seconds=30.0)
                end = min(chunk.start_seconds + last_offset, chunk.end_seconds)
                cues = (
                    [{"start": chunk.start_seconds, "end": end, "text": "x"}]
                    if end > chunk.start_seconds
                    else []
                )
                seek = seg.advance_after_chunk(cues, chunk, total_seconds=total).seek_seconds
                visited += 1
                assert visited <= 20, f"did not terminate at last_offset={last_offset}"


class TestTheDecodeLoopTilesTheBatch:
    """The seam fix as the loop actually runs it, with the model faked out.

    `TestDynamicChunkAdvance` covers the rule; this covers the loop that applies it, which
    is where an off-by-one in the reseek would show up as duplicated or missing audio.
    """

    class _DeclinesItsTail(RunnerStub):
        """Emits one cue that stops short of the window, as Whisper does at a seam.

        The 2.3 s it declines is the measured shape of the Brandon-608 failure: the model
        would not open an utterance it could not finish inside the window, so the window
        ended early and the fixed stride then discarded the later chunk's version of it.
        """

        SHORTFALL = 2.3

        def __init__(self, tokens, *, rate: int = 16000) -> None:
            self.tokens = tokens
            self.mel_params = {
                "chunk_length": 30,
                "sampling_rate": rate,
                "n_mels": 80,
                "n_fft": 400,
                "hop_length": 160,
            }
            self.calls: list[int] = []

        def transcribe_chunk(self, samples, *, prompt_ids, beam_size=1, temperature=0.0):  # noqa: ARG002
            self.calls.append(len(samples))
            seconds = len(samples) / self.mel_params["sampling_rate"]
            end = max(0.5, seconds - self.SHORTFALL)
            ids = [200 + 25, 0, 1, 2, 200 + round(end / 0.02)]
            return ids, -0.25, [-0.25] * len(ids)

    def _run(self, tokens, tmp_path, seconds: float):
        wav = tmp_path / "tile.wav"
        _write_silence(wav, seconds=seconds)
        runner = self._DeclinesItsTail(tokens)
        result = handler_mod.transcribe_file(str(wav), runner=runner, language="en")
        # `build_result` publishes OTIO start + DURATION, never an end.
        spans = [
            (
                s["timeRange"]["startTime"]["value"],
                s["timeRange"]["startTime"]["value"] + s["timeRange"]["duration"]["value"],
            )
            for s in result["segments"]
        ]
        return runner, result, spans

    def test_each_window_opens_where_the_previous_one_stopped(self, tokens, tmp_path):
        _, _, spans = self._run(tokens, tmp_path, 70.0)
        # 0.5 into each window; the windows themselves open at 0, 27.7 and 55.4 — the ends
        # of the preceding cues — rather than at a 25 s stride.
        assert [start for start, _ in spans] == pytest.approx([0.5, 28.2, 55.9])

    def test_no_cue_overlaps_another(self, tokens, tmp_path):
        """Under the fixed stride the same audio was decoded twice and both copies kept."""
        _, _, spans = self._run(tokens, tmp_path, 70.0)
        assert spans == sorted(spans)
        for (_, earlier_end), (later_start, _) in zip(spans, spans[1:], strict=False):
            assert later_start >= earlier_end - 1e-6

    @pytest.mark.parametrize("seconds", [31.0, 70.0, 100.0, 245.0])
    def test_the_decode_never_costs_more_than_half_again_a_flat_pass(
        self, tokens, tmp_path, seconds
    ):
        """The cost bound, measured on the samples actually handed to the model.

        A dynamic seek is only safe if it cannot re-decode its way through the budget. The
        fixed 25 s stride cost 1.2x a flat pass; this must not be worse than 1.5x.
        """
        runner, _, _ = self._run(tokens, tmp_path, seconds)
        decoded = sum(runner.calls) / 16000
        assert decoded <= seconds * 1.5

    @pytest.mark.parametrize("seconds", [31.0, 70.0, 100.0, 245.0])
    def test_the_last_cue_reaches_the_end_of_the_audio(self, tokens, tmp_path, seconds):
        """The final window withholds nothing, so no tail is left untranscribed."""
        _, _, spans = self._run(tokens, tmp_path, seconds)
        assert spans[-1][1] >= seconds - self._DeclinesItsTail.SHORTFALL - 0.1

    @pytest.mark.parametrize("seconds", [31.0, 70.0, 100.0, 245.0])
    def test_no_stretch_of_audio_is_left_between_two_cues(self, tokens, tmp_path, seconds):
        """The regression itself: a hole where a straddling utterance used to be deleted.

        The fake declines 2.3 s at every window edge, so under the old fixed stride each
        seam left a 2.3 s hole with words in it. Every gap here must be the 0.5 s the fake
        itself leaves at the start of a window, and nothing wider.
        """
        _, _, spans = self._run(tokens, tmp_path, seconds)
        gaps = [
            later - earlier_end
            for (_, earlier_end), (later, _) in zip(spans, spans[1:], strict=False)
        ]
        assert all(gap <= 0.6 for gap in gaps), gaps


class TestWordProbabilitiesMatchM2cv6sFormula:
    """m2cv6 publishes a per-word probability and averages it into sentence confidence.

    Both fields were 0.0 in every document this pipeline produced — not lost in transit,
    never computed. m2cv6's `transcribe.py` rounds Whisper's own `w.probability` to 3 places
    per word (line 552) and takes the plain mean over a sentence's words (line 744).
    """

    def test_a_word_boundary_is_the_leading_space_byte(self, tokens):
        """Not the decoded text: once tokens are decoded together the boundaries are gone."""
        # 'hot' ' to' ' go' — two of the three open a word.
        ids = [0, 1, 2]
        words = seg.words_from_tokens(ids, [-0.1, -0.2, -0.3], tokens)
        assert [w["word"] for w in words] == ["hot", "to", "go"]

    def test_a_word_of_several_tokens_gets_their_geometric_mean(self, tokens):
        """exp(mean logprob), which is what faster-whisper reports as Word.probability."""
        # ' caf' + 'é' is one word from two tokens.
        words = seg.words_from_tokens([3, 4], [math.log(0.5), math.log(0.8)], tokens)
        assert len(words) == 1
        assert words[0]["word"] == "café"
        assert words[0]["probability"] == pytest.approx(math.sqrt(0.5 * 0.8), rel=1e-5)

    def test_a_single_token_word_reports_its_own_probability(self, tokens):
        words = seg.words_from_tokens([0], [math.log(0.9)], tokens)
        assert words[0]["probability"] == pytest.approx(0.9, rel=1e-6)

    def test_timestamp_tokens_score_no_word(self, tokens):
        """A timestamp belongs to no word and must not dilute the neighbouring one."""
        words = seg.words_from_tokens(
            [250, 0, 300], [math.log(0.01), math.log(0.9), math.log(0.01)], tokens
        )
        assert [w["word"] for w in words] == ["hot"]
        assert words[0]["probability"] == pytest.approx(0.9, rel=1e-6)

    def test_a_length_mismatch_is_refused_rather_than_padded(self, tokens):
        """Padding would put a confident-looking number on a word nobody scored."""
        with pytest.raises(ValueError, match="positional"):
            seg.words_from_tokens([0, 1, 2], [-0.1, -0.2], tokens)

    def test_cues_carry_the_words_inside_them(self, tokens):
        chunk = seg.Chunk(0, 0.0, 30.0)
        ids = [250, 0, 1, 2, 300]
        cues = seg.cues_from_tokens(
            ids,
            tokens,
            chunk=chunk,
            token_logprobs=[-0.01, math.log(0.9), math.log(0.8), math.log(0.7), -0.01],
        )
        assert len(cues) == 1
        assert [w["word"] for w in cues[0]["words"]] == ["hot", "to", "go"]
        assert cues[0]["words"][0]["probability"] == pytest.approx(0.9, rel=1e-5)

    def test_words_are_absent_rather_than_guessed_when_the_decoder_reported_no_scores(self, tokens):
        chunk = seg.Chunk(0, 0.0, 30.0)
        cues = seg.cues_from_tokens([250, 0, 1, 2, 300], tokens, chunk=chunk)
        assert "words" not in cues[0]

    def test_each_cue_gets_only_its_own_words(self, tokens):
        """Two cues in one chunk must not share a word list."""
        chunk = seg.Chunk(0, 0.0, 30.0)
        ids = [250, 0, 300, 1, 200 + 200]
        scores = [-0.01, math.log(0.9), -0.01, math.log(0.5), -0.01]
        cues = seg.cues_from_tokens(ids, tokens, chunk=chunk, token_logprobs=scores)
        assert [c["text"] for c in cues] == ["hot", "to"]
        assert [w["word"] for w in cues[0]["words"]] == ["hot"]
        assert [w["word"] for w in cues[1]["words"]] == ["to"]
        assert cues[1]["words"][0]["probability"] == pytest.approx(0.5, rel=1e-5)

    def test_the_result_publishes_words_per_segment(self, tokens, tmp_path):
        """End to end through the loop, so the plumbing is covered and not just the helper."""

        class _Scoring(RunnerStub):
            def __init__(self, tokens):
                self.tokens = tokens
                self.mel_params = {
                    "chunk_length": 30,
                    "sampling_rate": 16000,
                    "n_mels": 80,
                    "n_fft": 400,
                    "hop_length": 160,
                }

            def transcribe_chunk(self, samples, *, prompt_ids, beam_size=1, temperature=0.0):  # noqa: ARG002
                ids = [250, 0, 1, 2, 300]
                return ids, -0.25, [-0.01, math.log(0.9), math.log(0.8), math.log(0.7), -0.01]

        wav = tmp_path / "p.wav"
        _write_silence(wav, seconds=10.0)
        result = handler_mod.transcribe_file(str(wav), runner=_Scoring(tokens), language="en")
        words = result["segments"][0]["words"]
        assert [w["word"] for w in words] == ["hot", "to", "go"]
        assert all(0.0 < w["probability"] <= 1.0 for w in words)


class TestQualitySignals:
    def test_repetition_raises_the_compression_ratio_above_the_loop_threshold(self):
        looped = "hot to go " * 60
        assert seg.compression_ratio(looped) > seg.COMPRESSION_RATIO_LOOP_THRESHOLD
        assert seg.quality_signals(text=looped, avg_logprob=-0.2, no_speech_prob=None)[
            "probableLoop"
        ]

    def test_ordinary_prose_is_not_flagged_as_a_loop(self):
        prose = (
            "She walked out into the evening air and the street was quiet, "
            "with only a single light burning in an upstairs window somewhere."
        )
        assert not seg.quality_signals(text=prose, avg_logprob=-0.3, no_speech_prob=None)[
            "probableLoop"
        ]

    def test_empty_text_is_zero_not_a_division_by_zero(self):
        assert seg.compression_ratio("") == 0.0

    def test_the_score_is_the_per_token_geometric_mean_probability(self):
        signals = seg.quality_signals(text="hello", avg_logprob=0.0, no_speech_prob=None)
        assert signals["score"] == pytest.approx(1.0)
        signals = seg.quality_signals(text="hello", avg_logprob=-1.0, no_speech_prob=None)
        assert signals["score"] == pytest.approx(0.367879, abs=1e-5)

    def test_a_missing_logprob_publishes_None_not_a_low_score(self):
        """A consumer thresholding on score cannot tell 'bad' from 'unmeasured'."""
        signals = seg.quality_signals(text="hello", avg_logprob=None, no_speech_prob=None)
        assert signals["score"] is None
        assert signals["avgLogprob"] is None


class TestTheWavReaderRefusesRatherThanResamples:
    """Converting here would move a decode decision out of the node that owns it."""

    @staticmethod
    def _write(path: pathlib.Path, *, rate: int, channels: int, width: int, frames: int) -> None:
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(channels)
            handle.setsampwidth(width)
            handle.setframerate(rate)
            handle.writeframes(
                struct.pack("<" + "h" * frames * channels, *([1000] * frames * channels))
            )

    def test_a_16k_mono_wav_reads_to_float32_in_range(self, tmp_path: pathlib.Path):
        path = tmp_path / "ok.wav"
        self._write(path, rate=16000, channels=1, width=2, frames=1600)
        samples = audio_io.read_wav_mono16k(str(path))
        assert samples.dtype == np.float32
        assert len(samples) == 1600
        assert audio_io.duration_seconds(samples) == pytest.approx(0.1)
        assert samples.min() >= -1.0 and samples.max() < 1.0

    def test_the_analysis_master_rate_is_refused_with_the_fix_named(self, tmp_path: pathlib.Path):
        path = tmp_path / "master.wav"
        self._write(path, rate=44100, channels=2, width=2, frames=441)
        with pytest.raises(audio_io.AudioFormatError, match="asr_derivative"):
            audio_io.read_wav_mono16k(str(path))

    def test_stereo_at_the_right_rate_is_still_refused(self, tmp_path: pathlib.Path):
        path = tmp_path / "stereo.wav"
        self._write(path, rate=16000, channels=2, width=2, frames=160)
        with pytest.raises(audio_io.AudioFormatError, match="mono"):
            audio_io.read_wav_mono16k(str(path))

    def test_an_empty_wav_is_an_empty_array_not_an_error(self, tmp_path: pathlib.Path):
        path = tmp_path / "empty.wav"
        self._write(path, rate=16000, channels=1, width=2, frames=0)
        assert len(audio_io.read_wav_mono16k(str(path))) == 0

    def test_int16_is_scaled_by_32768_so_the_negative_extreme_is_exactly_minus_one(
        self, tmp_path: pathlib.Path
    ):
        path = tmp_path / "extreme.wav"
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16000)
            handle.writeframes(struct.pack("<hh", -32768, 32767))
        samples = audio_io.read_wav_mono16k(str(path))
        assert samples[0] == pytest.approx(-1.0)
        assert samples[1] < 1.0


class TestTheBundleIsAllOrNothing:
    """A partial load starts, answers, and is wrong."""

    def _pin(self, name: str) -> dict:
        return {"s3Uri": f"s3://b/{name}", "sha256": "0" * 64}

    def test_a_complete_manifest_parses(self):
        raw = {member: self._pin(member) for member in assets.REQUIRED_MEMBERS}
        bundle = assets.validate_bundle(raw)
        assert set(bundle) == set(assets.REQUIRED_MEMBERS)

    def test_every_missing_member_is_named_in_one_error(self):
        raw = {assets.REQUIRED_MEMBERS[0]: self._pin(assets.REQUIRED_MEMBERS[0])}
        with pytest.raises(assets.AssetConfigError) as excinfo:
            assets.validate_bundle(raw)
        message = str(excinfo.value)
        for member in assets.REQUIRED_MEMBERS[1:]:
            assert member in message

    def test_an_unset_bundle_is_refused_as_unverifiable(self):
        with pytest.raises(assets.AssetConfigError, match="cannot be verified"):
            assets.bundle_from_env({})

    def test_the_pins_come_from_the_verified_manifest(self):
        files = {m: m.encode() for m in assets.REQUIRED_MEMBERS}
        env, s3 = _remote_bundle(files)
        bundle = assets.bundle_from_env(env, s3_client=s3)
        assert set(bundle) == set(assets.REQUIRED_MEMBERS)
        assert bundle["tokenizer.json"]["s3Uri"] == env["MEDIALAKE_BUNDLE_URI"] + "tokenizer.json"
        env["MEDIALAKE_BUNDLE_DIGEST"] = "0" * 64
        with pytest.raises(assets.AssetConfigError, match="cannot be verified"):
            assets.bundle_from_env(env, s3_client=s3)

    def test_a_digest_mismatch_deletes_the_partial_and_refuses(self, tmp_path: pathlib.Path):
        class _S3:
            def download_file(self, _bucket, _key, dest):
                pathlib.Path(dest).write_bytes(b"not the reviewed bytes")

        bundle = {"config.json": {"s3Uri": "s3://b/config.json", "sha256": "a" * 64}}
        with pytest.raises(assets.AssetIntegrityError, match="not the reviewed artifact"):
            assets.ensure_bundle(bundle, s3_client=_S3(), cache_root=str(tmp_path))
        assert not (tmp_path / "config.json.partial").exists()
        assert not (tmp_path / "config.json").exists()

    def test_a_cached_member_is_not_redownloaded(self, tmp_path: pathlib.Path):
        calls = []

        class _S3:
            def download_file(self, _bucket, _key, dest):
                calls.append(dest)
                pathlib.Path(dest).write_bytes(b"x")

        (tmp_path / "config.json").write_bytes(b"already here")
        bundle = {"config.json": {"s3Uri": "s3://b/config.json", "sha256": "a" * 64}}
        paths = assets.ensure_bundle(bundle, s3_client=_S3(), cache_root=str(tmp_path))
        assert calls == []
        assert paths["config.json"].endswith("config.json")


handler_mod = _load("handler")


class TestRegionSpansResolveAgainstTheRealAudio:
    """Region handling, where an off-by-one offset is invisible in the output.

    A mistimed lyric is still a plausible lyric. These pin the three ways the span
    resolution can be wrong without erroring: the no-regions default silently becoming a
    special case that behaves differently, the open-ended `endMs == 0` encoding not being
    honoured (the same dual encoding that cost B4 a full HTDemucs re-run), and a region
    past the end of the file being clamped into a zero-length span instead of dropped.
    """

    def test_no_regions_is_the_whole_file(self):
        # Every asset in the pipeline today, since there is no music detector yet.
        assert handler_mod._resolve_spans(None, total_seconds=120.0) == [(0.0, 120.0)]
        assert handler_mod._resolve_spans([], total_seconds=120.0) == [(0.0, 120.0)]

    def test_end_ms_zero_means_to_the_end_of_the_file(self):
        """The same open-ended encoding the separation and structure paths use."""
        spans = handler_mod._resolve_spans([{"startMs": 30_000, "endMs": 0}], total_seconds=120.0)
        assert spans == [(30.0, 120.0)]

    def test_a_missing_end_is_the_same_claim_as_zero(self):
        assert handler_mod._resolve_spans([{"startMs": 0}], total_seconds=90.0) == [(0.0, 90.0)]

    def test_an_end_past_the_audio_is_clamped(self):
        spans = handler_mod._resolve_spans([{"startMs": 0, "endMs": 500_000}], total_seconds=120.0)
        assert spans == [(0.0, 120.0)]

    def test_a_region_entirely_past_the_audio_is_DROPPED_not_clamped_to_zero(self):
        """Clamping would publish cues for audio that does not exist."""
        spans = handler_mod._resolve_spans(
            [{"startMs": 0, "endMs": 10_000}, {"startMs": 200_000, "endMs": 260_000}],
            total_seconds=120.0,
        )
        assert spans == [(0.0, 10.0)]

    def test_an_inverted_region_is_dropped(self):
        assert (
            handler_mod._resolve_spans([{"startMs": 60_000, "endMs": 30_000}], total_seconds=120.0)
            == []
        )

    def test_a_negative_start_is_floored_at_zero(self):
        spans = handler_mod._resolve_spans(
            [{"startMs": -5_000, "endMs": 20_000}], total_seconds=120.0
        )
        assert spans == [(0.0, 20.0)]

    def test_several_regions_are_kept_in_order(self):
        spans = handler_mod._resolve_spans(
            [
                {"startMs": 0, "endMs": 30_000},
                {"startMs": 45_000, "endMs": 75_000},
            ],
            total_seconds=120.0,
        )
        assert spans == [(0.0, 30.0), (45.0, 75.0)]


class TestRegionCuesAreRebasedToAssetTime:
    """The end-to-end shape of the region path, with the model faked out.

    Only the arithmetic is under test — a real decode would make this a model test
    rather than a rebasing test.
    """

    class _FakeRunner(RunnerStub):
        """Emits one cue per chunk, at a fixed offset inside the chunk."""

        def __init__(self, tokens, *, chunk_length: int = 30, rate: int = 16000) -> None:
            self.tokens = tokens
            self.mel_params = {
                "chunk_length": chunk_length,
                "sampling_rate": rate,
                "n_mels": 80,
                "n_fft": 400,
                "hop_length": 160,
            }
            self.calls: list[int] = []

        def transcribe_chunk(self, samples, *, prompt_ids, beam_size=1, temperature=0.0):  # noqa: ARG002
            self.calls.append(len(samples))
            # <|1.00|> hot to go <|2.00|> — chunk-relative, as the model emits.
            return [250, 0, 1, 2, 300], -0.25, [-0.25] * 5

    def test_a_regions_cues_land_at_the_regions_offset(self, tokens, tmp_path):
        wav = tmp_path / "a.wav"
        _write_silence(wav, seconds=120.0)
        runner = self._FakeRunner(tokens)

        result = handler_mod.transcribe_file(
            str(wav), runner=runner, language="en", regions=[{"startMs": 45_000, "endMs": 60_000}]
        )
        assert len(result["segments"]) == 1
        start = result["segments"][0]["timeRange"]["startTime"]["value"]
        # 45 s region offset + 1 s chunk-relative cue start.
        assert start == pytest.approx(46.0)

    @pytest.mark.parametrize(
        ("regions", "expected_starts"),
        [
            ([{"startMs": 0, "endMs": 20_000}], [1.0]),
            (
                [{"startMs": 0, "endMs": 20_000}, {"startMs": 60_000, "endMs": 80_000}],
                [1.0, 61.0],
            ),
            (
                [{"startMs": 10_000, "endMs": 25_000}, {"startMs": 90_000, "endMs": 110_000}],
                [11.0, 91.0],
            ),
        ],
    )
    def test_each_region_is_rebased_by_its_own_start(
        self, tokens, tmp_path, regions, expected_starts
    ):
        """The multi-region cases catch rebasing every region by the FIRST region's
        start — a bug that looks correct on any single-region asset, which is every
        asset in the pipeline today, so it would ship."""
        wav = tmp_path / "b.wav"
        _write_silence(wav, seconds=120.0)
        runner = self._FakeRunner(tokens)

        result = handler_mod.transcribe_file(
            str(wav), runner=runner, language="en", regions=regions
        )
        starts = [s["timeRange"]["startTime"]["value"] for s in result["segments"]]
        assert starts == pytest.approx(expected_starts)

    def test_only_the_region_audio_is_handed_to_the_model(self, tokens, tmp_path):
        """A 15-second region must not send 120 seconds of samples."""
        wav = tmp_path / "c.wav"
        _write_silence(wav, seconds=120.0)
        runner = self._FakeRunner(tokens)

        handler_mod.transcribe_file(
            str(wav), runner=runner, language="en", regions=[{"startMs": 45_000, "endMs": 60_000}]
        )
        assert runner.calls == [15 * 16000]

    def test_the_whole_file_path_still_chunks(self, tokens, tmp_path):
        wav = tmp_path / "d.wav"
        _write_silence(wav, seconds=70.0)
        runner = self._FakeRunner(tokens)

        result = handler_mod.transcribe_file(str(wav), runner=runner, language="en")
        # 70 s at 30 s chunks with 5 s overlap = 3 chunks.
        assert len(runner.calls) == 3
        assert result["durationSeconds"] == pytest.approx(70.0, abs=0.01)

    def test_the_reported_duration_is_the_ASSET_not_the_regions(self, tokens, tmp_path):
        """`durationSeconds` describes the media, so a caller can clamp against it."""
        wav = tmp_path / "e.wav"
        _write_silence(wav, seconds=120.0)
        runner = self._FakeRunner(tokens)
        result = handler_mod.transcribe_file(
            str(wav), runner=runner, language="en", regions=[{"startMs": 10_000, "endMs": 20_000}]
        )
        assert result["durationSeconds"] == pytest.approx(120.0, abs=0.01)


def _write_silence(path: pathlib.Path, *, seconds: float) -> None:
    frames = int(seconds * 16000)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * frames)


class TestTheDecoderGraphSignatureIsDiscoveredNotAssumed:
    """Optimum has changed these names across versions; a wrong guess is silent."""

    def test_the_two_cache_families_are_told_apart(self):
        roles = handler_mod.classify_decoder_inputs(
            [
                "input_ids",
                "encoder_hidden_states",
                "use_cache_branch",
                "past_key_values.0.decoder.key",
                "past_key_values.0.decoder.value",
                "past_key_values.0.encoder.key",
                "past_key_values.0.encoder.value",
            ]
        )
        assert roles["self_kv"] == [
            "past_key_values.0.decoder.key",
            "past_key_values.0.decoder.value",
        ]
        assert roles["cross_kv"] == [
            "past_key_values.0.encoder.key",
            "past_key_values.0.encoder.value",
        ]

    def test_the_self_cross_naming_variant_is_also_understood(self):
        roles = handler_mod.classify_decoder_inputs(
            [
                "input_ids",
                "encoder_hidden_states",
                "past_key_values.0.self.key",
                "past_key_values.0.cross.value",
            ]
        )
        assert roles["self_kv"] == ["past_key_values.0.self.key"]
        assert roles["cross_kv"] == ["past_key_values.0.cross.value"]

    def test_an_export_with_no_cache_branch_is_fine(self):
        roles = handler_mod.classify_decoder_inputs(["input_ids", "encoder_hidden_states"])
        assert roles["use_cache_branch"] is None

    def test_an_unclassifiable_input_is_refused_rather_than_ignored(self):
        """Guessing would misfeed a cache, which degrades the transcript silently."""
        with pytest.raises(handler_mod.TranscriptionRequestError, match="cannot classify"):
            handler_mod.classify_decoder_inputs(
                ["input_ids", "encoder_hidden_states", "something_new"]
            )

    def test_a_graph_missing_the_essentials_is_refused(self):
        with pytest.raises(handler_mod.TranscriptionRequestError, match="exposes no input_ids"):
            handler_mod.classify_decoder_inputs(["encoder_hidden_states"])

    def test_the_kv_shape_comes_from_the_reviewed_config(self):
        shape = handler_mod.kv_cache_shape(
            {"decoder_attention_heads": 12, "d_model": 768}, past_length=7
        )
        assert shape == (1, 12, 7, 64)

    def test_a_config_without_the_dimensions_is_refused_not_assumed(self):
        with pytest.raises(handler_mod.TranscriptionRequestError, match="refusing to assume"):
            handler_mod.kv_cache_shape({"d_model": 768}, past_length=0)


class TestThePromptForcesTimestamps:
    def test_notimestamps_is_never_in_the_prompt(self, tokens):
        """Suppressing timestamps returns one undifferentiated block.

        That would satisfy "lyrics" and fail "TIMESTAMPED lyrics", which is the AC.
        """
        prompt = handler_mod.initial_prompt_ids(tokens, language="en", translate=False)
        assert tokens.no_timestamps_id not in prompt
        assert prompt == [tokens.sot_id, tokens.language_id("en"), tokens.transcribe_id]

    def test_omitting_the_language_is_REFUSED_rather_than_silently_empty(self, tokens):
        """This test asserted the opposite until the pipeline proved the opposite wrong.

        It read "omitting the language leaves detection to the model", which is what the
        docstring claimed and what Whisper does NOT do from a missing tag: real Whisper
        runs a detection pass and then FORCES the winning tag in. With the tag absent the
        decode returns ZERO cues — measured 29 with language='en' and 0 without, same
        audio, same image.

        The old behaviour was worse than an error because it was invisible: the node
        reported LYRICS_EMPTY, the metadata writers no-op'd on skipIfEmpty, and the
        pipeline SUCCEEDED having published nothing, which is exactly what an instrumental
        track looks like. So this refuses, and the message says why.
        """
        with pytest.raises(handler_mod.TranscriptionRequestError, match="cannot auto-detect"):
            handler_mod.initial_prompt_ids(tokens, language=None, translate=False)

    def test_translate_selects_the_other_task_token(self, tokens):
        prompt = handler_mod.initial_prompt_ids(tokens, language="en", translate=True)
        assert prompt[-1] == tokens.translate_id

    def test_an_unsupported_language_is_refused_with_guidance(self, tokens):
        with pytest.raises(handler_mod.TranscriptionRequestError, match="ISO 639-1"):
            handler_mod.initial_prompt_ids(tokens, language="qq", translate=False)


class TestLogitsRulesAreWhatMakeCuesExistAtAll:
    """Every rule here was learned by running the real graph, and each one is load-bearing.

    Without suppression the model's highest-probability token after
    ``<|sot|> <|en|> <|transcribe|>`` is ``<|notimestamps|>``. Measured: 200 tokens of text
    and exactly ONE timestamp, so no cue ever closed and the segment list came back empty
    while the transcript looked fine. Not appending the token to the prompt — which the
    first implementation was careful about — achieves nothing, because the model picks it.

    Without the pairing and monotonicity rules the model opens one cue and runs to the step
    budget. Without the sum-probability rule a fluent model keeps preferring the next
    plausible word to closing the segment, which is the failure that reads as a loop.
    """

    @staticmethod
    def _rules(tokens, **config):
        base = {"suppress_tokens": [], "begin_suppress_tokens": []}
        base.update(config)
        return handler_mod.LogitsRules(tokens, base)

    def _flat(self, tokens):
        """A uniform logit row, so any masking is visible as -inf."""
        return np.zeros(tokens.timestamp_begin + 1501, dtype=np.float64)

    def test_notimestamps_is_suppressed_even_when_absent_from_the_prompt(self, tokens):
        """The bug that produced a fluent transcript and ZERO cues.

        Isolated with a dominant text token: on a flat row the sum-probability rule masks
        the entire text range (which contains this token id), so a naive assertion here
        passes whether or not the token is actually suppressed. That is exactly how the
        first version of this test let the regression through.
        """
        rules = self._rules(tokens)
        logits = self._flat(tokens)
        logits[7] = 60.0
        out = rules.apply(logits, [])
        assert out[tokens.no_timestamps_id] == -np.inf
        # ...and the comparison that makes it meaningful: an ordinary text token nearby is
        # NOT masked, so the -inf above is this rule and not a blanket range mask.
        assert np.isfinite(out[7])

    def test_the_configs_suppress_list_is_applied(self, tokens):
        rules = self._rules(tokens, suppress_tokens=[1, 2])
        out = rules.apply(self._flat(tokens), [])
        assert out[1] == -np.inf
        assert out[2] == -np.inf

    def test_begin_suppress_applies_only_at_the_first_position(self, tokens):
        """Isolated with a dominant text token, so no OTHER rule masks the text range.

        A naive version of this test used a flat row and a single leading timestamp, and
        passed for the wrong reason: at that state the open-cue rule masks the whole text
        range anyway, so it proved nothing about begin_suppress.
        """
        rules = self._rules(tokens, begin_suppress_tokens=[5])
        logits = self._flat(tokens)
        logits[7] = 60.0  # keeps the sum-probability rule from masking text
        first = rules.apply(logits, [])
        later = rules.apply(logits, [7])
        assert first[5] == -np.inf
        assert np.isfinite(later[5])

    def test_the_windows_opening_timestamp_is_followed_by_TEXT(self, tokens):
        """The case whose old expectation cost the first cue of every decode window.

        This test used to assert the opposite — that a lone `<|0.00|>` blocks text and owes
        a second timestamp — and the implementation matched it. Whisper's grammar is
        `<|start|> text… <|end|>`, so the token after the window's opening timestamp is a
        word. Forcing a timestamp there gives the model no choice but to emit an empty
        `<|0.00|>`–`<|X|>` pair, which carries no text, is correctly dropped downstream, and
        silently moves the start of the transcript to X.

        Upstream Whisper gets this right by treating a MISSING penultimate token as a
        timestamp (`len(seq) < 2 or seq[-2] >= timestamp_begin`); this had `len(seq) > 1 and
        …`. Measured cost on the diarization clip: 3.840 s, 3.860 s and 6.120 s of speech
        skipped at the head of three spans, and a fourth span that returned nothing at all.
        """
        rules = self._rules(tokens)

        out = rules.apply(self._flat(tokens), [tokens.timestamp_begin])

        assert np.all(out[tokens.timestamp_begin :] == -np.inf), (
            "no second timestamp may follow the opening one — text must come first"
        )
        assert np.any(np.isfinite(out[: tokens.timestamp_begin])), "text must be reachable"

    def test_a_timestamp_that_CLOSED_a_cue_is_followed_by_a_timestamp_or_the_end(self, tokens):
        """The genuine 'must say when' case, and the one the old test conflated with the
        opening timestamp: a single timestamp arriving AFTER text has closed a cue, so the
        next token opens the following one — or ends the sequence.

        EOS must stay reachable here. `text <|t|> EOS` is Whisper's own way of saying "no
        more speech" (openai/whisper masks `[:eot]`, not `[:eot + 1]`), and this test used to
        pin the opposite. With EOS refused the model was forced to open a cue it had nothing
        to put in and filled it with a loop over the zero padding.
        """
        rules = self._rules(tokens)

        # <|0.00|> word <|1.00|> — the last timestamp closed a cue.
        generated = [tokens.timestamp_begin, 0, tokens.timestamp_begin + 50]
        logits = self._flat(tokens)
        # A model that wants to stop. On a flat row the 1451 legal timestamps outweigh EOS and
        # the sum-probability rule (correctly) forces a timestamp, which would hide the mask.
        logits[tokens.eos_id] = 60.0
        out = rules.apply(logits, generated)

        text = np.ones(tokens.timestamp_begin, dtype=bool)
        text[tokens.eos_id] = False
        assert np.all(out[: tokens.timestamp_begin][text] == -np.inf), "no text after a close"
        assert np.isfinite(out[tokens.eos_id]), "the sequence may end after a closed cue"
        assert np.any(np.isfinite(out[tokens.timestamp_begin :]))

    def test_the_next_cue_may_open_where_the_last_closed_but_not_before(self, tokens):
        """After `<|0.00|> word <|1.00|>` the opening timestamp of the next cue is >= 1.00.

        The old rule put no floor here at all, so a decode could reopen at an EARLIER time
        than it had just closed and re-transcribe audio it had already covered.
        """
        rules = self._rules(tokens)
        generated = [tokens.timestamp_begin, 0, tokens.timestamp_begin + 50]
        logits = self._flat(tokens)
        logits[tokens.eos_id] = -50.0  # keep the row about timestamps, not about ending
        out = rules.apply(logits, generated)
        assert np.all(out[tokens.timestamp_begin : tokens.timestamp_begin + 50] == -np.inf)
        assert np.isfinite(out[tokens.timestamp_begin + 50])

    def test_three_timestamps_in_a_row_are_impossible(self, tokens):
        rules = self._rules(tokens)
        generated = [tokens.timestamp_begin, tokens.timestamp_begin + 50]
        out = rules.apply(self._flat(tokens), generated)
        assert np.all(out[tokens.timestamp_begin :] == -np.inf)

    def test_a_cue_has_nonzero_length(self, tokens):
        """Monotonicity, and openai/whisper's "force each segment to have a nonzero length".

        A cue opened at +100 cannot close at +100. The old rule allowed the equal timestamp,
        which is what let a decode stack zero-length cues on one instant and loop there —
        measured as fifteen "sat down" cues at a single timestamp.
        """
        rules = self._rules(tokens)
        # A cue opened at +100, then text; its closing timestamp must be > +100.
        generated = [tokens.timestamp_begin, tokens.timestamp_begin + 100, 0]
        out = rules.apply(self._flat(tokens), generated)
        assert np.all(out[tokens.timestamp_begin : tokens.timestamp_begin + 101] == -np.inf)
        assert np.isfinite(out[tokens.timestamp_begin + 101])

    def test_the_initial_timestamp_is_bounded(self, tokens):
        """A late first cue means the model decided to skip audio it was given."""
        rules = self._rules(tokens, max_initial_timestamp_index=50)
        out = rules.apply(self._flat(tokens), [])
        assert np.isfinite(out[tokens.timestamp_begin + 50])
        assert out[tokens.timestamp_begin + 51] == -np.inf

    def test_the_sum_probability_rule_forces_a_timestamp(self, tokens):
        """The rule that actually closes cues.

        Many low-probability timestamps can outweigh the single best word, and when they do
        Whisper commits to a boundary. With a flat row the 1501 timestamp slots dominate
        the text slots, so text must be masked out.
        """
        rules = self._rules(tokens)
        out = rules.apply(self._flat(tokens), [0])
        assert np.all(out[: tokens.timestamp_begin] == -np.inf)

    def test_a_dominant_text_token_still_wins(self, tokens):
        """The rule must not force a timestamp when the model is confident about a word."""
        rules = self._rules(tokens)
        logits = self._flat(tokens)
        logits[7] = 60.0  # overwhelming single text token
        out = rules.apply(logits, [0])
        assert np.isfinite(out[7])

    def test_the_input_row_is_not_mutated(self, tokens):
        """The caller reuses the logits array; masking in place would corrupt it."""
        rules = self._rules(tokens, suppress_tokens=[3])
        logits = self._flat(tokens)
        rules.apply(logits, [])
        assert logits[3] == 0.0


class TestTheRepetitionBanIsWhatBoundsARunawayDecode:
    """The guard the temperature ladder was supposed to be and measurably was not.

    The failure: 447 words of one phrase, 0.2865 docWER against 0.1938 for the same
    transcript with the span cut out. `best_of=5` sampling could not rescue it, because five
    draws from a degenerate distribution are five degenerate hypotheses — all failing the
    compression test, so the settle rule correctly kept the beam result and the loop with it.

    This bans the loop where it is generated instead. Neither Whisper nor m2cv6 does this, so
    it is a deliberate deviation rather than a parity item.
    """

    @staticmethod
    def _rules(tokens, **kwargs):
        base = {"suppress_tokens": [], "begin_suppress_tokens": []}
        return handler_mod.LogitsRules(tokens, base, **kwargs)

    def _flat(self, tokens):
        return np.zeros(tokens.timestamp_begin + 1501, dtype=np.float64)

    def test_a_third_repeat_of_a_phrase_is_refused(self, tokens):
        """`1 2 3` three times over makes the 4-gram `(1,2,3,1)` occur twice, so the token
        that would open a fourth pass is masked. The bound is ~3 cycles rather than the step
        budget: for the measured three-token cycle that is nine tokens instead of 447 words.
        """
        rules = self._rules(tokens)
        logits = self._flat(tokens)
        logits[1] = 60.0  # the looping token, and confidently so

        out = rules.apply(logits, [1, 2, 3, 1, 2, 3, 1, 2, 3])

        assert out[1] == -np.inf

    def test_two_passes_are_left_alone(self, tokens):
        """Real speech and especially song repeat on purpose. A ban at the first repeat would
        trade a rare catastrophic error for a frequent small one, so `1 2 3 1 2 3` is not yet
        a loop and the token that continues it stays available."""
        rules = self._rules(tokens)
        logits = self._flat(tokens)
        logits[1] = 60.0

        out = rules.apply(logits, [1, 2, 3, 1, 2, 3])

        assert np.isfinite(out[1])

    def test_an_unrepeated_hypothesis_is_untouched(self, tokens):
        """The ban must cost nothing on ordinary text — same row, same masking as before it
        existed."""
        banned = self._rules(tokens)
        off = self._rules(tokens, repeat_ngram_size=0)
        logits = self._flat(tokens)
        logits[1] = 60.0

        with_ban = banned.apply(logits, [1, 2, 3, 4, 5, 6])
        without = off.apply(logits, [1, 2, 3, 4, 5, 6])

        assert np.array_equal(with_ban, without)

    def test_it_starves_the_looping_token_so_the_cue_can_CLOSE(self, tokens):
        """The interaction that makes the ban work, and the reason it runs BEFORE the
        sum-probability rule.

        Masking the looping word does not by itself end a loop — the model takes its second
        choice and cycles on that. What ends it is that the sum-probability rule then sees a
        distribution whose best text token is weak, so the mass over the 1501 timestamp slots
        wins and a cue boundary is forced. The ban's job is to stop starving the one rule
        that can terminate the segment.
        """
        rules = self._rules(tokens)
        logits = self._flat(tokens)
        logits[1] = 60.0

        looping = rules.apply(logits, [1, 2, 3, 1, 2, 3, 1, 2, 3])
        fluent = rules.apply(logits, [1, 2, 3])

        assert np.all(looping[: tokens.timestamp_begin] == -np.inf), (
            "with its dominant token banned the row must fall to the timestamps"
        )
        assert np.any(np.isfinite(looping[tokens.timestamp_begin :]))
        assert np.isfinite(fluent[1]), "the same row without the loop still says the word"

    def test_timestamps_do_not_break_the_history_apart(self, tokens):
        """Cue boundaries are structure, not language.

        Counting them would make a phrase re-emitted in the NEXT cue a different n-gram —
        `<|t|> <|t|> 1 2` never matches `2 3 1 2` — and the long runaways span cue
        boundaries, so that is precisely the case that would escape. Shown at
        `max_occurrences=1` so one prior pass is enough to isolate the filtering.
        """
        rules = self._rules(tokens, repeat_ngram_max_occurrences=1)
        logits = self._flat(tokens)
        logits[1] = 60.0
        begin = tokens.timestamp_begin

        # 1 2 3 </cue> <cue> 1 2 3 — one phrase, twice, across a boundary.
        out = rules.apply(logits, [1, 2, 3, begin + 10, begin + 20, 1, 2, 3])

        assert out[1] == -np.inf

    def test_something_is_always_still_reachable(self, tokens):
        """A ban that masked every option would make the hypothesis undecodable. The set is
        bounded by the distinct tokens that followed this exact context, so text survives —
        asserted on a row where no other rule is masking, to prove the ban is not the thing
        emptying it."""
        rules = self._rules(tokens, repeat_ngram_max_occurrences=1)
        logits = self._flat(tokens)
        logits[1] = 60.0
        logits[2] = 59.0

        out = rules.apply(logits, [1, 2, 3, 1, 2, 3])

        assert np.any(np.isfinite(out))

    def test_the_ban_never_masks_the_end_of_sequence(self, tokens):
        """Defence in depth. ``eos_id`` is below ``timestamp_begin``, so it survives the text
        filter, and a hypothesis that cannot terminate is worse than one that repeats. EOS
        does not appear in a real ``generated`` list — the decode stops at it — so this
        history is fabricated to exercise the guard directly."""
        rules = self._rules(tokens, repeat_ngram_max_occurrences=1)
        eos = tokens.eos_id
        logits = self._flat(tokens)
        logits[1] = 60.0

        out = rules.apply(logits, [1, 2, eos, 5, 1, 2, eos])

        assert np.isfinite(out[eos])


class TestTheModelsInputCeilingIsActuallyEnforced:
    """``AUDIO_MAX_INPUT_SECONDS`` was set by CDK on every audio function and read by nothing.

    The recorded intent is "a job that cannot finish should be refused with a number, not
    killed at 15 minutes with a truncated log". Until this existed, the second thing was what
    happened: the decode ran to the Lambda timeout and surfaced as ``ExternalJobFailed`` with a
    log ending mid-decode.
    """

    def test_the_variable_is_read(self):
        assert handler_mod.resolve_max_input_seconds({"AUDIO_MAX_INPUT_SECONDS": "300"}) == 300.0

    def test_absent_means_unbounded(self):
        assert handler_mod.resolve_max_input_seconds({}) is None

    def test_zero_means_unbounded(self):
        """Which is what an image-only model with no ceiling configures."""
        assert handler_mod.resolve_max_input_seconds({"AUDIO_MAX_INPUT_SECONDS": "0"}) is None

    def test_nonsense_is_unbounded_rather_than_fatal(self):
        """This resolves on the request path; an operator's typo must not stop transcription."""
        assert handler_mod.resolve_max_input_seconds({"AUDIO_MAX_INPUT_SECONDS": "five"}) is None

    def test_content_under_the_ceiling_passes(self):
        handler_mod.refuse_over_long_input(299.0, 300.0)

    def test_content_over_the_ceiling_is_refused_with_both_numbers(self):
        with pytest.raises(handler_mod.TranscriptionRequestError) as excinfo:
            handler_mod.refuse_over_long_input(412.5, 300.0)
        message = str(excinfo.value)
        assert "412.5" in message
        assert "300" in message

    def test_an_unbounded_ceiling_refuses_nothing(self):
        handler_mod.refuse_over_long_input(9999.0, None)

    def test_it_is_the_REGIONS_that_are_measured_not_the_file(self, tokens, tmp_path):
        """The trap that would have taken the whole pipeline down.

        Every diarization request passes the WHOLE asset's WAV plus the speech regions of one
        window. A file-length check would refuse a 3070-second asset for a 90-second window, so
        the ceiling has to be against the audio that will actually be decoded.
        """
        wav = tmp_path / "audio.wav"
        _write_silence(wav, seconds=40.0)

        class _Runner(RunnerStub):
            mel_params = {"sampling_rate": 16000, "chunk_length": 30}

            def __init__(self, tokens):
                self.tokens = tokens
                self.generation_config: dict = {}

            def transcribe_chunk(self, samples, **kwargs):  # noqa: ARG002
                return [], 0.0, []

        # 40 s of file, 5 s of regions, 10 s ceiling: the file is over it, the content is not.
        handler_mod.transcribe_file(
            str(wav),
            runner=_Runner(tokens),
            language="en",
            regions=[{"startMs": 1000, "endMs": 6000}],
            max_input_seconds=10.0,
        )

        with pytest.raises(handler_mod.TranscriptionRequestError):
            handler_mod.transcribe_file(
                str(wav),
                runner=_Runner(tokens),
                language="en",
                regions=[{"startMs": 0, "endMs": 40000}],
                max_input_seconds=10.0,
            )


class TestTheBanCountsItsOwnFirings:
    """Without this the mechanism can only be inferred from transcript diffs — and that
    inference was made, and was WRONG.

    The first reading of the ban's cost compared a ban-ON transcript with a ban-OFF one and
    concluded the ban was changing clean audio. It was not: flipping the setting forces a new
    Lambda container, and the ONNX int8 decode is only reproducible WITHIN a container. Two
    runs at the same setting on different containers differ by as much as the supposed effect.
    A count of actual firings settles it without an A/B at all.
    """

    @staticmethod
    def _rules(tokens, **kwargs):
        return handler_mod.LogitsRules(
            tokens, {"suppress_tokens": [], "begin_suppress_tokens": []}, **kwargs
        )

    def _flat(self, tokens):
        return np.zeros(tokens.timestamp_begin + 1501, dtype=np.float64)

    def test_an_inert_ban_counts_nothing(self, tokens):
        rules = self._rules(tokens)
        logits = self._flat(tokens)
        logits[1] = 60.0

        rules.apply(logits, [1, 2, 3, 4, 5, 6])

        assert rules.repeat_ban_steps == 0
        assert rules.repeat_ban_tokens == 0

    def test_a_firing_is_counted_once_per_step_and_by_token(self, tokens):
        rules = self._rules(tokens, repeat_ngram_max_occurrences=1)
        logits = self._flat(tokens)
        logits[1] = 60.0

        # Two distinct tokens have followed the context `(2,3)`… `(1,2,3)`: `1` and `9`.
        rules.apply(logits, [1, 2, 3, 9, 7, 1, 2, 3, 1, 4, 1, 2, 3])

        assert rules.repeat_ban_steps == 1
        assert rules.repeat_ban_tokens >= 1

    def test_the_counters_accumulate_because_callers_take_a_delta(self, tokens):
        """The rules object outlives a warm invocation, so absolute values are meaningless and
        a reset would race a beam search. ``transcribe_file`` snapshots and subtracts."""
        rules = self._rules(tokens, repeat_ngram_max_occurrences=1)
        logits = self._flat(tokens)
        logits[1] = 60.0
        history = [1, 2, 3, 1, 2, 3]

        rules.apply(logits, history)
        first = rules.repeat_ban_steps
        rules.apply(logits, history)

        assert first == 1
        assert rules.repeat_ban_steps == 2

    def test_a_firing_that_changed_nothing_is_not_counted_as_a_BITE(self, tokens):
        """The distinction the first version of this instrumentation missed, and the reason the
        ban looked expensive on clean audio.

        Here the repeated 4-gram would complete with token 1, but the model overwhelmingly wants
        token 4. Masking 1 fires the ban and changes NOTHING — which is what 116 of 116 firings
        on a real dialogue window turned out to be.
        """
        rules = self._rules(tokens, repeat_ngram_max_occurrences=1)
        logits = self._flat(tokens)
        logits[4] = 60.0  # not the banned token

        rules.apply(logits, [1, 2, 3, 1, 2, 3])

        assert rules.repeat_ban_steps == 1
        assert rules.repeat_ban_bites == 0

    def test_a_firing_that_took_the_decoders_choice_away_IS_a_bite(self, tokens):
        rules = self._rules(tokens, repeat_ngram_max_occurrences=1)
        logits = self._flat(tokens)
        logits[1] = 60.0  # exactly the token the repeated 4-gram would complete with

        rules.apply(logits, [1, 2, 3, 1, 2, 3])

        assert rules.repeat_ban_steps == 1
        assert rules.repeat_ban_bites == 1

    def test_the_runner_publishes_all_three(self, tokens):
        """``transcribe_file`` unpacks a 3-tuple; a 2-tuple here would fail at runtime only."""
        rules = self._rules(tokens)
        assert (rules.repeat_ban_steps, rules.repeat_ban_tokens, rules.repeat_ban_bites) == (
            0,
            0,
            0,
        )


class TestBannedRepeatTokensCountsNGramsNotWords:
    """The pure half of the ban. ``max_occurrences=1`` is HuggingFace's
    ``NoRepeatNGramLogitsProcessor`` exactly; the shipped default of 2 generalises it."""

    def test_it_matches_huggingface_at_one_occurrence(self):
        assert handler_mod.banned_repeat_tokens([1, 2, 3, 1, 2, 3], size=4, max_occurrences=1) == {
            1
        }

    def test_two_occurrences_are_needed_at_the_shipped_default(self):
        once = handler_mod.banned_repeat_tokens([1, 2, 3, 1, 2, 3], size=4, max_occurrences=2)
        twice = handler_mod.banned_repeat_tokens(
            [1, 2, 3, 1, 2, 3, 1, 2, 3], size=4, max_occurrences=2
        )
        assert once == set()
        assert twice == {1}

    def test_only_ngrams_matching_the_CURRENT_context_count(self):
        """A token that repeated elsewhere in the hypothesis is irrelevant here; the ban is
        about what may follow THIS context. Getting this wrong bans common words outright."""
        # `9` followed `(7,8)` twice, but the context is `(1,2,3)`.
        history = [7, 8, 9, 7, 8, 9, 1, 2, 3]
        assert handler_mod.banned_repeat_tokens(history, size=4, max_occurrences=1) == set()

    def test_a_history_shorter_than_one_ngram_bans_nothing(self):
        assert handler_mod.banned_repeat_tokens([1, 2, 3], size=4, max_occurrences=1) == set()

    def test_size_below_two_disables_it(self):
        """Size 1 has no context at all — it would ban every token already emitted."""
        history = [1, 1, 1, 1]
        assert handler_mod.banned_repeat_tokens(history, size=1, max_occurrences=1) == set()
        assert handler_mod.banned_repeat_tokens(history, size=0, max_occurrences=1) == set()

    def test_it_bounds_a_single_token_stutter_too(self):
        """`the the the the the` is a one-token cycle, and the 4-gram machinery catches it
        without a special case: five identical tokens make `(t,t,t,t)` occur twice."""
        assert handler_mod.banned_repeat_tokens([5] * 5, size=4, max_occurrences=2) == {5}
        assert handler_mod.banned_repeat_tokens([5] * 4, size=4, max_occurrences=2) == set()

    def test_it_does_not_mutate_or_require_a_list(self):
        history = (1, 2, 3, 1, 2, 3)
        assert handler_mod.banned_repeat_tokens(history, size=4, max_occurrences=1) == {1}
        assert history == (1, 2, 3, 1, 2, 3)


class TestRepeatNgramSettingsAreOverridableForMeasurement:
    """Both numbers are readable from the environment so an A/B costs an
    ``update-function-configuration`` rather than a 15-minute image rebuild and a new digest.
    CDK sets neither, so what ships is the constant."""

    def test_the_defaults_are_the_module_constants(self):
        assert handler_mod.repeat_ngram_settings({}) == (
            handler_mod.REPEAT_NGRAM_SIZE,
            handler_mod.REPEAT_NGRAM_MAX_OCCURRENCES,
        )

    def test_both_can_be_overridden(self):
        assert handler_mod.repeat_ngram_settings(
            {"ASR_REPEAT_NGRAM_SIZE": "6", "ASR_REPEAT_NGRAM_MAX": "1"}
        ) == (6, 1)

    def test_zero_size_turns_the_ban_off(self):
        """The setting a baseline measurement needs."""
        size, _ = handler_mod.repeat_ngram_settings({"ASR_REPEAT_NGRAM_SIZE": "0"})
        assert size == 0

    def test_nonsense_is_ignored_rather_than_raised(self):
        """This runs at session construction. An operator's typo must not take the
        transcriber down — it must fall back to the shipped behaviour."""
        assert handler_mod.repeat_ngram_settings(
            {"ASR_REPEAT_NGRAM_SIZE": "four", "ASR_REPEAT_NGRAM_MAX": "0"}
        ) == (handler_mod.REPEAT_NGRAM_SIZE, handler_mod.REPEAT_NGRAM_MAX_OCCURRENCES)

    def test_an_empty_variable_is_absent(self):
        """CDK writes `EVENT_BUS_NAME: ""` into this same function's environment, so an empty
        string is a shape this deployment really produces."""
        assert handler_mod.repeat_ngram_settings(
            {"ASR_REPEAT_NGRAM_SIZE": "", "ASR_REPEAT_NGRAM_MAX": ""}
        ) == (handler_mod.REPEAT_NGRAM_SIZE, handler_mod.REPEAT_NGRAM_MAX_OCCURRENCES)

    def test_a_negative_size_is_ignored(self):
        size, _ = handler_mod.repeat_ngram_settings({"ASR_REPEAT_NGRAM_SIZE": "-4"})
        assert size == handler_mod.REPEAT_NGRAM_SIZE


class TestTheCrossAttentionCacheIsCapturedOnceFromTheFirstPass:
    """A fake decoder that reproduces the real graph's cache contract.

    This exists because the bug it catches was NOT catchable by the other tests: they all
    fake the ONNX session loosely, and the failure comes from the graph's own behaviour.
    Measured against the pinned export:

        iter 1 (use_cache_branch=False): present.*.encoder.* = (1, 12, 1500, 64)  <- real
        iter 2 (use_cache_branch=True):  present.*.encoder.* = (0, 12,    1, 64)  <- empty

    The with-past branch does not recompute the cross cache — it uses what it was fed — and
    returns placeholders in those outputs. Feeding them back destroys the cache, and the
    NEXT step fails with a Reshape error deep inside ``optimum::if`` that names a
    self-attention node, saying nothing about the cross cache that actually broke. It cost
    an hour of a debugging cycle, so the contract is pinned here rather than left to a
    comment.
    """

    HEADS = 12
    HEAD_DIM = 64
    FRAMES = 1500
    # What the fake emits once its scripted opening is exhausted. 100 is the eos_token_id
    # from the generation_config fixture, so by default the loop ends on its own; the step
    # budget test overrides this with a text token to make the loop run to the cap.
    FILLER = 100

    class _FakeSession:
        def __init__(self, outer, names, is_decoder: bool) -> None:
            self._outer = outer
            self._names = names
            self._is_decoder = is_decoder
            self.calls = 0

        def get_inputs(self):
            return [type("I", (), {"name": n})() for n in self._names]

        def get_outputs(self):
            if not self._is_decoder:
                return [type("O", (), {"name": "last_hidden_state"})()]
            outs = ["logits"]
            for layer in range(2):
                for fam in ("decoder", "encoder"):
                    for kind in ("key", "value"):
                        outs.append(f"present.{layer}.{fam}.{kind}")
            return [type("O", (), {"name": n})() for n in outs]

        def run(self, _names, feed):
            outer = self._outer
            if not self._is_decoder:
                return [np.zeros((1, outer.FRAMES, 768), dtype=np.float32)]

            self.calls += 1
            use_cache = bool(np.asarray(feed["use_cache_branch"]).reshape(-1)[0])

            # THE ASSERTION THAT CATCHES THE BUG: a cross tensor must always arrive with
            # the encoder's frame count. A destroyed cache shows up as a 0-sized batch,
            # exactly as the real graph's placeholder does.
            for name, value in feed.items():
                if ".encoder." in name and (value.shape[0] != 1 or value.shape[2] != outer.FRAMES):
                    raise RuntimeError(
                        "cross-attention cache was fed with shape "
                        f"{value.shape}; the graph would fail on a Reshape here"
                    )

            seq = feed["input_ids"].shape[1]
            past = feed["past_key_values.0.decoder.key"].shape[2]
            logits = np.zeros((1, seq, 400), dtype=np.float32)
            # Emit a timestamp, then a word, then EOS — enough to exercise three steps.
            nxt = {0: 250, 1: 0, 2: 300}.get(self.calls - 1, outer.FILLER)
            logits[0, -1, nxt] = 50.0
            out = [logits]
            for _layer in range(2):
                out.append(np.zeros((1, outer.HEADS, past + seq, outer.HEAD_DIM), np.float32))
                out.append(np.zeros((1, outer.HEADS, past + seq, outer.HEAD_DIM), np.float32))
                if use_cache:
                    # The real graph's placeholders on the with-past branch.
                    out.append(np.zeros((0, outer.HEADS, 1, outer.HEAD_DIM), np.float32))
                    out.append(np.zeros((0, outer.HEADS, 1, outer.HEAD_DIM), np.float32))
                else:
                    out.append(np.zeros((1, outer.HEADS, outer.FRAMES, outer.HEAD_DIM), np.float32))
                    out.append(np.zeros((1, outer.HEADS, outer.FRAMES, outer.HEAD_DIM), np.float32))
            return out

    def _runner(self, tmp_path, tokenizer_json, generation_config, preprocessor_config):
        decoder_inputs = ["input_ids", "encoder_hidden_states"]
        for layer in range(2):
            for fam in ("decoder", "encoder"):
                for kind in ("key", "value"):
                    decoder_inputs.append(f"past_key_values.{layer}.{fam}.{kind}")
        decoder_inputs.append("use_cache_branch")

        outer = self

        class _Ort:
            class GraphOptimizationLevel:  # noqa: N801
                ORT_ENABLE_BASIC = "basic"

            @staticmethod
            def SessionOptions():  # noqa: N802
                return type("O", (), {"graph_optimization_level": None})()

            @staticmethod
            def InferenceSession(path, _options=None):  # noqa: N802
                is_decoder = "decoder" in str(path)
                return outer._FakeSession(
                    outer, decoder_inputs if is_decoder else ["input_features"], is_decoder
                )

        for name, payload in (
            ("config.json", {"decoder_attention_heads": self.HEADS, "d_model": 768}),
            ("generation_config.json", generation_config),
            ("preprocessor_config.json", preprocessor_config),
            ("tokenizer.json", tokenizer_json),
        ):
            (tmp_path / name).write_text(json.dumps(payload))
        paths = {
            "encoder_model_int8.onnx": str(tmp_path / "enc"),
            "decoder_model_merged_int8.onnx": str(tmp_path / "decoder"),
            **{
                n: str(tmp_path / n)
                for n in (
                    "config.json",
                    "generation_config.json",
                    "preprocessor_config.json",
                    "tokenizer.json",
                )
            },
        }
        return handler_mod.WhisperRunner(paths, ort=_Ort)

    def test_the_decode_loop_never_feeds_back_a_placeholder(
        self, tokens, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        runner = self._runner(tmp_path, tokenizer_json, generation_config, preprocessor_config)
        samples = np.zeros(30 * 16000, dtype=np.float32)
        ids, _, _ = runner.transcribe_chunk(samples, prompt_ids=[tokens.sot_id])
        # Three steps ran without the fake raising, which is the whole assertion: the cross
        # cache stayed the first pass's real tensors throughout.
        assert runner._decoder.calls >= 3
        assert ids

    def test_the_step_budget_counts_the_prompt(
        self, tokens, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """``max_length`` is a POSITION cap, not a count of generated tokens.

        The model's positional embedding is sized to ``max_length`` (448 on this export) and
        the forced prompt occupies the first slots of it. Decoding ``max_length`` NEW tokens
        therefore overruns the embedding, and the real graph failed at call ~447 with the
        same opaque Reshape error inside ``optimum::if`` that a destroyed cross cache
        produces — which is why this is pinned separately rather than trusted to the
        comment. The budget is ``max_length - len(prompt)``.
        """
        self.FILLER = 7  # a text token, so the loop never chooses EOS and runs to the cap
        prompt = handler_mod.initial_prompt_ids(tokens, language="en", translate=False)
        assert len(prompt) > 1  # the cap only differs from a naive count if the prompt does
        runner = self._runner(
            tmp_path,
            tokenizer_json,
            {**generation_config, "max_length": 20},
            preprocessor_config,
        )
        runner.transcribe_chunk(np.zeros(30 * 16000, dtype=np.float32), prompt_ids=prompt)
        # 17 decode steps, not 20: the three prompt positions are already spent. Plus ONE
        # for `score_tokens`, which re-scores the finished sequence in a single teacher-forced
        # pass — it is not a decode step and must not come out of the step budget, so it is
        # named here rather than folded into the number.
        assert runner._decoder.calls == (20 - len(prompt)) + 1


class TestTheModuleLoggerActuallyEmits:
    """The container was silent for its whole life and that cost real time.

    Its CloudWatch stream held onnxruntime's cpuinfo warnings and a REPORT line — nothing
    about the audio it decoded — so diagnosing a transcript defect meant guessing across
    13-minute deploy cycles. The cause was `if not logger.handlers: basicConfig(level=INFO)`:
    the guard tests the handlers on the MODULE's logger, which are always empty, and
    `basicConfig` is a no-op once the root logger has a handler, which it does under Lambda.
    So the level stayed at the root default and every `info` was dropped.
    """

    def test_the_logger_is_at_info_or_lower(self):
        """The property that was false. Asserted on the effective level, because that is
        what actually decides whether a record survives."""
        assert handler_mod.logger.getEffectiveLevel() <= logging.INFO

    def test_info_records_survive_a_preconfigured_root(self, caplog):
        """Reproduces the Lambda shape: root already has a handler before this module set
        anything up. That is precisely the case `basicConfig` refuses to touch."""
        root = logging.getLogger()
        assert root.handlers, "caplog installs a root handler; this test needs one present"

        with caplog.at_level(logging.INFO, logger=handler_mod.logger.name):
            handler_mod.logger.info("span 1.339-14.473: 1 chunk(s), 4 cue(s)")

        assert any("span 1.339-14.473" in r.message for r in caplog.records)

    def test_a_batch_decode_is_reported_with_its_first_cue(self, caplog):
        """The diagnostic itself: lead_silence is what distinguishes the model declaring a
        stretch non-speech from leading text being dropped, and speech-versus-extent is what
        shows how much silence the concatenation removed."""
        batch = [
            seg.BatchedSpan(0, 1.339, 14.473, 0.0),
            seg.BatchedSpan(1, 16.105, 29.441, 13.134),
        ]
        with caplog.at_level(logging.INFO, logger=handler_mod.logger.name):
            handler_mod._log_batch_decode(
                batch,
                [seg.Chunk(0, 0.0, 26.470)],
                [{"start": 5.179, "end": 7.3, "text": "Welcome to the Three Big Questions"}],
            )

        message = "\n".join(r.message for r in caplog.records)
        assert "batch 1.339-29.441" in message
        assert "2 span(s)" in message
        assert "lead_silence 3.840s" in message
        assert "26.5s speech of 28.1s extent" in message

    def test_a_batch_that_produced_nothing_says_so(self, caplog):
        """Silence about an empty batch is indistinguishable from it not being tried."""
        batch = [seg.BatchedSpan(0, 40.0, 45.0, 0.0)]
        with caplog.at_level(logging.INFO, logger=handler_mod.logger.name):
            handler_mod._log_batch_decode(batch, [seg.Chunk(0, 0.0, 5.0)], [])

        assert "NO CUES" in "\n".join(r.message for r in caplog.records)


class TestSpansArePackedIntoDenseBatches:
    """A window that is mostly SILENCE makes Whisper loop, so speech is concatenated.

    Measured on the parity clip with the same audio and the same code, only the window
    geometry differing: a 1.0 s speech region padded to a 5 s window returned 60 cues, the
    same region padded to 15 s returned 138, and one window holding all of the clip's speech
    returned 21. Padding harder made it worse, which rules out "the window is too short" and
    points at density. m2cv6 does the same thing and logs `combined=26.4s` — a sum of speech,
    not a time span.
    """

    def test_spans_are_packed_up_to_the_budget(self):
        spans = [(0.0, 12.0), (20.0, 33.0), (40.0, 45.0)]

        batches = seg.plan_batches(spans, budget_seconds=28.0)

        assert [len(b) for b in batches] == [2, 1], "12+13 fits 28; adding 5 would not"
        assert [s.index for s in batches[0]] == [0, 1]

    def test_offsets_are_cumulative_and_include_the_seam(self):
        """The offset is where a span's audio lands in the concatenation, which is what makes
        the cue mapping reversible — so it must account for the seam inserted before it."""
        batches = seg.plan_batches(
            [(0.0, 12.0), (20.0, 33.0)], budget_seconds=28.0, seam_seconds=0.25
        )

        assert [s.offset_seconds for s in batches[0]] == pytest.approx([0.0, 12.25])

    def test_the_budget_counts_the_seams(self):
        """Otherwise a batch of many short spans overflows the encoder's window by the sum of
        its seams, silently truncating the last span."""
        spans = [(float(i * 10), float(i * 10 + 9)) for i in range(4)]  # 4 x 9 s = 36 s speech

        batches = seg.plan_batches(spans, budget_seconds=28.0, seam_seconds=0.5)

        for batch in batches:
            total = batch[-1].offset_seconds + batch[-1].duration_seconds
            assert total <= 28.0, f"batch runs to {total}s, past the window"

    def test_a_negative_seam_is_refused(self):
        with pytest.raises(ValueError, match="seam must not be negative"):
            seg.plan_batches([(0.0, 1.0)], seam_seconds=-0.1)

    def test_no_seam_before_the_first_span(self):
        """A leading silence is exactly the lead-in that makes the model start late."""
        batches = seg.plan_batches([(5.0, 15.0)], seam_seconds=0.25)

        assert batches[0][0].offset_seconds == pytest.approx(0.0)

    def test_time_order_is_preserved(self):
        """Whisper conditions on what it has already decoded, so a bin-packing shuffle would
        hand it a montage instead of a programme."""
        spans = [(0.0, 10.0), (11.0, 21.0), (22.0, 32.0), (33.0, 43.0)]

        batches = seg.plan_batches(spans, budget_seconds=25.0)

        flat = [s.index for b in batches for s in b]
        assert flat == sorted(flat)

    def test_a_span_longer_than_the_budget_gets_its_own_batch(self):
        """It is already dense; splitting it here would duplicate what the chunk planner
        does."""
        batches = seg.plan_batches([(0.0, 40.0), (41.0, 45.0)], budget_seconds=28.0)

        assert [len(b) for b in batches] == [1, 1]
        assert batches[0][0].duration_seconds == pytest.approx(40.0)

    def test_no_spans_is_no_batches(self):
        assert seg.plan_batches([], budget_seconds=28.0) == []

    def test_a_zero_length_span_is_skipped_not_batched(self):
        batches = seg.plan_batches([(5.0, 5.0), (6.0, 10.0)], budget_seconds=28.0)

        assert [len(b) for b in batches] == [1]
        assert batches[0][0].start_seconds == pytest.approx(6.0)

    def test_a_non_positive_budget_is_refused(self):
        with pytest.raises(ValueError, match="budget must be positive"):
            seg.plan_batches([(0.0, 1.0)], budget_seconds=0.0)


class TestBatchCuesComeBackToAssetTime:
    def test_a_cue_in_the_second_span_is_shifted_by_that_spans_offset(self):
        """The arithmetic that makes concatenation safe. The second span starts 12 s into the
        batch but 20 s into the asset, so a cue at batch 13 s is at asset 21 s."""
        batch = [
            seg.BatchedSpan(0, 0.0, 12.0, 0.0),
            seg.BatchedSpan(1, 20.0, 33.0, 12.0),
        ]

        out = seg.rebase_batch_cues([{"start": 13.0, "end": 14.0, "text": "x"}], batch)

        assert out[0]["start"] == pytest.approx(21.0)
        assert out[0]["end"] == pytest.approx(22.0)

    def test_a_cue_in_the_first_span_keeps_its_time(self):
        batch = [seg.BatchedSpan(0, 5.0, 17.0, 0.0)]

        out = seg.rebase_batch_cues([{"start": 1.0, "end": 2.0, "text": "x"}], batch)

        assert out[0]["start"] == pytest.approx(6.0)

    def test_a_cue_running_past_its_span_is_clamped_to_it(self):
        """The one way concatenation can corrupt a timeline rather than merely shorten it: a
        cue crossing a batch seam has run into audio that is NOT adjacent in the asset, so
        letting its end through would draw a cue across the removed gap."""
        batch = [
            seg.BatchedSpan(0, 0.0, 12.0, 0.0),
            seg.BatchedSpan(1, 20.0, 33.0, 12.0),
        ]

        out = seg.rebase_batch_cues([{"start": 11.0, "end": 14.0, "text": "x"}], batch)

        assert out[0]["start"] == pytest.approx(11.0)
        assert out[0]["end"] == pytest.approx(12.0), "clamped to the first span's end"

    def test_a_cue_out_in_the_padding_is_dropped(self):
        batch = [seg.BatchedSpan(0, 0.0, 12.0, 0.0)]

        out = seg.rebase_batch_cues([{"start": 20.0, "end": 21.0, "text": "x"}], batch)

        assert out == []

    def test_a_cue_at_a_seam_belongs_to_the_span_that_STARTS_there(self):
        """Half-open ranges: a cue starting exactly at span 0's end is span 1's, since span 1
        begins at that instant. Giving it to span 0 would clamp it to zero length and lose
        the text."""
        batch = [
            seg.BatchedSpan(0, 0.0, 12.0, 0.0),
            seg.BatchedSpan(1, 50.0, 62.0, 12.0),
        ]

        out = seg.rebase_batch_cues([{"start": 12.0, "end": 13.0, "text": "x"}], batch)

        assert out[0]["start"] == pytest.approx(50.0), "rebased into the SECOND span"

    def test_a_cue_at_the_exact_batch_end_is_padding(self):
        """Consistent with `_clamped_cue`, and unreachable in practice: every cue arriving
        here came through `cues_from_tokens`, which already dropped anything starting at or
        after the audio's end. Pinned so nobody adds a zero-length special case for it."""
        batch = [seg.BatchedSpan(0, 0.0, 12.0, 0.0)]

        assert seg.rebase_batch_cues([{"start": 12.0, "end": 12.5, "text": "x"}], batch) == []

    def test_a_cue_starting_inside_a_seam_belongs_to_the_span_after_it(self):
        """The AMI ES2003a sentence, verbatim. The previous cue ended in the 0.25 s seam, so
        Whisper stamped the next utterance's start there — every word of it was spoken in the
        following span. Dropping it (the old rule) deleted the whole sentence while the run
        succeeded."""
        batch = [
            seg.BatchedSpan(0, 32.81, 42.43, 0.0),
            seg.BatchedSpan(1, 46.71, 51.71, 9.87),
            seg.BatchedSpan(2, 52.06, 57.06, 15.12),
        ]
        cue = {
            "start": 15.0,
            "end": 19.0,
            "text": "And you're going to be the user interface designer.",
        }

        (out,) = seg.rebase_batch_cues([cue], batch)

        assert out["text"] == cue["text"]
        assert out["start"] == pytest.approx(52.06), "moved to the following span's first instant"
        assert out["end"] == pytest.approx(55.94), "and its end mapped through that span"

    def test_a_cue_wholly_inside_a_seam_is_still_dropped(self):
        """Nothing was spoken in the inserted silence, so a cue that starts AND ends there has
        no audio behind it."""
        batch = [
            seg.BatchedSpan(0, 0.0, 12.0, 0.0),
            seg.BatchedSpan(1, 50.0, 62.0, 12.25),
        ]

        assert seg.rebase_batch_cues([{"start": 12.05, "end": 12.2, "text": "x"}], batch) == []

    def test_a_cue_past_the_last_span_is_still_padding_not_a_seam(self):
        batch = [
            seg.BatchedSpan(0, 0.0, 12.0, 0.0),
            seg.BatchedSpan(1, 50.0, 62.0, 12.25),
        ]

        assert seg.rebase_batch_cues([{"start": 24.5, "end": 25.0, "text": "x"}], batch) == []

    def test_output_is_sorted_by_time(self):
        batch = [
            seg.BatchedSpan(0, 0.0, 5.0, 0.0),
            seg.BatchedSpan(1, 50.0, 55.0, 5.0),
        ]
        cues = [
            {"start": 6.0, "end": 7.0, "text": "later"},
            {"start": 1.0, "end": 2.0, "text": "earlier"},
        ]

        out = seg.rebase_batch_cues(cues, batch)

        assert [c["text"] for c in out] == ["earlier", "later"]

    def test_text_and_other_fields_survive_the_rebase(self):
        batch = [seg.BatchedSpan(0, 10.0, 20.0, 0.0)]

        out = seg.rebase_batch_cues(
            [{"start": 1.0, "end": 2.0, "text": "hot to go", "extra": 7}], batch
        )

        assert out[0]["text"] == "hot to go"
        assert out[0]["extra"] == 7


class TestLanguageTagsComeFromTheVocabulary:
    """Derived by shape, not from a hardcoded list of Whisper's 99 languages.

    The list differs between variants — `turbo` adds Cantonese as `yue` — and a stale copy
    would silently exclude a language the model can report, which surfaces as a confident
    detection of the wrong one.
    """

    def test_language_tags_are_found(self, tokens):
        found = tokens.language_tokens

        assert found.get("en") == tokens.language_id("en")
        assert "fr" in found

    def test_three_letter_codes_are_included(self, tokens):
        """`yue` exists in turbo's vocabulary; a `{2}`-only pattern would drop it."""
        if tokens.language_id("yue") is not None:
            assert "yue" in tokens.language_tokens

    def test_control_tags_are_not_mistaken_for_languages(self, tokens):
        found = tokens.language_tokens

        for special in ("transcribe", "translate", "notimestamps", "startoftranscript", "nospeech"):
            assert special not in found

    def test_timestamps_are_not_mistaken_for_languages(self, tokens):
        assert not any(char.isdigit() for code in tokens.language_tokens for char in code)


class TestLanguageDetectionFollowsM2cv6:
    """A replica of m2cv6's `StateDetectLanguageDownloadModels`, read from its own logs:

    1 probe chunk(s) selected from 1 iterators  (min_speech=10.0s)
    detect: running Whisper probes  1 probes
    detected language='en'  confidence=1.000  method=whisper_majority_vote  probes_used=1
    """

    class FakeRunner(RunnerStub):
        """Answers each probe from a scripted list, and records what it was given."""

        def __init__(self, answers):
            self.answers = list(answers)
            self.probed = []

        def detect_language(self, audio):
            self.probed.append(audio)
            return self.answers[len(self.probed) - 1]

    @staticmethod
    def _batch(*durations):
        offset = 0.0
        spans = []
        for i, d in enumerate(durations):
            spans.append(seg.BatchedSpan(i, offset, offset + d, offset))
            offset += d
        return spans

    def _audio_for(self, batch):
        return f"audio-of-{sum(s.duration_seconds for s in batch):.1f}s"

    def test_a_single_probe_reports_its_own_confidence(self):
        """m2cv6's observed case: one qualifying chunk, probes_used=1."""
        runner = self.FakeRunner([("en", 0.9999)])

        out = handler_mod.detect_language_by_probes(runner, self._audio_for, [self._batch(26.5)])

        assert out.language == "en"
        assert out.confidence == pytest.approx(0.9999)
        assert out.probes_used == 1
        assert out.method == "whisper_majority_vote"

    def test_a_batch_with_too_little_speech_is_not_probed(self):
        """The filter is on SPEECH seconds — a judgement from two seconds of 'okay, yeah' is
        not worth having, and Whisper returns one with high confidence regardless."""
        runner = self.FakeRunner([("en", 0.99)])

        out = handler_mod.detect_language_by_probes(
            runner, self._audio_for, [self._batch(4.0)], min_seconds=10.0
        )

        assert out is None
        assert runner.probed == []

    def test_nothing_qualifying_returns_None_rather_than_a_guess(self):
        """The caller must leave the language unset. Substituting one defeats the minimum."""
        runner = self.FakeRunner([])

        assert (
            handler_mod.detect_language_by_probes(runner, self._audio_for, [], min_seconds=10.0)
            is None
        )

    def test_probes_are_capped_at_num_probes(self):
        runner = self.FakeRunner([("en", 0.9)] * 10)
        batches = [self._batch(26.0) for _ in range(7)]

        out = handler_mod.detect_language_by_probes(runner, self._audio_for, batches, num_probes=5)

        assert out.probes_used == 5
        assert len(runner.probed) == 5

    def test_the_majority_wins(self):
        runner = self.FakeRunner([("en", 0.8), ("de", 0.95), ("en", 0.7)])
        batches = [self._batch(26.0) for _ in range(3)]

        out = handler_mod.detect_language_by_probes(runner, self._audio_for, batches)

        assert out.language == "en", "two votes beats one, even at lower confidence"

    def test_the_confidence_is_the_mean_over_the_winners_votes(self):
        """Two agreeing probes at 0.99 report 0.99 — not 1.98, and not 0.495 by averaging in
        a probe that voted for something else."""
        runner = self.FakeRunner([("en", 0.99), ("en", 0.99), ("de", 0.10)])
        batches = [self._batch(26.0) for _ in range(3)]

        out = handler_mod.detect_language_by_probes(runner, self._audio_for, batches)

        assert out.confidence == pytest.approx(0.99)

    def test_a_tie_goes_to_the_higher_mean_confidence(self):
        """Stated rather than left to dict insertion order, which decides it otherwise."""
        runner = self.FakeRunner([("de", 0.55), ("en", 0.95)])
        batches = [self._batch(26.0) for _ in range(2)]

        out = handler_mod.detect_language_by_probes(runner, self._audio_for, batches)

        assert out.language == "en"

    def test_the_defaults_are_m2cv6s(self):
        assert handler_mod.DEFAULT_LANGUAGE_PROBES == 5
        assert handler_mod.DEFAULT_LANGUAGE_MIN_SECONDS == 10.0

    def test_a_zero_probe_budget_is_refused(self):
        with pytest.raises(ValueError, match="at least 1"):
            handler_mod.detect_language_by_probes(
                self.FakeRunner([]), self._audio_for, [self._batch(26.0)], num_probes=0
            )


class TestTheResultReportsDetectionOnlyWhenItHappened:
    def test_a_detected_language_carries_its_confidence(self):
        out = handler_mod.build_result(
            cues=[{"start": 0.0, "end": 1.0, "text": "hi"}],
            language="en",
            duration=65.016,
            quality={"score": 0.7},
            detection=handler_mod.LanguageDetection("en", 0.9999, 2),
        )

        assert out["language"] == "en"
        assert out["languageConfidence"] == pytest.approx(0.9999)
        assert out["languageDetection"] == {
            "method": "whisper_majority_vote",
            "probesUsed": 2,
        }

    def test_a_caller_supplied_language_gets_no_confidence(self):
        """There is nothing to be confident ABOUT. A 1.0 here would be this service asserting
        the caller was right, which is exactly the fabricated 0.0 problem in reverse."""
        out = handler_mod.build_result(
            cues=[{"start": 0.0, "end": 1.0, "text": "hi"}],
            language="en",
            duration=65.016,
            quality={"score": 0.7},
        )

        assert out["language"] == "en"
        assert "languageConfidence" not in out
        assert "languageDetection" not in out


class TestBatchAudioIsSizedFromWhatItWrites:
    """`could not broadcast input array from shape (80001,) into shape (80000,)`.

    A batch buffer sized from `offset + duration` in seconds disagrees with the pieces by a
    sample: a piece is `samples[int(start*rate):int(end*rate)]`, whose length is the difference
    of two independent truncations, while `int(round(duration*rate))` rounds the difference.

    It failed the entire transcription of a 608 s asset and was invisible on the 65 s clip,
    where every span happened to land on the safe side of the rounding. Exercised here through
    the real `transcribe_file` path with a fake runner, because the arithmetic is a closure
    inside it and the bug is precisely in the disagreement between two ways of measuring.
    """

    class CountingRunner(RunnerStub):
        """Records the length of every window it is asked to decode."""

        def __init__(self, tokens, rate=16000):
            self.tokens = tokens
            self.mel_params = {"sampling_rate": rate, "chunk_length": 30.0}
            self.windows: list[int] = []

        def transcribe_chunk(self, samples, *, prompt_ids, beam_size=1, temperature=0.0):  # noqa: ARG002
            self.windows.append(len(samples))
            return [], 0.0, []

        def detect_language(self, samples):  # pragma: no cover - language is supplied
            raise AssertionError("detection must not run when a language is given")

    @staticmethod
    def _wav(path, seconds, rate=16000):
        frames = int(seconds * rate)
        samples = array.array("h", [1000] * frames)
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(samples.tobytes())
        return str(path)

    def _regions_that_trip_the_rounding(self):
        """Real values, found by search rather than by reasoning about the arithmetic.

        The last span here is 16.057-19.384 s. At 16 kHz `int(19.384*16000)` is 310144 and
        `int(16.057*16000)` is 256911 — because `16.057*16000` is 256911.99999... in binary
        floating point — so the piece is 53233 samples, while `round(3.327*16000)` is 53232.
        One sample, and it aborts the whole transcription.

        My first attempt at this fixture used tidy values and passed against the bug, which
        is the only reason the mechanism got pinned down properly: with millisecond-aligned
        regions the two measurements agree exactly, so the case has to be searched for.
        """
        return [
            {"startMs": 423, "endMs": 1940},
            {"startMs": 4570, "endMs": 7760},
            {"startMs": 10518, "endMs": 13294},
            {"startMs": 16057, "endMs": 19384},
        ]

    def test_a_span_a_sample_longer_than_its_rounded_duration_does_not_raise(
        self, tokens, tmp_path
    ):
        runner = self.CountingRunner(tokens)

        out = handler_mod.transcribe_file(
            self._wav(tmp_path / "a.wav", 30.0),
            runner=runner,
            language="en",
            regions=self._regions_that_trip_the_rounding(),
        )

        assert out["language"] == "en"
        assert runner.windows, "the runner should have been asked to decode something"

    def test_every_region_reaches_the_decoder(self, tokens, tmp_path):
        """The point of the buffer. Sizing it too small truncated the last span even when it
        did not raise."""
        runner = self.CountingRunner(tokens)
        regions = self._regions_that_trip_the_rounding()

        handler_mod.transcribe_file(
            self._wav(tmp_path / "a.wav", 30.0),
            runner=runner,
            language="en",
            regions=regions,
        )

        speech = sum((r["endMs"] - r["startMs"]) / 1000.0 for r in regions)
        decoded = sum(runner.windows) / 16000.0
        assert decoded >= speech, f"decoded {decoded:.3f}s of {speech:.3f}s of speech"


class TestBeamSearch:
    """``beamSize`` — m2cv6's ``asr_cfg.beam_size``, which it runs at 2.

    The decisive test is `test_beam_two_finds_the_path_greedy_misses`: a scripted trellis
    where the locally-best first token leads to a poor continuation. Greedy takes the bait;
    beam 2 keeps both and wins. Without that, a "beam search" that quietly only ever
    followed the argmax would pass every other test here.
    """

    HEADS = 12
    HEAD_DIM = 64
    FRAMES = 1500
    # Text ids live in 0..8 in the tokenizer fixture and timestamps start at 200, so the
    # trellis MUST use text ids — a first attempt used 300/301 and LogitsRules correctly
    # treated them as timestamps, which is exactly the confusion the rules exist to prevent.
    TS_OPEN = 200
    TOK_GREEDY_BAIT = 0
    TOK_BETTER = 5
    TOK_BAD_TAIL = 2
    TOK_GOOD_TAIL = 6

    class _TrellisSession:
        """A decoder whose next-token distribution depends on the LAST token fed.

        That is what makes it a search problem rather than a sequence: each beam asks a
        different question because each beam has a different history.
        """

        def __init__(self, outer, names, is_decoder: bool) -> None:
            self._outer = outer
            self._names = names
            self._is_decoder = is_decoder
            self.calls = 0
            self.histories: list[int] = []

        def get_inputs(self):
            return [type("I", (), {"name": n})() for n in self._names]

        def get_outputs(self):
            if not self._is_decoder:
                return [type("O", (), {"name": "last_hidden_state"})()]
            outs = ["logits"]
            for layer in range(2):
                for fam in ("decoder", "encoder"):
                    for kind in ("key", "value"):
                        outs.append(f"present.{layer}.{fam}.{kind}")
            return [type("O", (), {"name": n})() for n in outs]

        def run(self, _names, feed):
            outer = self._outer
            if not self._is_decoder:
                return [np.zeros((1, outer.FRAMES, 768), dtype=np.float32)]

            self.calls += 1
            use_cache = bool(np.asarray(feed["use_cache_branch"]).reshape(-1)[0])
            ids = feed["input_ids"]
            last = int(ids[0, -1])
            self.histories.append(last)

            seq = ids.shape[1]
            past = feed["past_key_values.0.decoder.key"].shape[2]
            logits = np.full((1, seq, 400), -30.0, dtype=np.float32)

            if seq > 1:
                # First pass: the whole forced prompt arrives at once. Open a cue.
                # Keyed on the PROMPT LENGTH, not on `last < TS_OPEN`, because the text
                # tokens this trellis chooses between are themselves below TS_OPEN.
                logits[0, -1, outer.TS_OPEN] = 20.0
            elif last == outer.TS_OPEN:
                # THE CHOICE POINT. The bait is locally better...
                logits[0, -1, outer.TOK_GREEDY_BAIT] = 2.0
                logits[0, -1, outer.TOK_BETTER] = 1.6
            elif last == outer.TOK_GREEDY_BAIT:
                # ...and its continuation is poor. "Poor" has to mean UNCERTAIN, not
                # low-logit: a row with one candidate gives it a logprob of ~0 however
                # small the logit, because log_softmax normalises the row. So the bad
                # branch spreads its mass over eight text tokens, and the best of them is
                # worth only log(1/8) ≈ -2.08.
                for token in range(1, 9):
                    logits[0, -1, token] = 0.0
                logits[0, -1, outer.TOK_BAD_TAIL] = 0.01
            elif last == outer.TOK_BETTER:
                # The other branch is CERTAIN: one dominant token, logprob ≈ 0. That is
                # what outweighs the bait's head start at the choice point.
                logits[0, -1, outer.TOK_GOOD_TAIL] = 6.0
            else:
                # Tail: keep emitting the same token so the step budget ends the run and
                # both hypotheses have the SAME length — length normalisation cannot then
                # explain the winner.
                logits[0, -1, last] = 10.0

            out = [logits]
            for _layer in range(2):
                out.append(np.zeros((1, outer.HEADS, past + seq, outer.HEAD_DIM), np.float32))
                out.append(np.zeros((1, outer.HEADS, past + seq, outer.HEAD_DIM), np.float32))
                if use_cache:
                    out.append(np.zeros((0, outer.HEADS, 1, outer.HEAD_DIM), np.float32))
                    out.append(np.zeros((0, outer.HEADS, 1, outer.HEAD_DIM), np.float32))
                else:
                    out.append(np.zeros((1, outer.HEADS, outer.FRAMES, outer.HEAD_DIM), np.float32))
                    out.append(np.zeros((1, outer.HEADS, outer.FRAMES, outer.HEAD_DIM), np.float32))
            return out

    def _runner(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config, max_length=6
    ):
        decoder_inputs = ["input_ids", "encoder_hidden_states"]
        for layer in range(2):
            for fam in ("decoder", "encoder"):
                for kind in ("key", "value"):
                    decoder_inputs.append(f"past_key_values.{layer}.{fam}.{kind}")
        decoder_inputs.append("use_cache_branch")

        outer = self
        sessions: list[object] = []

        class _Ort:
            class GraphOptimizationLevel:  # noqa: N801
                ORT_ENABLE_BASIC = "basic"

            @staticmethod
            def SessionOptions():  # noqa: N802
                return type("O", (), {"graph_optimization_level": None})()

            @staticmethod
            def InferenceSession(path, _options=None):  # noqa: N802
                is_decoder = "decoder" in str(path)
                session = outer._TrellisSession(
                    outer, decoder_inputs if is_decoder else ["input_features"], is_decoder
                )
                if is_decoder:
                    sessions.append(session)
                return session

        tmp_path.mkdir(parents=True, exist_ok=True)
        config = dict(generation_config)
        config["max_length"] = max_length
        for name, payload in (
            ("config.json", {"decoder_attention_heads": self.HEADS, "d_model": 768}),
            ("generation_config.json", config),
            ("preprocessor_config.json", preprocessor_config),
            ("tokenizer.json", tokenizer_json),
        ):
            (tmp_path / name).write_text(json.dumps(payload))
        paths = {
            "encoder_model_int8.onnx": str(tmp_path / "enc"),
            "decoder_model_merged_int8.onnx": str(tmp_path / "decoder"),
            **{
                n: str(tmp_path / n)
                for n in (
                    "config.json",
                    "generation_config.json",
                    "preprocessor_config.json",
                    "tokenizer.json",
                )
            },
        }
        runner = handler_mod.WhisperRunner(paths, ort=_Ort)
        return runner, sessions

    def _decode(
        self,
        tmp_path,
        tokenizer_json,
        generation_config,
        preprocessor_config,
        *,
        beam_size,
        max_length=6,
    ):
        runner, sessions = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, max_length
        )
        samples = np.zeros(16000, dtype=np.float32)
        ids, mean_logprob, scores = runner.transcribe_chunk(
            samples, prompt_ids=[1, 2, 3], beam_size=beam_size
        )
        self._last_scores = scores
        return ids, mean_logprob, sessions[0]

    def test_beam_two_finds_the_path_greedy_misses(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """THE test. Greedy takes the locally-better token and loses overall."""
        greedy, _, _ = self._decode(
            tmp_path / "g",
            tokenizer_json,
            generation_config,
            preprocessor_config,
            beam_size=1,
        )
        beamed, _, _ = self._decode(
            tmp_path / "b",
            tokenizer_json,
            generation_config,
            preprocessor_config,
            beam_size=2,
        )

        assert self.TOK_GREEDY_BAIT in greedy, (
            "greedy must take the bait for this to prove anything"
        )
        assert self.TOK_BAD_TAIL in greedy
        assert self.TOK_BETTER in beamed, "beam 2 should have kept the second-best opening"
        assert self.TOK_GOOD_TAIL in beamed
        assert beamed != greedy

    def test_beam_one_is_the_greedy_path_untouched(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config, monkeypatch
    ):
        """Width 1 must not enter the beam code at all — the measured baseline depends on
        it being the same code that produced every parity number so far."""
        called = []
        monkeypatch.setattr(
            handler_mod.WhisperRunner,
            "_decode_beams",
            lambda *a, **k: called.append(True) or ([], 0.0),
        )
        self._decode(tmp_path, tokenizer_json, generation_config, preprocessor_config, beam_size=1)
        assert called == []

    def test_a_wider_beam_costs_more_decoder_passes(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """It is actually searching, not relabelling the argmax. Also the reason the
        default is 1: passes are the Lambda wall."""
        _, _, greedy_session = self._decode(
            tmp_path / "g",
            tokenizer_json,
            generation_config,
            preprocessor_config,
            beam_size=1,
        )
        _, _, beam_session = self._decode(
            tmp_path / "b",
            tokenizer_json,
            generation_config,
            preprocessor_config,
            beam_size=2,
        )
        assert beam_session.calls > greedy_session.calls

    def test_each_beam_keeps_its_own_history(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """Both branches of the choice point must actually be explored. If the caches or
        histories were shared, only one of the two tokens would ever be fed back."""
        _, _, session = self._decode(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, beam_size=2
        )
        assert self.TOK_GREEDY_BAIT in session.histories
        assert self.TOK_BETTER in session.histories

    def test_the_mean_logprob_is_per_generated_token(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """Same contract as greedy: the quality score and `probableLoop` read this."""
        ids, mean_logprob, _ = self._decode(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, beam_size=2
        )
        assert ids
        assert mean_logprob <= 0.0
        assert mean_logprob > -30.0, "a per-token mean, not a summed total"

    def test_it_returns_per_token_scores_for_the_winning_beam(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """One score per generated token, carried on the hypothesis that won.

        A beam's token scores are not recoverable from its running total once it has been
        pruned and re-expanded, so taking the last beam's would attribute one hypothesis's
        confidence to another's text.
        """
        ids, _, _ = self._decode(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, beam_size=2
        )
        scores = self._last_scores
        assert len(scores) == len(ids)
        assert all(score <= 0.0 for score in scores)

    def test_the_early_stop_bound_survives_the_shape_of_finished(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """The regression this test exists for, which reached production.

        `finished` gained a fourth element (the per-token scores) and the early-stop bound
        still destructured three, so the whole decode died with
        `ValueError: too many values to unpack (expected 3)`. Nothing caught it because that
        branch runs only when a hypothesis has finished AND live beams remain — which every
        real asset hits and no test did.

        Asserting the decode completes at width 3 is what covers it: three beams make it far
        likelier that one retires while others are still live.
        """
        ids, mean_logprob, _ = self._decode(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, beam_size=3
        )
        assert ids
        assert len(self._last_scores) == len(ids)
        assert mean_logprob <= 0.0


class TestBeamSizeValidation:
    def test_absent_means_greedy(self):
        assert handler_mod.resolve_beam_size(None) == handler_mod.DEFAULT_BEAM_SIZE == 1

    def test_m2cv6s_width_is_accepted(self):
        assert handler_mod.resolve_beam_size(handler_mod.M2CV6_BEAM_SIZE) == 2

    def test_zero_and_negative_are_refused(self):
        for bad in (0, -1):
            with pytest.raises(handler_mod.TranscriptionRequestError, match="between 1 and"):
                handler_mod.resolve_beam_size(bad)

    def test_above_m2cv6s_own_ceiling_is_refused(self):
        """Bounded because each beam is a forward pass per token: an unbounded width turns
        a 900 s wall into a timeout, which reports only 'Task timed out'."""
        with pytest.raises(handler_mod.TranscriptionRequestError, match="between 1 and 5"):
            handler_mod.resolve_beam_size(handler_mod.MAX_BEAM_SIZE + 1)

    def test_a_non_integer_is_refused(self):
        with pytest.raises(handler_mod.TranscriptionRequestError, match="must be an integer"):
            handler_mod.resolve_beam_size("wide")

    def test_the_ceiling_matches_m2cv6s_validation(self):
        """m2cv6 validates beam_size in 1..5; a caller must not be told a different limit
        depending on which side rejects first."""
        assert handler_mod.MAX_BEAM_SIZE == 5


class TestProvenanceReportsTheDecodeActuallyUsed:
    """Provenance must describe the RUN, not the code. It previously hardcoded greedy."""

    def test_greedy_is_reported_at_width_one(self):
        result = handler_mod.build_result(
            cues=[], language="en", duration=1.0, quality={}, beam_size=1
        )
        assert result["provenance"]["decoding"] == "greedy"
        assert result["provenance"]["beams"] == 1

    def test_a_prompt_is_recorded_as_a_flag_not_as_text(self):
        """Whether a prompt conditioned the transcript is reproducibility-relevant; the
        text is the caller's own input and the request already records it."""
        unprompted = handler_mod.build_result(cues=[], language="en", duration=1.0, quality={})
        prompted = handler_mod.build_result(
            cues=[], language="en", duration=1.0, quality={}, initial_prompt="Media Lake"
        )

        assert unprompted["provenance"]["prompted"] is False
        assert prompted["provenance"]["prompted"] is True
        assert "Media Lake" not in json.dumps(prompted["provenance"])

    def test_beam_is_reported_above_width_one(self):
        result = handler_mod.build_result(
            cues=[], language="en", duration=1.0, quality={}, beam_size=2
        )
        assert result["provenance"]["decoding"] == "beam"
        assert result["provenance"]["beams"] == 2

    def test_the_model_is_the_one_the_function_loaded(self, monkeypatch):
        """One image serves every audio model; CDK picks which by ``AUDIO_MODEL_ID`` and by
        the digests in ``ASR_MODEL_BUNDLE``. A hardcoded name reported
        ``whisper-small-onnx`` for every transcript the large-v3-turbo function produced —
        wrong on the parity path, and wrong in the one field that distinguishes them."""
        monkeypatch.setenv("AUDIO_MODEL_ID", "whisper-large-v3-turbo-onnx")

        result = handler_mod.build_result(cues=[], language="en", duration=1.0, quality={})

        assert result["provenance"]["model"] == "whisper-large-v3-turbo-onnx"

    def test_it_falls_back_outside_lambda(self, monkeypatch):
        """Running the handler directly has no CDK environment; provenance still has to say
        something true of the default bundle rather than crash or report an empty name."""
        monkeypatch.delenv("AUDIO_MODEL_ID", raising=False)

        result = handler_mod.build_result(cues=[], language="en", duration=1.0, quality={})

        assert result["provenance"]["model"] == handler_mod.DEFAULT_MODEL_ID

    def test_an_empty_variable_does_not_blank_the_field(self, monkeypatch):
        """CDK writes ``EVENT_BUS_NAME: ""`` in this same function's environment, so an
        empty string is a shape this deployment really produces."""
        monkeypatch.setenv("AUDIO_MODEL_ID", "")

        result = handler_mod.build_result(cues=[], language="en", duration=1.0, quality={})

        assert result["provenance"]["model"] == handler_mod.DEFAULT_MODEL_ID


class TestByteLevelBpeEncoding:
    """``encode`` — needed only for ``initial_prompt``, and exact or worthless.

    A mis-tokenised prompt is worse than no prompt: it still conditions the decoder, just on
    tokens that never co-occurred in training. So the tests are round-trip and structural
    rather than "it returned some ids".
    """

    @staticmethod
    def _tokenizer_with_merges() -> dict:
        """A small byte-level BPE: single-byte symbols plus merges that build words.

        Built by hand so the expected tokenisation is derivable rather than trusted. The
        merge RANKS are what the test turns on — rank 0 must be applied before rank 1 even
        when rank 1 appears further left.
        """
        symbols = [
            "h",
            "i",
            "t",
            "e",
            "r",
            "\u0120",  # the byte-level encoding of a space
            "\u0120t",
            "\u0120th",
            "\u0120the",
            "hi",
        ]
        vocab = {symbol: index for index, symbol in enumerate(symbols)}
        added = [
            {"id": 100, "content": "<|endoftext|>"},
            {"id": 101, "content": "<|startoftranscript|>"},
            {"id": 102, "content": "<|en|>"},
            {"id": 103, "content": "<|transcribe|>"},
            {"id": 104, "content": "<|translate|>"},
            {"id": 105, "content": "<|notimestamps|>"},
            {"id": 110, "content": "<|startofprev|>"},
        ]
        added += [{"id": 200 + step, "content": f"<|{step * 0.02:.2f}|>"} for step in range(5)]
        return {
            "model": {
                "vocab": vocab,
                # Ordered: rank 0 first. " t" -> " th" -> " the" must chain, and "h"+"i"
                # must merge even though it sits left of the " the" chain.
                "merges": ["\u0120 t", "\u0120t h", "\u0120th e", "h i"],
            },
            "added_tokens": added,
        }

    def _tokens(self, generation_config):
        return tokens_mod.WhisperTokens(self._tokenizer_with_merges(), generation_config)

    def test_it_round_trips_through_decode(self, generation_config):
        """The strongest available check: encode then decode must return the input."""
        tokens = self._tokens(generation_config)
        for text in ("hi", " the", "hi the", " the hi"):
            assert tokens.decode(tokens.encode(text)) == text

    def test_merges_are_applied_by_rank_not_left_to_right(self, generation_config):
        """' the' must become ONE token, built through the rank chain."""
        tokens = self._tokens(generation_config)
        ids = tokens.encode(" the")
        assert len(ids) == 1
        assert tokens.decode(ids) == " the"

    def test_it_merges_within_each_pretoken_only(self, generation_config):
        """BPE merges never cross a pre-token boundary; merging across one yields
        different — and wrong — ids."""
        tokens = self._tokens(generation_config)
        ids = tokens.encode("hi the")
        # 'hi' is one merged token, ' the' is another: two, not one and not four.
        assert len(ids) == 2

    def test_an_unmergeable_string_becomes_single_byte_tokens(self, generation_config):
        tokens = self._tokens(generation_config)
        ids = tokens.encode("hit")
        # 'hi' merges, 't' does not.
        assert len(ids) == 2
        assert tokens.decode(ids) == "hit"

    def test_a_bundle_with_no_merges_refuses_rather_than_dropping_the_prompt(
        self, tokenizer_json, generation_config
    ):
        """The default fixture has no merges. A silently dropped prompt looks exactly like
        a prompt that did not help, which is the worst of both outcomes."""
        tokens = tokens_mod.WhisperTokens(tokenizer_json, generation_config)

        with pytest.raises(tokens_mod.TokenizerError, match="no model.merges"):
            tokens.encode("anything")

    def test_merges_written_as_pairs_are_accepted(self, generation_config):
        """Newer `tokenizers` releases write merges as pairs, not space-joined strings.
        The bundle is pinned by digest and its exporter version is not this module's
        business, so both shapes work."""
        spec = self._tokenizer_with_merges()
        spec["model"]["merges"] = [m.split(" ") for m in spec["model"]["merges"]]
        tokens = tokens_mod.WhisperTokens(spec, generation_config)

        assert len(tokens.encode(" the")) == 1


class TestTheInitialPrompt:
    """m2cv6's ``asr_cfg.initial_prompt``, whose default is ``""``."""

    def _tokens(self, generation_config):
        return tokens_mod.WhisperTokens(
            TestByteLevelBpeEncoding._tokenizer_with_merges(), generation_config
        )

    def test_no_prompt_leaves_the_prefix_exactly_as_before(self, generation_config):
        """m2cv6 defaults it to empty, so the default path must not move at all."""
        tokens = self._tokens(generation_config)

        prefix = handler_mod.initial_prompt_ids(tokens, language="en", translate=False)

        assert prefix == [tokens.sot_id, 102, 103]

    def test_whitespace_only_is_treated_as_absent(self, generation_config):
        tokens = self._tokens(generation_config)

        assert handler_mod.initial_prompt_ids(
            tokens, language="en", translate=False, initial_prompt="   "
        ) == [tokens.sot_id, 102, 103]

    def test_prior_text_comes_BEFORE_the_sot_sequence(self, generation_config):
        """The contract, not a preference. After SOT the model reads the prompt as
        transcript it already emitted and CONTINUES it rather than being primed by it."""
        tokens = self._tokens(generation_config)

        prefix = handler_mod.initial_prompt_ids(
            tokens, language="en", translate=False, initial_prompt="the"
        )

        assert prefix[0] == tokens.sot_prev_id
        assert prefix.index(tokens.sot_id) > 0
        assert prefix[-2:] == [102, 103], "the SOT sequence still ends the prefix"

    def test_the_prompt_is_given_a_leading_space(self, generation_config):
        """The BPE alphabet encodes word boundaries into the token, so 'the' and ' the'
        are different tokens and the unspaced form never appears mid-sentence."""
        tokens = self._tokens(generation_config)

        prefix = handler_mod.initial_prompt_ids(
            tokens, language="en", translate=False, initial_prompt="the"
        )
        body = prefix[1 : prefix.index(tokens.sot_id)]

        assert tokens.decode(body) == " the"

    def test_a_vocabulary_without_startofprev_refuses(self, tokenizer_json, generation_config):
        """Nowhere to put prior text. Prepending it to the transcript prompt instead would
        make the model continue the prompt."""
        spec = TestByteLevelBpeEncoding._tokenizer_with_merges()
        spec["added_tokens"] = [
            entry for entry in spec["added_tokens"] if entry["content"] != "<|startofprev|>"
        ]
        tokens = tokens_mod.WhisperTokens(spec, generation_config)

        with pytest.raises(handler_mod.TranscriptionRequestError, match="startofprev"):
            handler_mod.initial_prompt_ids(
                tokens, language="en", translate=False, initial_prompt="the"
            )


class TestMergeRankBeatsPosition:
    """Rank order and left-to-right order must be able to DISAGREE, and rank must win.

    The other encoding tests use a merge table whose ranks happen to run left to right, so
    they pass under either rule — verified by breaking the rank comparison and watching them
    all stay green. This table is built so the two rules give different ids.
    """

    @staticmethod
    def _spec() -> dict:
        # 'b c' is rank 0 and sits to the RIGHT of 'a b' at rank 1.
        #   by rank:     "abc" -> a + bc      (merge rank 0 first)
        #   by position: "abc" -> ab + c      (leftmost applicable pair)
        vocab = {sym: i for i, sym in enumerate(["a", "b", "c", "bc", "ab"])}
        added = [
            {"id": 100, "content": "<|endoftext|>"},
            {"id": 101, "content": "<|startoftranscript|>"},
            {"id": 102, "content": "<|en|>"},
            {"id": 103, "content": "<|transcribe|>"},
        ]
        added += [{"id": 200 + s, "content": f"<|{s * 0.02:.2f}|>"} for s in range(5)]
        return {
            "model": {"vocab": vocab, "merges": ["b c", "a b"]},
            "added_tokens": added,
        }

    def test_the_lowest_rank_merge_wins_over_the_leftmost_one(self, generation_config):
        tokens = tokens_mod.WhisperTokens(self._spec(), generation_config)

        ids = tokens.encode("abc")

        assert ids == [0, 3], (
            "expected a + bc (rank 0 applied first); [4, 2] would mean ab + c, i.e. the "
            "leftmost pair was taken instead of the lowest-ranked one"
        )
        # Both tokenisations decode to the same text, which is exactly why the ID sequence
        # is what has to be asserted — a round-trip test cannot tell them apart.
        assert tokens.decode(ids) == "abc"


class TestWordProbabilitiesAreScoredOverTheTextVocabulary:
    """`score_tokens`: the fix for word probabilities that were wrong by a factor of seven.

    Measured against m2cv6 on GLTH_202 before this existed: 878 words present in both
    transcripts, our median probability 0.1400 against its 0.9930, and 693 of our words at
    exactly 0.0 against none of theirs. Two causes, both pinned below.

    THE NORMALISATION SET. The decode loop's logprobs are normalised over the constrained
    full vocabulary — text, plus 1501 timestamp tokens, plus EOS. Whisper can only close a
    cue at a word boundary, so timestamp mass peaks at word-INITIAL positions, which is
    exactly where a word's probability is set. The fingerprint was a log-ratio against m2cv6
    that ROSE with word length — 2-char words at 0.33x, 11-char at 0.93x — because a
    word-initial penalty dilutes across a longer word's tokens. Upstream slices
    `logits[:, : tokenizer.eot]` before its softmax, and so does this.

    THE MOMENT OF MEASUREMENT. A selection-time logprob records what the model thought when
    a token was picked, and at width 2 the weaker branch is picked with a tiny probability.
    If that beam later wins, that number is published for a word the model is now content
    with. Only a re-score against the sequence that actually won reflects the finished text.
    """

    HEADS = 2
    HEAD_DIM = 4
    FRAMES = 6
    VOCAB = 400
    TEXT_CUT = 100  # generation_config's eos_token_id, i.e. upstream's `eot`
    TIMESTAMP = 200

    class _Session:
        """A decoder that answers with logits chosen per POSITION, so mapping is testable."""

        def __init__(self, outer, input_names, is_decoder, rows):
            self._outer = outer
            self._input_names = input_names
            self._is_decoder = is_decoder
            self._rows = rows
            self.feeds: list[dict] = []
            self.width_override: int | None = None

        def get_inputs(self):
            return [type("I", (), {"name": n})() for n in self._input_names]

        def get_outputs(self):
            outs = ["logits"]
            for layer in range(2):
                for fam in ("decoder", "encoder"):
                    for kind in ("key", "value"):
                        outs.append(f"present.{layer}.{fam}.{kind}")
            return [type("O", (), {"name": n})() for n in outs]

        def run(self, _names, feed):
            outer = self._outer
            if not self._is_decoder:
                return [np.zeros((1, outer.FRAMES, 768), dtype=np.float32)]
            self.feeds.append(feed)
            seq = feed["input_ids"].shape[1]
            width = self.width_override if self.width_override is not None else seq
            logits = np.full((1, width, outer.VOCAB), -30.0, dtype=np.float32)
            for position, assignments in self._rows.items():
                if position < width:
                    for token, value in assignments.items():
                        logits[0, position, token] = value
            out = [logits]
            for _layer in range(2):
                for _kind in range(2):
                    out.append(np.zeros((1, outer.HEADS, seq, outer.HEAD_DIM), dtype=np.float32))
                for _kind in range(2):
                    out.append(
                        np.zeros((1, outer.HEADS, outer.FRAMES, outer.HEAD_DIM), dtype=np.float32)
                    )
            return out

    def _runner(self, tmp_path, tokenizer_json, generation_config, preprocessor_config, rows):
        decoder_inputs = ["input_ids", "encoder_hidden_states"]
        for layer in range(2):
            for fam in ("decoder", "encoder"):
                for kind in ("key", "value"):
                    decoder_inputs.append(f"past_key_values.{layer}.{fam}.{kind}")
        decoder_inputs.append("use_cache_branch")

        outer = self
        sessions = []

        class _Ort:
            class GraphOptimizationLevel:  # noqa: N801
                ORT_ENABLE_BASIC = "basic"

            @staticmethod
            def SessionOptions():  # noqa: N802
                return type("O", (), {"graph_optimization_level": None})()

            @staticmethod
            def InferenceSession(path, _options=None):  # noqa: N802
                is_decoder = "decoder" in str(path)
                session = outer._Session(
                    outer,
                    decoder_inputs if is_decoder else ["input_features"],
                    is_decoder,
                    rows,
                )
                if is_decoder:
                    sessions.append(session)
                return session

        tmp_path.mkdir(parents=True, exist_ok=True)
        for name, payload in (
            ("config.json", {"decoder_attention_heads": self.HEADS, "d_model": 768}),
            ("generation_config.json", generation_config),
            ("preprocessor_config.json", preprocessor_config),
            ("tokenizer.json", tokenizer_json),
        ):
            (tmp_path / name).write_text(json.dumps(payload))
        paths = {
            "encoder_model_int8.onnx": str(tmp_path / "enc"),
            "decoder_model_merged_int8.onnx": str(tmp_path / "decoder"),
            **{
                n: str(tmp_path / n)
                for n in (
                    "config.json",
                    "generation_config.json",
                    "preprocessor_config.json",
                    "tokenizer.json",
                )
            },
        }
        return handler_mod.WhisperRunner(paths, ort=_Ort), sessions

    def _encoder_out(self):
        return np.zeros((1, self.FRAMES, 768), dtype=np.float32)

    def test_a_huge_timestamp_logit_does_not_lower_a_word(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """THE test. Timestamps are outside the normalisation, so they cannot steal mass.

        Row 2 predicts the first generated token. Text token 1 is the only live text
        candidate; a timestamp token is given a logit 30 higher. Under the old whole-vocabulary
        normalisation that timestamp took essentially all the mass and token 1 scored about
        exp(-30). Normalised over the text vocabulary alone it is uncontested, so its
        probability is ~1.
        """
        rows = {2: {1: 0.0, self.TIMESTAMP: 30.0}}
        runner, _ = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, rows
        )

        scores = runner.score_tokens(
            [1], prompt_ids=[101, 102, 103], encoder_out=self._encoder_out()
        )

        assert len(scores) == 1
        assert math.exp(scores[0]) > 0.99, (
            f"expected the timestamp to be excluded from the softmax; got "
            f"probability {math.exp(scores[0]):.6f}, which is the whole-vocabulary answer"
        )

    def test_each_token_is_scored_from_its_own_position(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """generated[i] is predicted by row len(prompt) - 1 + i.

        Off-by-one here is invisible in aggregate and silently attaches every word's
        probability to its neighbour, so the two positions are given deliberately different
        certainties: row 2 is a two-way tie (~0.5) and row 3 is uncontested (~1.0).
        """
        rows = {2: {1: 0.0, 2: 0.0}, 3: {5: 0.0}}
        runner, _ = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, rows
        )

        scores = runner.score_tokens(
            [1, 5], prompt_ids=[101, 102, 103], encoder_out=self._encoder_out()
        )

        assert math.exp(scores[0]) == pytest.approx(0.5, abs=0.02)
        assert math.exp(scores[1]) > 0.99

    def test_the_whole_sequence_goes_in_one_pass_with_no_cache(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """One call, prompt and generated together, on the without-past branch.

        Feeding it as a cached continuation would score each token against a cache built
        from the token before it — which is the incremental decode again, and the thing this
        method exists to avoid.
        """
        runner, sessions = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, {2: {1: 0.0}}
        )

        runner.score_tokens([1, 5], prompt_ids=[101, 102, 103], encoder_out=self._encoder_out())

        assert len(sessions[0].feeds) == 1
        feed = sessions[0].feeds[0]
        assert feed["input_ids"].tolist() == [[101, 102, 103, 1, 5]]
        assert bool(np.asarray(feed["use_cache_branch"]).reshape(-1)[0]) is False
        assert feed["past_key_values.0.decoder.key"].shape[2] == 0

    def test_a_timestamp_token_is_not_scored(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """It is not text and belongs to no word; `words_from_tokens` skips it by bytes."""
        runner, _ = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, {2: {1: 0.0}}
        )

        scores = runner.score_tokens(
            [self.TIMESTAMP, 1], prompt_ids=[101, 102, 103], encoder_out=self._encoder_out()
        )

        assert scores[0] == 0.0
        assert len(scores) == 2

    def test_nothing_generated_scores_nothing(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        runner, sessions = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, {}
        )

        assert runner.score_tokens([], prompt_ids=[101], encoder_out=self._encoder_out()) == []
        assert not sessions[0].feeds, "an empty sequence must not cost a decoder pass"

    def test_too_few_logit_positions_is_refused(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """A graph that does not answer position-wise would misalign every probability.

        Refused rather than read: taking whatever rows exist puts each word's confidence on a
        different word, which no output field would reveal.
        """
        runner, sessions = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config, {2: {1: 0.0}}
        )
        sessions[0].width_override = 1

        with pytest.raises(handler_mod.TranscriptionRequestError, match="logit positions"):
            runner.score_tokens([1, 5], prompt_ids=[101, 102, 103], encoder_out=self._encoder_out())


class TestTheTemperatureFallbackLadder:
    """`decode_chunk_with_fallback`: what bounds a runaway decode.

    Nine executions of one theatrical asset, five ours and four m2cv6's, established that a
    sung passage near 1795 s degenerates in 3 of our 5 and 4 of 4 of theirs — the
    hallucination is shared. What differed was its LENGTH: m2cv6 produced the same bounded
    28-word stutter every time, we produced 214 words of "love, love, love", and our WER on
    those runs was 0.2383 against 0.1861 on the runs that escaped. m2cv6 bounds it because it
    forwards only `beam_size` into `transcribe()` and so inherits faster-whisper's ladder,
    `compression_ratio_threshold` and `log_prob_threshold`. This port had removed its ladder
    after reading `asr_cfg` and concluding they were absent.
    """

    GOOD = "the quick brown fox settled by the river and slept"
    LOOP = "love, " * 90

    class _Tokens:
        """Ids map to words; ids at or above `eos_id` are timestamps and decode to nothing."""

        eos_id = 100

        def decode(self, ids):
            table = {1: "love, ", 2: "the quick brown fox settled by the river and slept"}
            return "".join(table.get(int(i), "") for i in ids)

    class _Runner(RunnerStub):
        """Answers each temperature with a scripted (ids, mean_logprob) pair."""

        def __init__(self, script):
            self.tokens = TestTheTemperatureFallbackLadder._Tokens()
            self.script = script
            self.seen: list[float] = []

        def transcribe_chunk(self, samples, *, prompt_ids, beam_size=1, temperature=0.0):  # noqa: ARG002
            self.seen.append(temperature)
            ids, mean_logprob = self.script[temperature]
            return ids, mean_logprob, [mean_logprob] * len(ids)

    def _window(self):
        return np.zeros(1600, dtype=np.float32)

    def test_a_clean_first_attempt_costs_exactly_one_decode(self):
        """The unchanged path. A chunk that was fine must not pay for the ladder existing."""
        runner = self._Runner({0.0: ([2, 200], -0.3)})

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
        )

        assert runner.seen == [0.0], "a passing chunk must not be decoded twice"
        assert attempt.temperature == 0.0
        assert attempt.ids == [2, 200]
        assert not attempt.repetitive

    def test_a_loop_is_retried_and_the_recovery_is_kept(self):
        """THE test: the 214-word runaway becomes a bounded, sane chunk."""
        runner = self._Runner(
            {
                0.0: ([1] * 90, -0.2),  # "love, " x90 — a high ratio and a CONFIDENT score
                0.2: ([2, 200], -0.4),
            }
        )

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
        )

        assert runner.seen == [0.0, 0.2]
        assert attempt.ids == [2, 200]
        assert attempt.temperature == 0.2

    def test_a_loop_scores_well_so_ranking_on_score_alone_would_choose_it(self):
        """Why `repetitive` beats `mean_logprob` when every attempt fails.

        A model repeating itself is CONFIDENT, so the loop here scores -0.2 against the
        non-repetitive attempts' -0.9 and -1.5. Choosing on score would keep the loop; upstream
        prefers any attempt that was not a loop, and only then takes the best score among them.
        """
        runner = self._Runner(
            {
                0.0: ([1] * 90, -0.2),
                0.2: ([1] * 90, -0.25),
                0.4: ([2, 200], -1.5),
                0.6: ([2, 200, 2], -0.9),
                0.8: ([1] * 90, -0.3),
                1.0: ([2], -1.2),
            }
        )

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
        )

        assert not attempt.repetitive, "kept a repetitive attempt over a clean one"
        assert attempt.mean_logprob == -0.9, "should be the best-scoring NON-repetitive attempt"

    def test_every_attempt_repetitive_keeps_THE_BEAM_ONE_not_the_best_sample(self):
        """The accuracy regression this rule exists to prevent.

        Ranking every attempt by score — upstream's rule — cost 3.6 WER points on GLTH_202: 34
        chunks entered the ladder, only 12 found anything clean, and the other 22 had their
        beam-2 text swapped for a single sampled draw. Upstream can rank fairly because it
        samples `best_of` 5 hypotheses per temperature and keeps the best; this samples one, and
        one draw against a beam search usually loses.

        So when nothing is clean the chunk keeps the text it had before the ladder existed, even
        though a later sample scored higher. The scores are arranged so that score-ranking would
        pick temperature 1.0 and this rule must not — the previous version of this test gave
        temperature 0.0 the best score, so it passed under either rule and proved nothing.
        """
        runner = self._Runner(
            {
                0.0: ([1] * 90, -0.9),
                0.2: ([1] * 90, -0.8),
                0.4: ([1] * 90, -0.7),
                0.6: ([1] * 90, -0.6),
                0.8: ([1] * 90, -0.5),
                1.0: ([1] * 90, -0.1),  # the best score, and a sample
            }
        )

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
        )

        assert attempt.temperature == 0.0, (
            f"kept the temperature {attempt.temperature} sample; the beam result must win when "
            "nothing recovered"
        )
        assert attempt.mean_logprob == -0.9
        assert len(runner.seen) == 6, "the whole ladder should still have been tried"

    def test_an_unlikely_chunk_is_retried_on_score_alone(self):
        """`log_prob_threshold`: text can be unrepetitive and still not worth keeping.

        Measured safe against real content: batch scores on GLTH_202 ran 0.644-0.748, i.e.
        mean logprobs near -0.35, so -1.0 does not put ordinary speech on the ladder.
        """
        runner = self._Runner({0.0: ([2, 200], -1.4), 0.2: ([2, 200], -0.5)})

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
        )

        assert runner.seen == [0.0, 0.2]
        assert attempt.mean_logprob == -0.5

    def test_an_empty_decode_is_not_judged_unlikely(self):
        """No tokens means no measurement, and a missing score must not trigger the ladder.

        Otherwise a genuinely silent chunk — which the batcher can still produce at a seam —
        would be decoded six times to keep returning nothing.
        """
        runner = self._Runner({0.0: ([], 0.0)})

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
        )

        assert runner.seen == [0.0]
        assert attempt.ids == []


class TestSamplingIsSeededFromTheAudio:
    """Temperature sampling that is random within a run and identical across runs.

    The one deliberate departure from upstream, and the reason is the measurement that
    prompted this work: our five runs of one asset produced four different transcripts, and
    the variance came from exactly the chunks a ladder would touch. openai/whisper seeds its
    sampler from global state, so adopting the ladder verbatim would have added a second
    source of run-to-run difference while removing the first.
    """

    def test_the_same_audio_and_temperature_give_the_same_stream(self):
        samples = np.linspace(-1.0, 1.0, 512, dtype=np.float32)

        first = handler_mod._seeded_rng(samples, 0.4).random(8).tolist()
        second = handler_mod._seeded_rng(samples, 0.4).random(8).tolist()

        assert first == second

    def test_different_audio_gives_a_different_stream(self):
        a = handler_mod._seeded_rng(np.zeros(512, dtype=np.float32), 0.4).random(8).tolist()
        b = handler_mod._seeded_rng(np.ones(512, dtype=np.float32), 0.4).random(8).tolist()

        assert a != b

    def test_each_rung_of_the_ladder_samples_differently(self):
        """Two temperatures must not retrace one trajectory, or the retry buys nothing."""
        samples = np.linspace(-1.0, 1.0, 512, dtype=np.float32)

        a = handler_mod._seeded_rng(samples, 0.2).random(8).tolist()
        b = handler_mod._seeded_rng(samples, 0.4).random(8).tolist()

        assert a != b

    def test_temperature_zero_is_the_argmax_and_ignores_the_generator(self):
        logprobs = np.log(np.array([0.1, 0.7, 0.2]))

        chosen = handler_mod._choose_token(logprobs, temperature=0.0, rng=np.random.default_rng(1))

        assert chosen == 1

    def test_a_masked_token_is_never_sampled(self):
        """-inf is the grammar refusing a token; no temperature may resurrect it.

        Sampling scales the LOGPROBS, after every mask has been applied, precisely so this
        holds — rescaling raw logits instead would let a forbidden token back in.
        """
        logprobs = np.array([-np.inf, np.log(0.5), np.log(0.5)])
        rng = np.random.default_rng(7)

        picks = {handler_mod._choose_token(logprobs, temperature=1.0, rng=rng) for _ in range(200)}

        assert 0 not in picks
        assert picks == {1, 2}, "both live tokens should appear across 200 samples"

    def test_a_row_with_nothing_live_falls_back_to_the_argmax(self):
        """All -inf cannot be normalised; returning the argmax keeps the decode moving."""
        logprobs = np.full(4, -np.inf)

        chosen = handler_mod._choose_token(logprobs, temperature=1.0, rng=np.random.default_rng(3))

        assert chosen == 0

    def test_a_high_temperature_reaches_the_unlikely_token(self):
        """The point of the ladder: flatten the distribution enough to leave the trajectory."""
        logprobs = np.log(np.array([0.98, 0.01, 0.01]))
        rng = np.random.default_rng(11)

        picks = [handler_mod._choose_token(logprobs, temperature=1.0, rng=rng) for _ in range(400)]

        assert any(p != 0 for p in picks), "temperature 1.0 should sometimes leave the argmax"


class TestTheLadderRespectsTheTimeLeft:
    """The regression that reached the pipeline: a guard that produced no transcript at all.

    The first live run of the fallback ladder FAILED the execution. Two windows were still
    'processing' at 775.7 s against the transcribe node's 780 s wait budget, so the node gave
    up on jobs that were still running — six rungs of a 214-token loop do not fit where one
    decode nearly filled the budget already. Upstream has no deadline to miss; a Lambda with a
    900 s ceiling behind a caller with a 780 s budget does.

    A rung is therefore attempted only while the time left covers what the previous attempt
    actually took plus a reserve. Running out settles for the best attempt so far, which is
    what exhausting the ladder does anyway.
    """

    class _Runner(RunnerStub):
        """Every attempt is repetitive, so only the clock can stop the ladder."""

        def __init__(self, seconds_per_attempt):
            self.tokens = TestTheTemperatureFallbackLadder._Tokens()
            self.seconds = seconds_per_attempt
            self.clock = 0.0
            self.calls = 0

        def transcribe_chunk(self, samples, *, prompt_ids, beam_size=1, temperature=0.0):  # noqa: ARG002
            self.calls += 1
            self.clock += self.seconds
            return [1] * 90, -0.2, [-0.2] * 90

    def _window(self):
        return np.zeros(1600, dtype=np.float32)

    def test_the_ladder_stops_when_another_rung_would_not_fit(self, monkeypatch):
        """Each attempt takes 200 s and the reserve is whatever the module says it is.

        The arithmetic is derived from the constant rather than restated, so this keeps
        asserting the RULE — a rung needs the last attempt's cost plus the reserve — if the
        reserve is ever retuned. The first attempt is unconditional; after that a rung runs
        only while `left - elapsed >= 200 + reserve`.
        """
        reserve = handler_mod.FALLBACK_RESERVE_SECONDS
        per_attempt = 200.0
        budget = 3 * per_attempt + reserve + 10.0  # room for exactly three attempts
        expected = 3
        runner = self._Runner(per_attempt)
        monkeypatch.setattr(handler_mod.time, "monotonic", lambda: runner.clock)

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
            time_left=lambda: budget - runner.clock,
        )

        assert runner.calls == expected, (
            f"with {budget:.0f}s and {per_attempt:.0f}s per attempt against a "
            f"{reserve:.0f}s reserve, expected {expected} attempts, got {runner.calls}"
        )
        assert attempt.repetitive, "it should still return the least-bad attempt"

    def test_a_cheap_chunk_still_gets_the_whole_ladder(self, monkeypatch):
        """The bound must not fire on chunks that are nowhere near the wall.

        Otherwise the fix for the timeout silently removes the guard it was protecting.
        """
        runner = self._Runner(2.0)
        monkeypatch.setattr(handler_mod.time, "monotonic", lambda: runner.clock)

        handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
            time_left=lambda: 800.0 - runner.clock,
        )

        assert runner.calls == 6, "a 2s attempt with 800s left should use every rung"

    def test_no_clock_means_no_bound(self, monkeypatch):
        """Outside Lambda there is no deadline to miss, so behaviour is upstream's."""
        runner = self._Runner(200.0)
        monkeypatch.setattr(handler_mod.time, "monotonic", lambda: runner.clock)

        handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
            time_left=None,
        )

        assert runner.calls == 6

    def test_the_first_attempt_is_never_declined(self, monkeypatch):
        """Even with no time left the chunk must be decoded once, or it returns nothing.

        A skipped first attempt would leave the batch a silent gap, which is worse than a
        repetitive one and impossible to distinguish downstream from genuine silence.
        """
        runner = self._Runner(200.0)
        monkeypatch.setattr(handler_mod.time, "monotonic", lambda: runner.clock)

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
            time_left=lambda: 0.0,
        )

        assert runner.calls == 1
        assert attempt.ids, "the first attempt's text must still come back"

    def test_the_attempt_records_how_long_it_took(self, monkeypatch):
        """The next rung's decision is made from this number, so it has to be real."""
        runner = self._Runner(7.0)
        monkeypatch.setattr(handler_mod.time, "monotonic", lambda: runner.clock)

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            self._window(),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
            time_left=lambda: 1000.0,
        )

        assert attempt.seconds == pytest.approx(7.0)


class TestBestOfMakesTheLadderWorthHaving:
    """`best_of` sampling — the piece whose absence forced the ladder off.

    openai/whisper draws `best_of` (5) hypotheses per fallback temperature and keeps the best.
    This drew ONE, and one sample against a beam search usually loses, so the ladder was worse
    than no ladder either way it settled: 0.2221 ranking by score, 0.2570 keeping the beam,
    against a 0.1863-0.2362 baseline on GLTH_202. No choice between candidates can fix a
    candidate set that weak, which is why the fix is more candidates rather than better ranking.

    Batched on the batch axis rather than looped, because five sequential decodes would multiply
    an already marginal cost by five: a rung costs 41-74 s and a window shares a 900 s ceiling.
    """

    HEADS = 2
    HEAD_DIM = 4
    FRAMES = 6
    VOCAB = 400
    TEXT = 1
    OTHER = 2

    class _Session:
        """Records the batch width it was fed, and answers per row."""

        def __init__(self, outer, input_names, is_decoder):
            self._outer = outer
            self._input_names = input_names
            self._is_decoder = is_decoder
            self.widths: list[int] = []
            self.calls = 0

        def get_inputs(self):
            return [type("I", (), {"name": n})() for n in self._input_names]

        def get_outputs(self):
            outs = ["logits"]
            for layer in range(2):
                for fam in ("decoder", "encoder"):
                    for kind in ("key", "value"):
                        outs.append(f"present.{layer}.{fam}.{kind}")
            return [type("O", (), {"name": n})() for n in outs]

        def run(self, _names, feed):
            outer = self._outer
            if not self._is_decoder:
                return [np.zeros((1, outer.FRAMES, 768), dtype=np.float32)]
            self.calls += 1
            ids = feed["input_ids"]
            rows, seq = ids.shape
            self.widths.append(rows)
            # A two-way choice every step, so sampling actually has something to choose and
            # different rows can diverge.
            logits = np.full((rows, seq, outer.VOCAB), -30.0, dtype=np.float32)
            logits[:, -1, outer.TEXT] = 1.0
            logits[:, -1, outer.OTHER] = 0.9
            out = [logits]
            past = feed["past_key_values.0.decoder.key"].shape[2]
            for _layer in range(2):
                for _kind in range(2):
                    out.append(
                        np.zeros((rows, outer.HEADS, past + seq, outer.HEAD_DIM), dtype=np.float32)
                    )
                for _kind in range(2):
                    out.append(
                        np.zeros(
                            (rows, outer.HEADS, outer.FRAMES, outer.HEAD_DIM), dtype=np.float32
                        )
                    )
            return out

    def _runner(self, tmp_path, tokenizer_json, generation_config, preprocessor_config):
        decoder_inputs = ["input_ids", "encoder_hidden_states"]
        for layer in range(2):
            for fam in ("decoder", "encoder"):
                for kind in ("key", "value"):
                    decoder_inputs.append(f"past_key_values.{layer}.{fam}.{kind}")
        decoder_inputs.append("use_cache_branch")

        outer = self
        sessions = []

        class _Ort:
            class GraphOptimizationLevel:  # noqa: N801
                ORT_ENABLE_BASIC = "basic"

            @staticmethod
            def SessionOptions():  # noqa: N802
                return type("O", (), {"graph_optimization_level": None})()

            @staticmethod
            def InferenceSession(path, _options=None):  # noqa: N802
                is_decoder = "decoder" in str(path)
                session = outer._Session(
                    outer, decoder_inputs if is_decoder else ["input_features"], is_decoder
                )
                if is_decoder:
                    sessions.append(session)
                return session

        tmp_path.mkdir(parents=True, exist_ok=True)
        config = dict(generation_config)
        config["max_length"] = 8
        for name, payload in (
            ("config.json", {"decoder_attention_heads": self.HEADS, "d_model": 768}),
            ("generation_config.json", config),
            ("preprocessor_config.json", preprocessor_config),
            ("tokenizer.json", tokenizer_json),
        ):
            (tmp_path / name).write_text(json.dumps(payload))
        paths = {
            "encoder_model_int8.onnx": str(tmp_path / "enc"),
            "decoder_model_merged_int8.onnx": str(tmp_path / "decoder"),
            **{
                n: str(tmp_path / n)
                for n in (
                    "config.json",
                    "generation_config.json",
                    "preprocessor_config.json",
                    "tokenizer.json",
                )
            },
        }
        return handler_mod.WhisperRunner(paths, ort=_Ort), sessions

    def test_five_hypotheses_cost_one_pass_per_step_not_five(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """THE test. The whole affordability argument rests on this.

        Five rows go through the graph together, so the decoder is called once per step with a
        batch of five — not five times with a batch of one.
        """
        runner, sessions = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config
        )

        runner._decode_sampled(
            np.zeros(16000, dtype=np.float32),
            prompt_ids=[101, 102, 103],
            temperature=0.4,
            best_of=5,
        )

        assert sessions[0].widths, "the decoder was never called"
        assert set(sessions[0].widths) == {5}, (
            f"expected every pass to carry 5 rows, saw widths {sorted(set(sessions[0].widths))}"
        )
        # One pass per step, so far fewer calls than 5 x steps.
        assert sessions[0].calls <= 8

    def test_the_kv_cache_is_sized_for_the_batch(self):
        """A batch-1 cache against a batch-5 feed is the failure this pins.

        It would not raise here — the graph would broadcast or misread it — so the shape is
        asserted directly rather than inferred from a decode that happened to finish.
        """
        config = {"decoder_attention_heads": 2, "d_model": 768}

        assert handler_mod.kv_cache_shape(config, past_length=0) == (1, 2, 0, 384)
        assert handler_mod.kv_cache_shape(config, past_length=3, batch=5) == (5, 2, 3, 384)

    def test_the_encoder_output_is_tiled_not_recomputed(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """It is a function of the audio, which every row shares."""
        runner, sessions = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config
        )
        encoder_out = np.zeros((1, self.FRAMES, 768), dtype=np.float32)

        runner._decode_sampled(
            np.zeros(16000, dtype=np.float32),
            prompt_ids=[101],
            temperature=0.4,
            best_of=3,
            encoder_out=encoder_out,
        )

        assert set(sessions[0].widths) == {3}

    def test_the_same_audio_gives_the_same_answer(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """Sampling is seeded from the audio, so a re-run of one asset produces one answer.

        The deliberate departure from upstream, kept: the nine-run measurement that started this
        work showed the variance came from exactly the chunks a ladder touches, so adopting the
        ladder verbatim would have added a second source of run-to-run difference.
        """
        first, _ = self._runner(
            tmp_path / "a", tokenizer_json, generation_config, preprocessor_config
        )
        second, _ = self._runner(
            tmp_path / "b", tokenizer_json, generation_config, preprocessor_config
        )
        audio = np.linspace(-0.5, 0.5, 16000, dtype=np.float32)

        a = first._decode_sampled(audio, prompt_ids=[101], temperature=0.6, best_of=5)
        b = second._decode_sampled(audio, prompt_ids=[101], temperature=0.6, best_of=5)

        assert a[0] == b[0]
        assert a[1] == pytest.approx(b[1])

    def test_the_winner_is_ranked_by_MEAN_logprob(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """A summed score always prefers the shortest hypothesis.

        Each extra token adds a negative number, so ranking on the total would systematically
        return whichever row stopped first — the same trap the beam search documents.
        """
        runner, _ = self._runner(tmp_path, tokenizer_json, generation_config, preprocessor_config)

        ids, mean_logprob, scores = runner._decode_sampled(
            np.zeros(16000, dtype=np.float32),
            prompt_ids=[101],
            temperature=0.4,
            best_of=4,
        )

        assert ids, "something should have been generated"
        assert len(scores) == len(ids), "one score per returned token"
        assert mean_logprob == pytest.approx(sum(scores) / len(scores))
        assert mean_logprob <= 0.0

    def test_best_of_one_still_works(
        self, tmp_path, tokenizer_json, generation_config, preprocessor_config
    ):
        """The degenerate width, so a caller can turn sampling breadth off without a branch."""
        runner, sessions = self._runner(
            tmp_path, tokenizer_json, generation_config, preprocessor_config
        )

        ids, _, _ = runner._decode_sampled(
            np.zeros(16000, dtype=np.float32),
            prompt_ids=[101],
            temperature=0.4,
            best_of=1,
        )

        assert set(sessions[0].widths) == {1}
        assert isinstance(ids, list)


class TestTheLadderIsAvailableButOffByDefault:
    """The default is upstream's ladder again, now that a rung has five candidates."""

    def test_the_default_is_one_rung_and_the_ladder_is_available(self):
        """OFF by measurement, not by omission — the mechanism is complete and parity-faithful.

        best_of=5 batched sampling was implemented, deployed and measured: WER 0.2865 against a
        0.1795-0.1861 baseline, with transcription roughly twice as slow. Five samples do not
        rescue the failure mode, because the passage that degenerates is sung music and every
        draw from that distribution is degenerate — the settle rule correctly kept the beam
        result and the runaway survived it.
        """
        assert seg.DEFAULT_TEMPERATURES == (0.0,)
        assert seg.UPSTREAM_TEMPERATURES == (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)

    def test_best_of_defaults_to_five(self):
        assert handler_mod.DEFAULT_BEST_OF == 5

    def test_a_repetitive_chunk_is_retried_when_the_ladder_is_passed(self):
        """The mechanism still works on demand; only the default changed."""
        runner = TestTheTemperatureFallbackLadder._Runner(
            {
                0.0: ([1] * 90, -0.2),
                0.2: ([2, 200], -0.4),
            }
        )

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            np.zeros(1600, dtype=np.float32),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
        )

        assert runner.seen == [0.0, 0.2], "passing the ladder should spend a second decode"
        assert attempt.temperature == 0.2
        assert not attempt.repetitive


class TestTheLadderGetsAFixedSliceOfTheInvocation:
    """The bound that the per-rung reserve does not give you, and that failed twice without it.

    `FALLBACK_RESERVE_SECONDS` stops ONE rung that will not fit. It says nothing about how many
    CHUNKS each spend rungs, and that gap failed the pipeline twice more after the ladder was
    re-enabled: a window has ~3 chunks that fail the compression test, five rungs each at 41-74 s
    is ~750 s of extra work on top of a 400-700 s base decode, and windows sat at 835-837 s
    against the caller's 840 s budget. Narrowing windows from 120 s to 90 s did not help, because
    what varies is speech density inside the window rather than its wall width.

    So the ladder gets `FALLBACK_TIME_SHARE` of the invocation and no more. On the most expensive
    windows it therefore does not run at all — which is the intended trade, because those are
    exactly the windows where the caller is about to abandon a job that is still running.
    """

    def test_the_share_is_a_quarter_of_the_invocation(self):
        assert handler_mod.FALLBACK_TIME_SHARE == 0.25

    def test_the_settled_attempt_reports_the_WHOLE_ladders_cost(self, monkeypatch):
        """Left as the chosen attempt's own, an early settle would charge the slice nothing.

        This is the accounting bug that would have made the budget useless: settling on
        `attempts[0]` after six passes must not report one pass worth of time.
        """
        runner = TestTheLadderRespectsTheTimeLeft._Runner(10.0)
        monkeypatch.setattr(handler_mod.time, "monotonic", lambda: runner.clock)

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            np.zeros(1600, dtype=np.float32),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
            time_left=lambda: 10_000.0,
        )

        assert runner.calls == 6, "every rung should have run"
        assert attempt.seconds == pytest.approx(10.0), "its own pass"
        assert attempt.total_seconds == pytest.approx(60.0), "all six"
        # What the caller charges against the slice: the passes spent LOOKING, not the winner.
        assert attempt.total_seconds - attempt.seconds == pytest.approx(50.0)

    def test_a_winning_first_attempt_costs_the_slice_nothing(self, monkeypatch):
        """A chunk that passed immediately used no extra passes, so it is not the guard's cost."""
        runner = TestTheTemperatureFallbackLadder._Runner({0.0: ([2, 200], -0.3)})
        monkeypatch.setattr(handler_mod.time, "monotonic", lambda: 0.0)

        attempt = handler_mod.decode_chunk_with_fallback(
            runner,
            np.zeros(1600, dtype=np.float32),
            prompt_ids=[101],
            beam_size=2,
            temperatures=seg.UPSTREAM_TEMPERATURES,
        )

        assert attempt.total_seconds - attempt.seconds == pytest.approx(0.0)
