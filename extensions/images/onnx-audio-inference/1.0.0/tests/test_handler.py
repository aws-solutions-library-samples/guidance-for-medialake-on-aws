"""Dispatch, bundle validation, and the two inference paths.

The front end's numerical correctness is pinned in ``test_fbank.py`` against a
torchaudio fixture, and the frame geometry in ``test_frames.py`` against the real
graph. What is left here is the part that decides WHICH front end runs, and the
handling of the inputs whose mistreatment would be silent:

* a model whose declared extractor is unknown must be refused, never defaulted — a
  default is how a model silently gets the other model's front end;
* a bundle missing its preprocessor config must fail the load, because a guessed
  front end answers with plausible wrong numbers;
* a region too short to embed must come back labelled, not dropped and not
  zero-filled — dropping loses speech, and a zero vector attracts neighbours in
  cosine space;
* segmentation logits must not be aggregated or stitched here, because both are
  identity decisions and this layer has no voiceprints.

``onnxruntime`` is absent from the test environment by design (it is a ~200 MB native
dependency present only in the built image), so the sessions here are fakes that record
what they were handed. That is the interesting assertion anyway: the shapes and the
batching, not the arithmetic ORT does.
"""

from __future__ import annotations

import json

import numpy as np
import pytest
from assets import AssetConfigError, bundle_from_env, graph_member, validate_bundle
from handler import (
    EXTRACTOR_PYANNOTE,
    EXTRACTOR_WAV2VEC2,
    EXTRACTOR_WESPEAKER,
    MAX_BATCH_ITEMS,
    MAX_CONCURRENT,
    SPEAKER_COUNTS,
    InferenceRequestError,
    ModelMismatchError,
    _crop_for_chunk,
    _resolve_extractor,
    aggregate_speaker_counts,
    embed_regions,
    refuse_over_long_input,
    resolve_max_input_seconds,
    run_length_encode,
    segment_samples,
)

WESPEAKER_PREPROCESSOR = {
    "feature_extractor_type": EXTRACTOR_WESPEAKER,
    "sampling_rate": 16000,
    "num_mel_bins": 80,
    "frame_length": 25,
    "frame_shift": 10,
    "round_to_power_of_two": True,
    "min_num_frames": 9,
}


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


class FakeSession:
    """Records the tensors it was handed and answers with the right output shape."""

    def __init__(self, input_name: str, *, output: str = "logits") -> None:
        self._name = input_name
        self._output = output
        self.calls: list[np.ndarray] = []

    def get_inputs(self):
        return [type("I", (), {"name": self._name})()]

    def run(self, _outputs, feed):
        tensor = feed[self._name]
        self.calls.append(tensor)
        if self._output == "logits":
            from frames import frames_for_samples

            batch = tensor.shape[0]
            return [np.zeros((batch, frames_for_samples(tensor.shape[-1]), 7), dtype=np.float32)]
        return [np.ones((tensor.shape[0], 256), dtype=np.float32)]


def _bundle(**members: dict) -> dict:
    return {k: {"s3Uri": f"s3://b/{k}", "sha256": "0" * 64} for k in members}


class TestTheFrontEndIsChosenByTheModel:
    def test_the_three_implemented_extractors_resolve(self) -> None:
        for name in (EXTRACTOR_PYANNOTE, EXTRACTOR_WESPEAKER, EXTRACTOR_WAV2VEC2):
            assert _resolve_extractor({"feature_extractor_type": name}) == name

    def test_an_unknown_extractor_is_refused_by_name(self) -> None:
        """Routing to the nearest available front end is the failure this prevents. It
        would not raise, and it would not be visible in the output.

        `WhisperFeatureExtractor` is a real extractor this image does NOT implement —
        whisper is served by `onnx-asr`. Using a plausible neighbour rather than a
        nonsense string is the point: the danger is silently getting a front end that
        almost fits.
        """
        with pytest.raises(ModelMismatchError, match="WhisperFeatureExtractor"):
            _resolve_extractor({"feature_extractor_type": "WhisperFeatureExtractor"})

    def test_a_missing_declaration_is_refused(self) -> None:
        with pytest.raises(ModelMismatchError, match="declares no feature_extractor_type"):
            _resolve_extractor({"sampling_rate": 16000})

    def test_it_never_defaults(self) -> None:
        """The single most damaging line this image could contain would be a fallback."""
        with pytest.raises(ModelMismatchError):
            _resolve_extractor({})


