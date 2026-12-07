"""Request validation, graph-shape checks, and the fp16 export detail.

``onnxruntime`` and ``tokenizers`` are both absent from the test environment by design —
the first is a ~200 MB native dependency present only in the built image, the second is
installed by this image's Dockerfile. So the session and tokenizer here are fakes that
record what they were handed. That is the interesting assertion anyway: the dtype of the
mask, the windowing, and the refusals.

The mask's dtype is worth a test of its own. This export declares ``attention_mask`` as
``tensor(float16)`` — the obvious ``int64`` is rejected outright with
``Unexpected input data type. Actual: (tensor(int64)), expected: (tensor(float16))``,
which is a real error observed against the pinned graph. It is an EXPORT detail, not part
of the model, so it is read from the session rather than hardcoded.
"""

from __future__ import annotations

import json

import numpy as np
import pytest
from assets import AssetConfigError, bundle_from_env, graph_member, validate_bundle
from chunking import MAX_SEQUENCE_TOKENS
from handler import (
    MAX_TEXT_CHARS,
    InferenceRequestError,
    ModelMismatchError,
    infer_probabilities,
    segment_text,
)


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
    """Answers with the right output shape and records the tensors it was handed."""

    def __init__(
        self,
        *,
        mask_type: str = "tensor(float16)",
        ids_type: str = "tensor(int64)",
        output_shape_last: int = 1,
        names: tuple[str, ...] = ("input_ids", "attention_mask"),
    ) -> None:
        self._types = {"input_ids": ids_type, "attention_mask": mask_type}
        self._names = names
        self._last = output_shape_last
        self.calls: list[dict[str, np.ndarray]] = []

    def get_inputs(self):
        return [
            type("I", (), {"name": n, "type": self._types.get(n, "tensor(int64)")})()
            for n in self._names
        ]

    def run(self, _outputs, feed):
        self.calls.append(dict(feed))
        length = feed["input_ids"].shape[1]
        # Logits, not probabilities: the handler applies the sigmoid.
        return [np.zeros((1, length, self._last), dtype=np.float16)]


class FakeEncoding:
    def __init__(self, ids, offsets):
        self.ids = ids
        self.offsets = offsets


class FakeTokenizer:
    """Whitespace tokeniser with real char offsets, enough to exercise assembly."""

    def encode(self, text: str) -> FakeEncoding:
        ids = [0]
        offsets = [(0, 0)]
        position = 0
        for word in text.split(" "):
            if word:
                start = text.index(word, position)
                offsets.append((start, start + len(word)))
                ids.append(len(ids) + 100)
                position = start + len(word)
        ids.append(2)
        offsets.append((0, 0))
        return FakeEncoding(ids, offsets)


class TestTheMaskDtypeComesFromTheGraph:
    def test_it_uses_float16_when_the_export_declares_it(self) -> None:
        """int64 here is rejected by the real graph with a type error naming the
        tensor rather than the mismatch."""
        session = FakeSession(mask_type="tensor(float16)")
        infer_probabilities(list(range(10)), session)
        assert session.calls[0]["attention_mask"].dtype == np.float16
        assert session.calls[0]["input_ids"].dtype == np.int64

    def test_it_follows_a_re_pin_to_int64(self) -> None:
        """The dtype is an export detail, so a future re-pin keeps working."""
        session = FakeSession(mask_type="tensor(int64)")
        infer_probabilities(list(range(10)), session)
        assert session.calls[0]["attention_mask"].dtype == np.int64

    def test_an_unsupported_dtype_is_named(self) -> None:
        session = FakeSession(mask_type="tensor(bfloat16)")
        with pytest.raises(ModelMismatchError, match="bfloat16"):
            infer_probabilities(list(range(10)), session)


class TestGraphShapeChecks:
    def test_a_graph_without_input_ids_is_refused(self) -> None:
        session = FakeSession(names=("pixel_values", "attention_mask"))
        with pytest.raises(ModelMismatchError, match="no 'input_ids' input"):
            infer_probabilities(list(range(10)), session)

    def test_a_graph_without_attention_mask_is_refused(self) -> None:
        session = FakeSession(names=("input_ids",))
        with pytest.raises(ModelMismatchError, match="no 'attention_mask' input"):
            infer_probabilities(list(range(10)), session)

    def test_a_multi_label_head_is_refused(self) -> None:
        """SaT has ONE label. A wider head means a different model, and taking column 0
        of it would silently answer with some other class's probability."""
        session = FakeSession(output_shape_last=7)
        with pytest.raises(ModelMismatchError, match=r"\[1, 10, 7\]"):
            infer_probabilities(list(range(10)), session)


