"""ct2-asr: m2cv6's batch composition and word assignment, and the result contract.

faster-whisper itself is never imported here — a fake model stands in for it — because
what this image adds on top of the decoder is exactly the part that can be tested without
one: how regions become batches, how decoded words come back to asset time, and that the
response is the shape the Models Service already normalizes for onnx-asr.
"""

from __future__ import annotations

import hashlib
import importlib.util
import pathlib
import sys
from types import SimpleNamespace

import numpy as np
import pytest

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _SRC / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


batching = _load("batching")
ct2_assets = _load("ct2_assets")
handler = _load("handler")


# =============================================================================
# Batch composition
# =============================================================================


class TestBatchesAreM2cv6s:
    def test_every_group_is_followed_by_half_a_second_and_offsets_account_for_it(self):
        (batch,) = batching.build_batches([(10.0, 12.0), (20.0, 23.0), (30.0, 31.0)])
        assert [g.offset for g in batch] == pytest.approx([0.0, 2.5, 6.0])
        assert [g.index for g in batch] == [0, 1, 2]

    def test_a_batch_is_flushed_before_it_would_pass_28_seconds(self):
        spans = [(0.0, 10.0), (20.0, 30.0), (40.0, 50.0)]
        batches = batching.build_batches(spans)
        # 10.5 + 10.5 = 21 fits; + 10.5 = 31.5 does not.
        assert [len(b) for b in batches] == [2, 1]
        assert batches[1][0].offset == 0.0

    def test_a_group_longer_than_the_target_is_its_own_batch(self):
        batches = batching.build_batches([(0.0, 5.0), (10.0, 70.0), (80.0, 82.0)])
        assert [[g.index for g in b] for b in batches] == [[0], [1], [2]]

    def test_empty_spans_are_skipped(self):
        batches = batching.build_batches([(5.0, 5.0), (6.0, 7.0)])
        assert [[g.index for g in b] for b in batches] == [[1]]

    def test_the_batch_audio_is_groups_then_silence(self):
        samples = np.arange(16000 * 4, dtype=np.float32)
        (batch,) = batching.build_batches([(1.0, 1.5), (3.0, 3.25)])
        audio = handler.batch_audio(samples, batch)
        assert len(audio) == 8000 + 8000 + 4000 + 8000
        assert audio[0] == 16000.0  # the first group starts at 1.0 s
        assert not audio[8000:16000].any()  # its pad
        assert audio[16000] == 48000.0  # the second group starts at 3.0 s
        assert not audio[20000:].any()  # the pad after the LAST group too


# =============================================================================
# Word assignment
# =============================================================================


def _word(start, end, text, segment=0, p=0.9):
    return batching.Word(start, end, text, p, segment)


class TestWordsComeBackToTheirGroup:
    def setup_method(self):
        (self.batch,) = batching.build_batches([(100.0, 102.0), (200.0, 203.0)])

    def test_a_word_in_the_pad_after_a_group_belongs_to_that_group(self):
        """The soft window: a group owns its audio up to the NEXT group's offset."""
        cues = batching.words_to_cues([_word(2.2, 2.4, " late")], self.batch)
        # Mapped into the real gap after the group (regions are >= 1 s apart), never
        # into the next group.
        assert cues[0]["start"] == pytest.approx(102.2)
        assert cues[0]["end"] == pytest.approx(102.4)

    def test_mapping_never_runs_past_the_groups_pad(self):
        windows = batching.soft_windows(self.batch)
        group = batching.owner_of(2.9, self.batch, windows)
        assert batching.to_asset_time(2.9, group) == pytest.approx(200.4)  # owned by group 2
        assert batching.to_asset_time(9.0, self.batch[0]) == pytest.approx(102.5)

    def test_times_are_mapped_through_the_owning_group(self):
        cues = batching.words_to_cues([_word(3.0, 3.5, " second")], self.batch)
        assert cues[0]["start"] == pytest.approx(200.5)
        assert cues[0]["end"] == pytest.approx(201.0)

    def test_a_segment_across_the_pad_is_two_cues(self):
        words = [_word(1.0, 1.4, " end"), _word(1.5, 1.9, " of"), _word(2.6, 3.0, " next")]
        cues = batching.words_to_cues(words, self.batch)
        assert [c["text"] for c in cues] == ["end of", "next"]
        assert cues[1]["start"] == pytest.approx(200.1)

    def test_a_new_segment_starts_a_new_cue(self):
        words = [_word(0.1, 0.4, " one", segment=0), _word(0.5, 0.9, " two", segment=1)]
        assert [c["text"] for c in batching.words_to_cues(words, self.batch)] == ["one", "two"]

    def test_a_word_past_every_window_goes_to_the_nearest_group_not_the_bin(self):
        cues = batching.words_to_cues([_word(9.0, 9.2, " stray")], self.batch)
        assert cues and cues[0]["text"] == "stray"

    def test_words_carry_their_probability_for_the_sentence_confidence(self):
        cues = batching.words_to_cues([_word(0.1, 0.4, " hi", p=0.7512)], self.batch)
        assert cues[0]["words"] == [
            {"word": "hi", "start": 100.1, "end": 100.4, "probability": 0.751}
        ]

    def test_blank_words_are_dropped(self):
        assert batching.words_to_cues([_word(0.1, 0.2, "  ")], self.batch) == []