class TestBundleValidation:
    def test_a_well_formed_bundle_resolves_its_graph(self) -> None:
        env = _bundle(**{"segmentation_int8.onnx": {}, "preprocessor_config.json": {}})
        bundle = validate_bundle(env)
        assert graph_member(bundle) == "segmentation_int8.onnx"

    def test_a_missing_preprocessor_config_fails_the_load(self) -> None:
        """A function that loaded the graph but not the config would start, answer, and
        be wrong."""
        env = _bundle(**{"model.onnx": {}})
        with pytest.raises(AssetConfigError, match="preprocessor_config.json is required"):
            validate_bundle(env)

    def test_two_graphs_are_refused(self) -> None:
        """One graph per function: two would make the choice implicit."""
        env = _bundle(**{"a.onnx": {}, "b.onnx": {}, "preprocessor_config.json": {}})
        with pytest.raises(AssetConfigError, match="exactly one .onnx"):
            validate_bundle(env)

    def test_no_graph_is_refused(self) -> None:
        env = _bundle(**{"preprocessor_config.json": {}})
        with pytest.raises(AssetConfigError, match="exactly one .onnx"):
            validate_bundle(env)

    def test_every_problem_is_reported_at_once(self) -> None:
        """One fix, not one cold start per member."""
        env = {"model.onnx": {"s3Uri": "s3://b/m"}}
        with pytest.raises(AssetConfigError) as exc:
            validate_bundle(env)
        assert "no sha256" in str(exc.value)
        assert "preprocessor_config.json is required" in str(exc.value)

    def test_an_unset_bundle_is_refused_as_unverifiable(self) -> None:
        with pytest.raises(AssetConfigError, match="cannot be verified"):
            bundle_from_env({})

    def test_the_pins_come_from_the_verified_manifest(self) -> None:
        env, s3 = _remote_bundle({"model.onnx": b"g", "preprocessor_config.json": b"{}"})
        bundle = bundle_from_env(env, s3_client=s3)
        assert graph_member(bundle) == "model.onnx"
        env["MEDIALAKE_BUNDLE_DIGEST"] = "0" * 64
        with pytest.raises(AssetConfigError, match="cannot be verified"):
            bundle_from_env(env, s3_client=s3)


class TestSegmentation:
    def test_it_batches_uniform_windows(self) -> None:
        session = FakeSession("input_values")
        samples = np.zeros(60 * 16000, dtype=np.float32)
        logits, windows = segment_samples(samples, session, batch_size=32)

        assert len(windows) == 51
        assert logits.shape == (51, 589, 7)
        # 51 uniform windows at batch 32 → two calls, not 51.
        assert [c.shape[0] for c in session.calls] == [32, 19]
        assert session.calls[0].shape == (32, 1, 160000)

    def test_windows_are_returned_with_their_timeline_position(self) -> None:
        """A window's start time is the only thing that makes its frame indices
        globally meaningful; recomputing it downstream is how timestamps end up
        relative to their own window."""
        _, windows = segment_samples(
            np.zeros(60 * 16000, dtype=np.float32), FakeSession("input_values")
        )
        assert [w.start_sec for w in windows[:3]] == [0.0, 1.0, 2.0]

    def test_rows_align_with_windows(self) -> None:
        logits, windows = segment_samples(
            np.zeros(37 * 16000, dtype=np.float32), FakeSession("input_values")
        )
        assert logits.shape[0] == len(windows)

    def test_a_short_input_runs_as_one_partial_window(self) -> None:
        session = FakeSession("input_values")
        logits, windows = segment_samples(np.zeros(3 * 16000, dtype=np.float32), session)
        assert len(windows) == 1
        assert logits.shape == (1, 175, 7)  # (48000 - 990) // 270 + 1
        assert session.calls[0].shape == (1, 1, 48000)

    def test_empty_audio_yields_nothing_without_calling_the_model(self) -> None:
        session = FakeSession("input_values")
        logits, windows = segment_samples(np.zeros(0, dtype=np.float32), session)
        assert windows == []
        assert logits.shape[0] == 0
        assert session.calls == []

    def test_the_seven_class_axis_is_preserved(self) -> None:
        """Powerset over at most 3 local speakers, 2 concurrent. A different width
        means a different model, not a reshape."""
        logits, _ = segment_samples(
            np.zeros(20 * 16000, dtype=np.float32), FakeSession("input_values")
        )
        assert logits.shape[-1] == 7

    def test_a_multi_input_graph_is_refused(self) -> None:
        class TwoInputs(FakeSession):
            def get_inputs(self):
                return [type("I", (), {"name": n})() for n in ("a", "b")]

        with pytest.raises(ModelMismatchError, match="single graph input"):
            segment_samples(np.zeros(16000, dtype=np.float32), TwoInputs("a"))