class TestWindowingReachesTheGraph:
    def test_a_short_sequence_is_one_call(self) -> None:
        session = FakeSession()
        probabilities = infer_probabilities(list(range(100)), session)
        assert len(session.calls) == 1
        assert len(probabilities) == 100

    def test_a_long_sequence_is_windowed_and_stitched_back_to_length(self) -> None:
        session = FakeSession()
        probabilities = infer_probabilities(list(range(662)), session)
        assert [c["input_ids"].shape[1] for c in session.calls] == [
            MAX_SEQUENCE_TOKENS,
            MAX_SEQUENCE_TOKENS,
        ]
        assert len(probabilities) == 662

    def test_no_call_exceeds_the_graphs_limit(self) -> None:
        session = FakeSession()
        infer_probabilities(list(range(5000)), session)
        assert all(c["input_ids"].shape[1] <= MAX_SEQUENCE_TOKENS for c in session.calls)

    def test_logits_are_passed_through_a_sigmoid(self) -> None:
        """The graph emits logits; zeros must become 0.5, not 0.0."""
        probabilities = infer_probabilities(list(range(4)), FakeSession())
        assert all(p == pytest.approx(0.5) for p in probabilities)

    def test_an_empty_sequence_never_calls_the_model(self) -> None:
        session = FakeSession()
        assert infer_probabilities([], session) == []
        assert session.calls == []


class TestSegmentText:
    def test_it_returns_char_spans_over_the_input(self) -> None:
        spans = segment_text("alpha beta gamma", FakeTokenizer(), FakeSession())
        # Every logit is 0 → sigmoid 0.5 → above the 0.025 default, so every token cuts.
        assert [s.text for s in spans] == ["alpha", "beta", "gamma"]
        assert [(s.start, s.end) for s in spans] == [(0, 5), (6, 10), (11, 16)]

    def test_a_high_threshold_yields_one_sentence(self) -> None:
        spans = segment_text("alpha beta gamma", FakeTokenizer(), FakeSession(), threshold=0.9)
        assert [s.text for s in spans] == ["alpha beta gamma"]


class TestBundleValidation:
    def _bundle(self, *members: str) -> dict:
        return {m: {"s3Uri": f"s3://b/{m}", "sha256": "0" * 64} for m in members}

    def test_a_well_formed_bundle_resolves_its_graph(self) -> None:
        env = self._bundle("model_optimized.onnx", "tokenizer.json", "config.json")
        assert graph_member(validate_bundle(env)) == "model_optimized.onnx"

    def test_a_missing_tokenizer_fails_the_load(self) -> None:
        """A wrong or absent vocabulary puts sentence boundaries in the wrong places
        with no error at all."""
        env = self._bundle("model.onnx")
        with pytest.raises(AssetConfigError, match="tokenizer.json is required"):
            validate_bundle(env)

    def test_two_graphs_are_refused(self) -> None:
        env = self._bundle("a.onnx", "b.onnx", "tokenizer.json")
        with pytest.raises(AssetConfigError, match="exactly one .onnx"):
            validate_bundle(env)

    def test_an_unset_bundle_is_refused_as_unverifiable(self) -> None:
        with pytest.raises(AssetConfigError, match="cannot be verified"):
            bundle_from_env({})

    def test_the_pins_come_from_the_verified_manifest(self) -> None:
        env, s3 = _remote_bundle({"model_optimized.onnx": b"g", "tokenizer.json": b"{}"})
        assert graph_member(bundle_from_env(env, s3_client=s3)) == "model_optimized.onnx"


class TestRequestValidation:
    def test_the_text_cap_is_stated(self) -> None:
        """Windowing megabytes of text 512 tokens at a time would time out rather than
        answer, so the cap names the remedy: segment per chunk, not per asset."""
        assert MAX_TEXT_CHARS == 1_000_000

    def test_a_threshold_outside_the_unit_interval_is_refused(self) -> None:
        from handler import handler

        for bad in (0.0, 1.0, -0.1, 2.0):
            with pytest.raises(InferenceRequestError, match="threshold must be in"):
                handler({"text": "hello world", "threshold": bad})

    @pytest.mark.parametrize("bad", ["", "   ", None, 42, [], {}])
    def test_empty_or_non_string_text_is_refused(self, bad) -> None:
        from handler import handler

        with pytest.raises(InferenceRequestError, match="non-empty string"):
            handler({"text": bad})

    def test_text_over_the_cap_is_refused(self) -> None:
        from handler import handler

        with pytest.raises(InferenceRequestError, match="over the"):
            handler({"text": "x" * (MAX_TEXT_CHARS + 1)})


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