# =============================================================================
# Request handling
# =============================================================================


class TestTheRequest:
    def test_no_regions_means_the_whole_file(self):
        assert handler.resolve_spans(None, total_seconds=12.5) == [(0.0, 12.5)]

    def test_regions_are_clamped_and_open_ended_regions_run_to_the_end(self):
        spans = handler.resolve_spans(
            [{"startMs": 1000, "endMs": 99000}, {"startMs": 5000, "endMs": 0}], total_seconds=10.0
        )
        assert spans == [(1.0, 10.0), (5.0, 10.0)]

    def test_a_region_past_the_audio_is_dropped(self):
        assert handler.resolve_spans([{"startMs": 20000, "endMs": 21000}], total_seconds=10.0) == []

    def test_beam_size_defaults_to_m2cv6s_and_is_bounded(self):
        assert handler.resolve_beam_size(None) == 2
        with pytest.raises(handler.TranscriptionRequestError):
            handler.resolve_beam_size(9)

    def test_an_over_long_request_is_refused_with_a_number(self):
        with pytest.raises(handler.TranscriptionRequestError, match="301.0s"):
            handler.refuse_over_long_input(301.0, 300.0)
        handler.refuse_over_long_input(301.0, None)

    def test_the_handler_refuses_a_non_s3_uri_before_loading_anything(self):
        with pytest.raises(handler.TranscriptionRequestError, match="s3://"):
            handler.handler({"audioUri": "https://example.invalid/a.wav"})


# =============================================================================
# The decode, against a fake faster-whisper
# =============================================================================


class _FakeModel:
    def __init__(self, per_call):
        self.per_call = list(per_call)
        self.calls = []

    def transcribe(self, audio, **kwargs):
        self.calls.append((len(audio), kwargs))
        segments = self.per_call.pop(0)
        info = SimpleNamespace(language="en", language_probability=0.97)
        if isinstance(segments, Exception):
            error = segments

            def failing():
                yield _segment([(0.1, 0.5, " partial")])
                raise error

            return failing(), info
        return iter(segments), info


def _segment(words, *, text=None, temperature=0.0):
    return SimpleNamespace(
        start=words[0][0] if words else 0.0,
        end=words[-1][1] if words else 0.0,
        text=text if text is not None else "".join(w[2] for w in words),
        avg_logprob=-0.2,
        no_speech_prob=0.01,
        temperature=temperature,
        words=[SimpleNamespace(start=s, end=e, word=w, probability=0.9) for s, e, w in words],
    )