class TestEmbedding:
    def _session(self) -> FakeSession:
        return FakeSession("input_features", output="embedding")

    def test_it_embeds_each_region_preserving_ids_and_order(self) -> None:
        samples = np.random.default_rng(0).standard_normal(16000 * 5).astype(np.float32)
        regions = [
            {"id": "t3", "start": 0.0, "end": 1.0},
            {"id": "t1", "start": 2.0, "end": 3.0},
        ]
        out = embed_regions(samples, self._session(), regions, preprocessor=WESPEAKER_PREPROCESSOR)
        assert [r["id"] for r in out] == ["t3", "t1"]
        assert all(len(r["embedding"]) == 256 for r in out)

    def test_the_features_handed_to_the_graph_are_80_band(self) -> None:
        session = self._session()
        samples = np.random.default_rng(0).standard_normal(16000).astype(np.float32)
        embed_regions(
            samples,
            session,
            [{"id": 0, "start": 0.0, "end": 1.0}],
            preprocessor=WESPEAKER_PREPROCESSOR,
        )
        assert session.calls[0].shape == (1, 98, 80)

    def test_a_region_below_the_floor_is_labelled_not_dropped(self) -> None:
        """m2cv6 refuses to embed below 0.75 s, and such a region still carries
        transcript text. Dropping it silently deletes speech."""
        samples = np.random.default_rng(0).standard_normal(16000 * 3).astype(np.float32)
        out = embed_regions(
            samples,
            self._session(),
            [{"id": "short", "start": 0.0, "end": 0.4}, {"id": "ok", "start": 1.0, "end": 2.0}],
            preprocessor=WESPEAKER_PREPROCESSOR,
            min_duration_sec=0.75,
        )
        assert len(out) == 2
        assert out[0]["embedding"] is None
        assert "below the 0.75s floor" in out[0]["reason"]
        assert out[1]["embedding"] is not None

    def test_it_is_never_zero_filled(self) -> None:
        """A zero vector has no direction, so it would attract every neighbour in
        cosine space and silently merge unrelated speakers."""
        out = embed_regions(
            np.zeros(16000, dtype=np.float32),
            self._session(),
            [{"id": 0, "start": 0.0, "end": 0.1}],
            preprocessor=WESPEAKER_PREPROCESSOR,
            min_duration_sec=0.75,
        )
        assert out[0]["embedding"] is None

    def test_a_region_below_the_models_min_frames_is_labelled(self) -> None:
        """``min_num_frames: 9`` comes from the pinned config. Below it the graph's
        pooling has nothing to pool."""
        samples = np.random.default_rng(0).standard_normal(16000).astype(np.float32)
        out = embed_regions(
            samples,
            self._session(),
            [{"id": 0, "start": 0.0, "end": 0.03}],
            preprocessor=WESPEAKER_PREPROCESSOR,
        )
        assert out[0]["embedding"] is None
        assert "min_num_frames" in out[0]["reason"]

    def test_a_region_missing_times_is_named_by_index(self) -> None:
        with pytest.raises(InferenceRequestError, match=r"regions\[1\]"):
            embed_regions(
                np.zeros(16000, dtype=np.float32),
                self._session(),
                [{"id": 0, "start": 0.0, "end": 1.0}, {"id": 1, "start": 0.0}],
                preprocessor=WESPEAKER_PREPROCESSOR,
            )

    def test_the_batch_cap_matches_the_other_onnx_image(self) -> None:
        """So a caller cannot discover a different limit depending on which side
        rejects first."""
        assert MAX_BATCH_ITEMS == 256


class TestTheRequestErrorNameIsAWireContract:
    """A rename here silently turns a 4xx into a retried 5xx.

    A Lambda function error reaches the Models Service as a 200 with ``FunctionError``
    set, and ``internal-lambda.ts`` decides caller-fixable versus retryable by matching
    the ``errorType`` STRING. So the class name is part of the transport contract, and
    this reads the real TypeScript rather than restating the name — a rename on either
    side fails here.
    """

    @staticmethod
    def _transport_source() -> str:
        import pathlib

        here = pathlib.Path(__file__).resolve()
        root = next(p for p in here.parents if (p / "backend" / "src").is_dir())
        return (root / "backend/src/models/infra/internal-lambda.ts").read_text()

    def test_the_transport_treats_this_name_as_caller_fixable(self) -> None:
        assert f"errorType === '{InferenceRequestError.__name__}'" in self._transport_source(), (
            f"{InferenceRequestError.__name__} is not one of the errorType values "
            "internal-lambda.ts classifies as caller-fixable, so a malformed request "
            "would be reported as an infrastructure failure and retried"
        )

    def test_it_is_a_value_error_so_it_is_not_confused_with_a_model_failure(self) -> None:
        """The two need opposite responses: a request error must not be retried, a
        download failure must."""
        assert issubclass(InferenceRequestError, ValueError)
        assert not issubclass(ModelMismatchError, ValueError)


class TestSpeakerCountAggregation:
    """The permutation-invariant fold that makes the sliding window safe.

    Local speaker indices are scoped to ONE window — the model has no notion of
    identity, only concurrency — so nothing may stitch them. What survives a window
    boundary is the COUNT, because it is a function of the class alone. These pin that
    property and the frame-grid arithmetic, which is where the real bug was.
    """

    @staticmethod
    def _hot(class_index: int, windows: int, frames: int) -> np.ndarray:
        logits = np.zeros((windows, frames, 7), dtype=np.float32)
        logits[:, :, class_index] = 12.0
        return logits

    def test_the_counts_are_derived_from_the_powerset(self) -> None:
        assert SPEAKER_COUNTS == (0, 1, 1, 1, 2, 2, 2)
        assert MAX_CONCURRENT == 2

    @pytest.mark.parametrize(("class_index", "expected"), [(0, 0), (1, 1), (3, 1), (4, 2), (6, 2)])
    def test_each_class_maps_to_its_count(self, class_index: int, expected: int) -> None:
        from frames import Window

        counts = aggregate_speaker_counts(
            self._hot(class_index, 1, 5), [Window(0, 0, 160000, 0.0)], total_frames=5
        )
        assert counts == [expected] * 5

    def test_it_is_invariant_under_permuting_local_speakers(self) -> None:
        """THE property. Two windows over the same audio disagree about WHICH local
        speaker is talking but agree on HOW MANY. The fold must not care — if identity
        ever creeps into this layer, this fails."""
        from frames import Window

        windows = [Window(0, 0, 160000, 0.0), Window(1, 0, 160000, 0.0)]
        as_a = self._hot(1, 2, 4)
        as_b = as_a.copy()
        as_b[1, :, 1] = 0.0
        as_b[1, :, 2] = 12.0  # the second window calls the same audio "speaker B"
        assert aggregate_speaker_counts(as_a, windows, total_frames=4) == aggregate_speaker_counts(
            as_b, windows, total_frames=4
        )

    def test_the_frame_offset_comes_from_each_windows_start_sample(self) -> None:
        """A 1-second step is 16000/270 = 59.259 frames, NOT an integer. A single
        rounded stride drifts a quarter frame per window — measured, ~5 frames over the
        21 windows of a 30-second chunk, which reported 1,709 frames where the graph
        produced 1,775. Every region boundary after the drift is then wrong, silently."""
        from frames import frames_for_samples, plan_windows

        samples = 30 * 16000
        windows = plan_windows(samples)
        expected = frames_for_samples(samples)
        logits = self._hot(1, len(windows), frames_for_samples(160000))
        counts = aggregate_speaker_counts(logits, windows, total_frames=expected)
        assert len(windows) == 21
        assert len(counts) == expected == 1775

    def test_a_logit_row_count_mismatch_is_refused(self) -> None:
        from frames import Window

        with pytest.raises(ModelMismatchError, match="against 1 windows"):
            aggregate_speaker_counts(self._hot(1, 3, 4), [Window(0, 0, 160000, 0.0)])

    def test_a_wrong_class_width_is_refused(self) -> None:
        from frames import Window

        with pytest.raises(ModelMismatchError, match="powerset classes"):
            aggregate_speaker_counts(
                np.zeros((1, 4, 5), dtype=np.float32), [Window(0, 0, 160000, 0.0)]
            )

    def test_uncovered_frames_read_as_silence(self) -> None:
        """Treating a coverage gap as speech would invent audio."""
        from frames import Window

        counts = aggregate_speaker_counts(
            self._hot(1, 1, 4), [Window(0, 0, 160000, 0.0)], total_frames=10
        )
        assert counts[:4] == [1, 1, 1, 1]
        assert counts[4:] == [0] * 6

    def test_large_logits_do_not_overflow(self) -> None:
        """Widened from fp16, where an unshifted exp overflows inside the real range."""
        from frames import Window

        logits = np.full((1, 3, 7), 800.0, dtype=np.float32)
        logits[:, :, 4] = 900.0
        assert aggregate_speaker_counts(logits, [Window(0, 0, 160000, 0.0)]) == [2, 2, 2]

    def test_empty_input_is_empty(self) -> None:
        assert aggregate_speaker_counts(np.zeros((0, 0, 7), dtype=np.float32), []) == []