class TestTheDecode:
    def test_the_result_is_the_contract_onnx_asr_publishes(self):
        samples = np.zeros(16000 * 30, dtype=np.float32)
        model = _FakeModel([[_segment([(0.1, 0.5, " Hello"), (0.6, 0.9, " there.")])]])
        result = handler.transcribe_samples(
            samples, model=model, spans=[(10.0, 12.0)], language="en", duration=30.0
        )
        assert result["schema"] == "audio.transcription-result.v1"
        assert result["text"] == "Hello there."
        (segment,) = result["segments"]
        assert segment["timeRange"]["startTime"] == {"value": 10.1, "rate": 1}
        assert segment["timeRange"]["duration"]["value"] == pytest.approx(0.8)
        assert segment["speaker"] is None
        assert [w["word"] for w in segment["words"]] == ["Hello", "there."]
        assert set(result["quality"]) >= {"score", "compressionRatio", "probableLoop"}
        assert result["provenance"]["decoder"] == "faster-whisper"
        assert "languageConfidence" not in result  # the caller supplied the language

    def test_m2cv6s_options_reach_the_decoder(self):
        model = _FakeModel([[]])
        handler.transcribe_samples(
            np.zeros(16000 * 5, dtype=np.float32),
            model=model,
            spans=[(0.0, 2.0)],
            language="en",
            beam_size=2,
            duration=5.0,
        )
        ((length, kwargs),) = model.calls
        assert length == int(2.5 * 16000)  # the group plus its 0.5 s pad
        assert kwargs["beam_size"] == 2
        assert kwargs["word_timestamps"] is True
        assert kwargs["vad_filter"] is False
        # Everything else stays at faster-whisper's defaults, as m2cv6 leaves it.
        assert "temperature" not in kwargs and "condition_on_previous_text" not in kwargs

    def test_a_detected_language_is_reported_with_its_confidence(self):
        model = _FakeModel([[_segment([(0.1, 0.5, " Bonjour")])]])
        result = handler.transcribe_samples(
            np.zeros(16000 * 3, dtype=np.float32), model=model, spans=[(0.0, 1.0)], duration=3.0
        )
        assert result["language"] == "en"
        assert result["languageConfidence"] == pytest.approx(0.97)

    def test_one_call_per_batch(self):
        model = _FakeModel([[], []])
        handler.transcribe_samples(
            np.zeros(16000 * 60, dtype=np.float32),
            model=model,
            spans=[(0.0, 20.0), (25.0, 45.0)],
            language="en",
            duration=60.0,
        )
        assert len(model.calls) == 2

    def test_a_segment_without_word_timings_keeps_its_text(self):
        seg = _segment([], text=" whole segment")
        seg.start, seg.end = 0.2, 1.0
        model = _FakeModel([[seg]])
        result = handler.transcribe_samples(
            np.zeros(16000 * 3, dtype=np.float32),
            model=model,
            spans=[(5.0, 7.0)],
            language="en",
            duration=3.0,
        )
        assert result["text"] == "whole segment"
        (cue,) = result["segments"]
        assert cue["timeRange"]["startTime"]["value"] == pytest.approx(5.2)
        # Each word kept, timings estimated, and no score invented for them.
        assert [w["word"] for w in cue["words"]] == ["whole", "segment"]
        assert all("probability" not in w for w in cue["words"])
        assert cue["wordTimings"] == "estimated" and cue["wordProbabilities"] == "unavailable"

    def test_a_word_alignment_failure_keeps_the_batch_without_word_timings(self):
        # faster-whisper 1.2.1 raised this inside find_alignment on one news programme,
        # deterministically, and the whole request failed.
        whole = _segment([], text=" partial and the rest")
        whole.start, whole.end = 0.1, 2.0
        model = _FakeModel(
            [
                IndexError("boolean index did not match indexed array along axis 0"),
                [whole],
            ]
        )
        result = handler.transcribe_samples(
            np.zeros(16000 * 3, dtype=np.float32),
            model=model,
            spans=[(5.0, 7.0)],
            language="en",
            duration=3.0,
        )
        assert [c[1]["word_timestamps"] for c in model.calls] == [True, False]
        assert result["text"] == "partial and the rest"
        assert result["quality"]["wordTimingFallbacks"] == 1
        # The partial first attempt left nothing behind.
        assert len(result["segments"]) == 1

    def test_another_decode_error_still_fails_the_request(self):
        model = _FakeModel([RuntimeError("out of memory")])
        with pytest.raises(RuntimeError):
            handler.transcribe_samples(
                np.zeros(16000 * 3, dtype=np.float32),
                model=model,
                spans=[(0.0, 1.0)],
                language="en",
                duration=3.0,
            )

    def test_fallbacks_are_counted(self):
        model = _FakeModel([[_segment([(0.1, 0.5, " x")], temperature=0.4)]])
        result = handler.transcribe_samples(
            np.zeros(16000 * 3, dtype=np.float32),
            model=model,
            spans=[(0.0, 1.0)],
            language="en",
            duration=3.0,
        )
        assert result["quality"]["temperatureFallbacks"] == 1


# =============================================================================
# The model directory
# =============================================================================