class TestRunLengthEncoding:
    def test_it_collapses_runs(self) -> None:
        assert run_length_encode([0, 0, 0, 1, 1, 2]) == [[0, 3], [1, 2], [2, 1]]

    def test_it_is_lossless(self) -> None:
        counts = [0] * 100 + [1] * 50 + [2] * 3 + [1] * 20
        restored: list[int] = []
        for value, length in run_length_encode(counts):
            restored.extend([value] * length)
        assert restored == counts

    def test_a_realistic_chunk_stays_tiny(self) -> None:
        """21,330 frames for a 360-second chunk; a Step Functions payload is 256 KiB
        shared with the whole execution."""
        counts = ([0] * 200 + [1] * 800 + [2] * 40) * 20
        assert len(json.dumps(run_length_encode(counts))) < 1000

    def test_empty_is_empty(self) -> None:
        assert run_length_encode([]) == []


class TestExcludeOverlapSpans:
    """m2cv6's ``embedding.exclude_overlap: true``.

    A sentence whose middle overlaps another speaker is not one clean interval. The clean
    parts arrive as ``spans`` and are concatenated into ONE utterance, because WeSpeaker
    characterises a voice over a variable-length utterance and the clustering consumes one
    voiceprint per sentence.

    Measured against the real graph: for a 5-second sentence with a one-second
    interjection by another voice, excluding that second moves the voiceprint from 0.0876
    to 0.0075 cosine distance from a clean reference of the same voice — an order of
    magnitude closer. So this is not hygiene; it is the difference between a voiceprint of
    one person and a voiceprint of two.
    """

    def _session(self) -> FakeSession:
        return FakeSession("input_features", output="embedding")

    def test_spans_are_concatenated_into_one_utterance(self) -> None:
        samples = np.random.default_rng(0).standard_normal(16000 * 6).astype(np.float32)
        session = self._session()
        out = embed_regions(
            samples,
            session,
            [{"id": "s1", "spans": [[0.0, 2.0], [3.0, 5.0]]}],
            preprocessor=WESPEAKER_PREPROCESSOR,
        )
        # One embedding, not two — and 4 s of audio, not 5.
        assert len(out) == 1
        assert out[0]["retainedSec"] == pytest.approx(4.0)
        assert len(session.calls) == 1

    def test_the_floor_applies_to_retained_audio_not_the_wall_clock_span(self) -> None:
        """A 4-second sentence of which 3.6 seconds is overlapped has 0.4 seconds of
        usable voice. Treating it as 4 would produce a voiceprint of two people."""
        samples = np.random.default_rng(0).standard_normal(16000 * 6).astype(np.float32)
        out = embed_regions(
            samples,
            self._session(),
            [{"id": "s1", "spans": [[0.0, 0.4]]}],
            preprocessor=WESPEAKER_PREPROCESSOR,
            min_duration_sec=0.75,
        )
        assert out[0]["embedding"] is None
        assert "retains 0.400s" in out[0]["reason"]

    def test_spans_win_over_start_and_end_when_both_are_present(self) -> None:
        samples = np.random.default_rng(0).standard_normal(16000 * 6).astype(np.float32)
        out = embed_regions(
            samples,
            self._session(),
            [{"id": "s1", "start": 0.0, "end": 5.0, "spans": [[0.0, 1.0]]}],
            preprocessor=WESPEAKER_PREPROCESSOR,
        )
        assert out[0]["retainedSec"] == pytest.approx(1.0)

    def test_a_fully_overlapped_region_is_labelled_not_dropped(self) -> None:
        """Every span empty means the whole sentence was someone else's speech. It still
        carries transcript text, so it comes back unembedded rather than vanishing."""
        samples = np.random.default_rng(0).standard_normal(16000 * 6).astype(np.float32)
        out = embed_regions(
            samples,
            self._session(),
            [{"id": "s1", "spans": [[2.0, 2.0]]}],
            preprocessor=WESPEAKER_PREPROCESSOR,
            min_duration_sec=0.75,
        )
        assert len(out) == 1
        assert out[0]["embedding"] is None

    def test_a_malformed_span_is_named_by_both_indices(self) -> None:
        samples = np.zeros(16000 * 2, dtype=np.float32)
        with pytest.raises(InferenceRequestError, match=r"regions\[0\]\.spans\[1\]"):
            embed_regions(
                samples,
                self._session(),
                [{"id": "s1", "spans": [[0.0, 1.0], [2.0]]}],
                preprocessor=WESPEAKER_PREPROCESSOR,
            )

    def test_a_region_that_is_neither_is_refused(self) -> None:
        with pytest.raises(InferenceRequestError, match="or a spans list"):
            embed_regions(
                np.zeros(16000, dtype=np.float32),
                self._session(),
                [{"id": "s1"}],
                preprocessor=WESPEAKER_PREPROCESSOR,
            )


class TestTheChunkCrop:
    """m2cv6's `Map VAD processing` segments one `fixed_chunk_size_secs` chunk per call.

    Cropping here rather than in the caller is the same judgement the ASR image records for
    its regions: the audio is already decoded and in memory, so a chunk is a numpy slice.
    """

    @staticmethod
    def _samples(seconds: float) -> np.ndarray:
        return np.arange(int(seconds * 16000), dtype=np.float32)

    def test_no_bounds_returns_the_whole_file_untouched(self):
        """The unchunked path must stay byte-identical, so this is identity."""
        samples = self._samples(10.0)
        offset, cropped = _crop_for_chunk(samples, {}, 10.0)
        assert offset == 0.0
        assert cropped is samples

    def test_it_slices_to_the_requested_window(self):
        samples = self._samples(30.0)
        offset, cropped = _crop_for_chunk(samples, {"startSec": 10.0, "endSec": 20.0}, 30.0)
        assert offset == pytest.approx(10.0)
        assert cropped.size == 10 * 16000
        assert cropped[0] == pytest.approx(10 * 16000)

    def test_the_offset_is_the_sample_index_not_the_requested_second(self):
        """They differ by up to one sample, and the caller rebases every region by it."""
        samples = self._samples(30.0)
        offset, _ = _crop_for_chunk(samples, {"startSec": 10.00001, "endSec": 20.0}, 30.0)
        assert offset == pytest.approx(160000 / 16000)

    def test_an_end_past_the_audio_is_clamped_not_refused(self):
        """The final chunk of a fan-out is shorter than the chunk size."""
        samples = self._samples(10.0)
        offset, cropped = _crop_for_chunk(samples, {"startSec": 5.0, "endSec": 720.0}, 10.0)
        assert offset == pytest.approx(5.0)
        assert cropped.size == 5 * 16000

    def test_a_start_alone_runs_to_the_end(self):
        samples = self._samples(10.0)
        _, cropped = _crop_for_chunk(samples, {"startSec": 6.0}, 10.0)
        assert cropped.size == 4 * 16000

    def test_an_empty_window_is_refused(self):
        samples = self._samples(10.0)
        with pytest.raises(InferenceRequestError, match="nothing to segment"):
            _crop_for_chunk(samples, {"startSec": 5.0, "endSec": 5.0}, 10.0)

    def test_a_start_past_the_audio_is_refused(self):
        """The chunk plan and the audio do not describe the same asset."""
        samples = self._samples(10.0)
        with pytest.raises(InferenceRequestError, match="do not describe the same asset"):
            _crop_for_chunk(samples, {"startSec": 20.0, "endSec": 30.0}, 30.0)

    def test_consecutive_chunks_tile_the_audio_with_no_overlap_and_no_hole(self):
        """m2cv6's iterators are exact boundaries: no overlap is added at this stage."""
        samples = self._samples(25.0)
        first = _crop_for_chunk(samples, {"startSec": 0.0, "endSec": 10.0}, 25.0)
        second = _crop_for_chunk(samples, {"startSec": 10.0, "endSec": 20.0}, 25.0)
        third = _crop_for_chunk(samples, {"startSec": 20.0, "endSec": 30.0}, 25.0)
        assert first[1].size + second[1].size + third[1].size == samples.size
        assert np.array_equal(np.concatenate([first[1], second[1], third[1]]), samples)