class TestTheBundle:
    def test_every_missing_member_is_named_at_once(self):
        env = {"model.bin": {"s3Uri": "s3://b/k", "sha256": "x"}}
        with pytest.raises(ct2_assets.AssetConfigError) as caught:
            ct2_assets.validate_bundle(env)
        for member in (
            "config.json",
            "vocabulary.json",
            "tokenizer.json",
            "preprocessor_config.json",
        ):
            assert member in str(caught.value)

    def test_a_member_that_does_not_match_its_pin_is_refused_and_not_cached(self, tmp_path):
        class _S3:
            def download_file(self, _bucket, _key, target):
                pathlib.Path(target).write_bytes(b"not the model")

        bundle = {"model.bin": {"s3Uri": "s3://b/model.bin", "sha256": "0" * 64}}
        with pytest.raises(ct2_assets.AssetIntegrityError):
            ct2_assets.ensure_bundle(bundle, s3_client=_S3(), cache_root=str(tmp_path))
        assert not list(tmp_path.iterdir())

    def test_a_verified_bundle_is_a_model_directory(self, tmp_path):
        payload = b"weights"

        class _S3:
            def download_file(self, _bucket, _key, target):
                pathlib.Path(target).write_bytes(payload)

        bundle = {
            "model.bin": {
                "s3Uri": "s3://b/model.bin",
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        }
        root = ct2_assets.ensure_bundle(bundle, s3_client=_S3(), cache_root=str(tmp_path))
        assert (pathlib.Path(root) / "model.bin").read_bytes() == payload


# =============================================================================
# Word alignment guard (faster-whisper 1.2.1 find_alignment)
# =============================================================================


class _Tok:
    eot = 99

    def split_to_word_tokens(self, tokens):
        body = [t for t in tokens if t != self.eot]
        return [f" w{t}" for t in body] + [""], [[t] for t in body] + [[self.eot]]


def _result(pairs, probs):
    return SimpleNamespace(alignments=pairs, text_token_probs=np.array(probs, dtype=float))


class TestWordAlignments:
    def test_a_good_alignment_gives_words_with_probabilities(self):
        # Two words and eot: text index jumps at 0, 1, 2 over time indices 0, 10, 20.
        res = _result([(0, 0), (1, 10), (2, 20)], [0.9, 0.8, 1.0])
        (words,) = handler.word_alignments([res], _Tok(), [[1, 2]], tokens_per_second=50.0)
        assert [w["word"] for w in words] == [" w1", " w2"]
        assert words[0]["start"] == 0.0 and words[1]["start"] == pytest.approx(0.2)
        assert words[0]["probability"] == pytest.approx(0.9)

    def test_an_empty_alignment_recovers_the_words_with_their_decoder_scores(self):
        # The live failure: CTranslate2 returned no alignment pairs for one segment, but
        # its token probabilities (from the decoder) were there.
        good = _result([(0, 0), (1, 10), (2, 20)], [0.9, 0.8, 1.0])
        empty = _result([], [0.2, 0.4])
        estimated: list = []
        out = handler.word_alignments(
            [good, empty], _Tok(), [[1, 2], [3, 4]], 50.0, span_seconds=1.0, estimated=estimated
        )
        assert len(out[0]) == 2
        assert [w["word"] for w in out[1]] == [" w3", " w4"]
        assert [w["probability"] for w in out[1]] == [pytest.approx(0.2), pytest.approx(0.4)]
        assert out[1][0]["start"] == 0.0 and out[1][-1]["end"] == pytest.approx(1.0)
        assert estimated == [(3, 4)]

    def test_without_token_scores_the_words_have_no_probability_not_zero(self):
        empty = _result([], [])
        (words,) = handler.word_alignments([empty], _Tok(), [[3, 4]], 50.0, span_seconds=0.5)
        assert [w["probability"] for w in words] == [None, None]

    def test_too_few_jumps_for_the_words_is_recovered_too(self):
        res = _result([(0, 0), (0, 5)], [0.9, 0.9])
        estimated: list = []
        (words,) = handler.word_alignments(
            [res], _Tok(), [[1, 2]], 50.0, span_seconds=0.4, estimated=estimated
        )
        assert len(words) == 2 and estimated == [(1, 2)]


class TestFlags:
    def _run(self, segments, estimated_tokens=()):
        class Model(_FakeModel):
            def transcribe(self, audio, **kwargs):
                out = super().transcribe(audio, **kwargs)
                self.estimated_tokens.extend(estimated_tokens)
                return out

        model = Model([segments])
        return handler.transcribe_samples(
            np.zeros(16000 * 3, dtype=np.float32),
            model=model,
            spans=[(0.0, 2.0)],
            language="en",
            duration=3.0,
        )

    def test_an_estimated_segment_is_flagged_and_counted(self):
        seg = _segment([(0.1, 0.3, " Bram"), (0.3, 0.6, " Okafor.")])
        seg.tokens = [7, 8]
        result = self._run([seg], estimated_tokens=[(7, 8)])
        (cue,) = result["segments"]
        assert cue["wordTimings"] == "estimated"
        assert "wordProbabilities" not in cue  # the words kept their decoder scores
        assert result["quality"]["wordTimingsEstimatedSegments"] == 1
        assert result["quality"]["wordProbabilitiesUnavailableSegments"] == 0

    def test_unscored_words_go_out_without_a_probability_and_the_cue_says_so(self):
        seg = _segment([(0.1, 0.3, " Bram"), (0.3, 0.6, " Okafor.")])
        seg.tokens = [7, 8]
        for w in seg.words:
            w.probability = None
        result = self._run([seg], estimated_tokens=[(7, 8)])
        (cue,) = result["segments"]
        assert cue["wordProbabilities"] == "unavailable"
        assert all("probability" not in w for w in cue["words"])
        assert result["quality"]["wordProbabilitiesUnavailableSegments"] == 1

    def test_an_aligned_segment_carries_no_flag(self):
        seg = _segment([(0.1, 0.3, " Hello")])
        seg.tokens = [5]
        result = self._run([seg], estimated_tokens=[(7, 8)])
        assert "wordTimings" not in result["segments"][0]
        assert result["quality"]["wordTimingsEstimatedSegments"] == 0