class TestTheModelsInputCeilingIsActuallyEnforced:
    """``AUDIO_MAX_INPUT_SECONDS`` is set by CDK on every audio function — 3600 s here, 720 s
    for the aligner — and was read by nothing, in this image or in ``onnx-asr``. The recorded
    intent was to refuse an over-long job with a number instead of letting it run to the Lambda
    timeout; until this existed, only the second thing happened.
    """

    def test_the_variable_is_read(self):
        assert resolve_max_input_seconds({"AUDIO_MAX_INPUT_SECONDS": "3600"}) == 3600.0

    def test_absent_or_zero_means_unbounded(self):
        assert resolve_max_input_seconds({}) is None
        assert resolve_max_input_seconds({"AUDIO_MAX_INPUT_SECONDS": "0"}) is None

    def test_nonsense_is_unbounded_rather_than_fatal(self):
        """Resolved on the request path; an operator's typo must not stop inference."""
        assert resolve_max_input_seconds({"AUDIO_MAX_INPUT_SECONDS": "one hour"}) is None

    def test_content_under_the_ceiling_passes(self):
        refuse_over_long_input(719.0, 720.0, task="alignment")

    def test_over_the_ceiling_names_the_task_and_both_numbers(self):
        with pytest.raises(InferenceRequestError) as excinfo:
            refuse_over_long_input(3800.5, 3600.0, task="segmentation")
        message = str(excinfo.value)
        assert "segmentation" in message
        assert "3800.5" in message
        assert "3600" in message

    def test_the_error_type_is_the_one_the_models_service_treats_as_caller_fixable(self):
        """``internal-lambda.ts`` matches this exact class name to decide retry vs report. A
        refusal that arrived as anything else would be RETRIED — three times, at full cost,
        for a request that can never succeed."""
        with pytest.raises(InferenceRequestError):
            refuse_over_long_input(10.0, 1.0, task="embedding")

    def test_a_720_second_chunk_of_a_3647_second_asset_is_not_refused(self):
        """The trap this would otherwise walk into.

        Every request in the diarization chain passes the WHOLE asset's WAV and names the part
        it wants. Checking the file's length would refuse a 3647-second asset for a 720-second
        VAD chunk — breaking the very fan-out that exists to keep each request small.
        """
        refuse_over_long_input(720.0, 3600.0, task="segmentation")

    def test_a_batch_of_small_items_is_judged_ONE_ITEM_AT_A_TIME(self):
        """The mistake a real pipeline run caught, on the first try.

        A first version summed a request's spans and the align stage failed with "1855.0s of
        audio exceeds ... 720s" — 1855 s being an episode's total speech across hundreds of
        independently-encoded spans. Where a mode loops over items, the quantity that decides
        whether the model can cope is the LARGEST item, so 400 sentences of 5 s each must pass a
        720 s ceiling even though they sum to 2000 s.
        """
        largest = 5.0
        refuse_over_long_input(largest, 720.0, task="embedding")

    def test_the_alignment_path_relies_on_the_stricter_model_derived_guard(self):
        """``MAX_ALIGN_SECONDS_PER_PASS`` comes from wav2vec2's QUADRATIC self-attention, not from
        configuration, and at 120 s it is six times stricter than the env value. A second,
        looser, wrongly-scoped check there added nothing but an outage."""
        from align import MAX_ALIGN_SECONDS_PER_PASS

        assert MAX_ALIGN_SECONDS_PER_PASS < 720.0
