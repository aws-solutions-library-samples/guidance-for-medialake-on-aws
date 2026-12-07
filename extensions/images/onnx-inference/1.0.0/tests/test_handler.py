"""Tests for the ONNX inference handler.

Neither ``onnxruntime`` nor a real S3 object exists where these run, so the handler is
written with the decisions in pure functions and the ONNX/boto3 calls at a thin edge.
What is covered here is everything that can produce a WRONG ANSWER rather than an
error: digest verification, shape parsing, batch validation, and the dimension check
against the registry. Those matter more than the plumbing because inference on a
mismatched model succeeds — it returns the right number of numbers, and they are simply
wrong.

Not covered, and only observable in the built image: that onnxruntime loads on ARM64,
that a session runs, and that ``embeddings.tolist()`` shapes as expected. The
Dockerfile's build-time import check covers the first; the acceptance
comparison against committed reference vectors covers the rest.

"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

_MODULE_PATH = Path(__file__).resolve().parents[1] / "src" / "handler.py"
_spec = importlib.util.spec_from_file_location("onnx_inference_handler", _MODULE_PATH)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
sys.modules["onnx_inference_handler"] = mod
_spec.loader.exec_module(mod)


def _env(**overrides: str) -> dict[str, str]:
    env = {
        mod.ENV_MODEL_ID: "dinov2-vits14-reg-cls",
        mod.ENV_MODEL_S3_URI: "s3://content/models/onnx/dinov2-vits14-reg-cls/1.0.0/model.onnx",
        mod.ENV_MODEL_SHA256: "a" * 64,
        mod.ENV_INPUT_NAME: "pixel_values",
        mod.ENV_OUTPUT_NAME: "cls_embedding",
        mod.ENV_INPUT_SHAPE: "-1,3,224,224",
        mod.ENV_OUTPUT_DIM: "384",
    }
    env.update(overrides)
    return env


class TestParsingTheModelUri:
    def test_a_normal_uri_splits_into_bucket_and_key(self) -> None:
        assert mod.parse_s3_uri("s3://bucket/models/onnx/x/1.0.0/model.onnx") == (
            "bucket",
            "models/onnx/x/1.0.0/model.onnx",
        )

    def test_a_bucket_only_uri_is_refused(self) -> None:
        """Otherwise it becomes a GetObject with an empty key, and the error names
        neither the model nor the parameter it came from."""
        with pytest.raises(mod.InferenceRequestError, match="bucket and a key"):
            mod.parse_s3_uri("s3://bucket")

    def test_a_non_s3_uri_is_refused(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="s3:// URI"):
            mod.parse_s3_uri("https://example.invalid/model.onnx")


class TestDigestVerification:
    """The second check — on the copy that actually gets loaded."""

    def test_a_matching_digest_passes(self, tmp_path: Path) -> None:
        path = tmp_path / "model.onnx"
        path.write_bytes(b"weights")
        mod.verify_digest(path, hashlib.sha256(b"weights").hexdigest())

    def test_a_mismatched_digest_raises_an_integrity_error(self, tmp_path: Path) -> None:
        path = tmp_path / "model.onnx"
        path.write_bytes(b"weights")
        with pytest.raises(mod.ModelIntegrityError):
            mod.verify_digest(path, "b" * 64)

    def test_the_error_names_both_digests(self, tmp_path: Path) -> None:
        """'integrity check failed' alone makes the next question — which one is
        wrong — unanswerable from the log."""
        path = tmp_path / "model.onnx"
        path.write_bytes(b"weights")
        expected = "b" * 64
        with pytest.raises(mod.ModelIntegrityError) as exc:
            mod.verify_digest(path, expected)
        message = str(exc.value)
        assert expected in message
        assert hashlib.sha256(b"weights").hexdigest() in message

    def test_the_error_says_to_republish_rather_than_repin(self, tmp_path: Path) -> None:
        """The tempting fix is to update the pin to whatever arrived, which throws
        away the only evidence that something changed."""
        path = tmp_path / "model.onnx"
        path.write_bytes(b"x")
        with pytest.raises(mod.ModelIntegrityError, match="Re-publish"):
            mod.verify_digest(path, "c" * 64)

    def test_a_large_file_is_hashed_in_chunks(self, tmp_path: Path) -> None:
        """The model must not be in memory twice on a function whose memory is also
        what determines its CPU entitlement."""
        path = tmp_path / "big.onnx"
        payload = b"z" * (3 * 1024 * 1024)
        path.write_bytes(payload)
        assert mod.sha256_file(path, chunk_size=1024) == hashlib.sha256(payload).hexdigest()


class TestParsingThePublishedShape:
    def test_minus_one_becomes_a_dynamic_axis(self) -> None:
        assert mod.parse_input_shape("-1,3,224,224") == (None, 3, 224, 224)

    def test_a_fully_static_shape_parses(self) -> None:
        assert mod.parse_input_shape("1,3,224,224") == (1, 3, 224, 224)

    def test_whitespace_is_tolerated(self) -> None:
        assert mod.parse_input_shape(" -1 , 3 , 224 , 224 ") == (None, 3, 224, 224)

    def test_an_empty_shape_is_refused(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="empty"):
            mod.parse_input_shape("   ")

    def test_a_non_integer_dimension_is_refused(self) -> None:
        """A misparse here binds without error and produces garbage."""
        with pytest.raises(mod.InferenceRequestError, match="must be integers"):
            mod.parse_input_shape("-1,3,224,two-twenty-four")

    def test_zero_is_refused_but_minus_one_is_not(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="positive or -1"):
            mod.parse_input_shape("-1,3,0,224")

    def test_the_dynamic_sentinel_matches_the_publish_side(self) -> None:
        assert mod.DYNAMIC_DIM == -1


class TestReferenceValidation:
    """The request carries S3 references, not tensors.

    The handler used to accept preprocessed tensors under `items` — a contract no
    caller spoke, so every live call failed on the first field with
    `422 INVALID_EMBED_REQUEST`. The route sends `references`, and the design puts the
    frame read on this function's own role, so validating the references here is
    validating the actual input.
    """

    def test_a_list_of_s3_uris_passes(self) -> None:
        refs = ["s3://b/frames/a.jpg", "s3://b/frames/b.jpg"]
        assert mod.validate_references(refs) == refs

    def test_a_non_list_is_refused(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="'references' list"):
            mod.validate_references("s3://b/k.jpg")

    def test_an_empty_list_is_refused(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="nothing to embed"):
            mod.validate_references([])

    def test_over_the_cap_is_refused(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="over the 256 cap"):
            mod.validate_references(["s3://b/k.jpg"] * 257)

    def test_the_cap_is_256(self) -> None:
        """Matches the Models Service cap so a caller cannot discover a different
        limit depending on which side rejects first."""
        assert mod.MAX_BATCH_ITEMS == 256

    def test_a_non_s3_uri_is_refused_with_its_index(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="reference 1 must be an s3"):
            mod.validate_references(["s3://b/a.jpg", "https://example.com/b.jpg"])

    def test_a_bucket_only_uri_is_refused(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="bucket and a key"):
            mod.validate_references(["s3://bucket-only"])

    def test_a_non_string_entry_is_refused_with_its_index(self) -> None:
        with pytest.raises(mod.InferenceRequestError, match="reference 1 is int"):
            mod.validate_references(["s3://b/a.jpg", 7])

    def test_the_index_in_the_message_is_the_callers_index(self) -> None:
        """The route maps embeddings back to input.items by position, so 'frame 137'
        is the only useful way to name the bad one in a 256-frame window."""
        with pytest.raises(mod.InferenceRequestError, match="reference 2"):
            mod.validate_references(["s3://b/a.jpg", "s3://b/b.jpg", "nope"])


class TestGeometryResolution:
    def test_the_default_is_the_calibrated_geometry(self) -> None:
        assert mod.resolve_geometry(None) == "letterbox"
        assert mod.resolve_geometry("") == "letterbox"

    def test_every_reference_geometry_is_accepted(self) -> None:
        for geometry in ("letterbox", "squeeze", "crop"):
            assert mod.resolve_geometry(geometry) == geometry

    def test_an_unknown_geometry_is_refused_rather_than_defaulted(self) -> None:
        """Substituting `letterbox` for a typo would return embeddings in a geometry
        the caller did not ask for, and every threshold downstream was measured on
        one specific geometry."""
        with pytest.raises(mod.InferenceRequestError, match="unknown geometry"):
            mod.resolve_geometry("letterboxed")

    def test_the_error_says_which_one_is_calibrated(self) -> None:
        with pytest.raises(mod.InferenceRequestError) as excinfo:
            mod.resolve_geometry("bilinear")
        assert "letterbox" in str(excinfo.value)
        assert "calibrated" in str(excinfo.value)


class TestReadingTheModelConfigFromTheEnvironment:
    def test_a_complete_environment_parses(self) -> None:
        config = mod.model_config(_env())
        assert config["model_id"] == "dinov2-vits14-reg-cls"
        assert config["input_name"] == "pixel_values"
        assert config["output_name"] == "cls_embedding"
        assert config["input_shape"] == (None, 3, 224, 224)
        assert config["output_dim"] == 384

    def test_every_missing_variable_is_reported_at_once(self) -> None:
        """One at a time turns a single wiring mistake into as many
        deploy-and-retry cycles as there are variables."""
        env = _env()
        del env[mod.ENV_INPUT_NAME]
        del env[mod.ENV_MODEL_SHA256]
        with pytest.raises(RuntimeError) as exc:
            mod.model_config(env)
        message = str(exc.value)
        assert mod.ENV_INPUT_NAME in message
        assert mod.ENV_MODEL_SHA256 in message

    def test_the_error_explains_which_component_writes_them(self) -> None:
        with pytest.raises(RuntimeError, match="lambda-container driver"):
            mod.model_config({})

    def test_an_empty_string_counts_as_missing(self) -> None:
        """CDK will happily set an env var to "" from an unresolved lookup, and an
        empty S3 URI fails much later and much less clearly."""
        with pytest.raises(RuntimeError, match=mod.ENV_MODEL_S3_URI):
            mod.model_config(_env(**{mod.ENV_MODEL_S3_URI: ""}))

    def test_the_output_dimension_is_optional(self) -> None:
        """It is a cross-check, not a requirement — a model published before the
        parameter existed must still be loadable."""
        env = _env()
        del env[mod.ENV_OUTPUT_DIM]
        assert mod.model_config(env)["output_dim"] is None


class TestTheModelIsDownloadedVerifiedAndCached:
    class _FakeS3:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload
            self.calls = 0

        def download_file(self, bucket: str, key: str, dest: str) -> None:
            self.calls += 1
            Path(dest).write_bytes(self.payload)

    @pytest.fixture(autouse=True)
    def _isolate_cache(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(mod, "MODEL_CACHE_DIR", str(tmp_path / "cache"))

    def test_a_verified_download_is_cached_and_not_repeated(self) -> None:
        payload = b"weights"
        config = mod.model_config(
            _env(**{mod.ENV_MODEL_SHA256: hashlib.sha256(payload).hexdigest()})
        )
        s3 = self._FakeS3(payload)
        first = mod.ensure_model(config, s3_client=s3)
        second = mod.ensure_model(config, s3_client=s3)
        assert first == second
        assert s3.calls == 1, "a cache hit must not re-download"

    def test_a_bad_download_is_deleted_rather_than_cached(self) -> None:
        """Without this, one truncated download poisons the sandbox for its whole
        lifetime — every later invocation finds a 'cached' model and skips both the
        download and the verification."""
        config = mod.model_config(_env(**{mod.ENV_MODEL_SHA256: "d" * 64}))
        s3 = self._FakeS3(b"corrupt")
        with pytest.raises(mod.ModelIntegrityError):
            mod.ensure_model(config, s3_client=s3)
        cache_dir = Path(mod.MODEL_CACHE_DIR) / config["model_id"]
        assert not (cache_dir / "model.onnx").exists()
        assert not (cache_dir / "model.onnx.partial").exists()

    def test_a_partial_download_is_never_mistaken_for_a_cached_model(self) -> None:
        """The staging name is what makes that true: verification happens before the
        rename, so only a verified file ever occupies the cache path."""
        payload = b"weights"
        config = mod.model_config(
            _env(**{mod.ENV_MODEL_SHA256: hashlib.sha256(payload).hexdigest()})
        )
        s3 = self._FakeS3(payload)
        path = Path(mod.ensure_model(config, s3_client=s3))
        assert path.name == "model.onnx"
        assert not path.with_suffix(".onnx.partial").exists()

    def test_a_failed_verification_can_be_retried_cleanly(self) -> None:
        """A poisoned cache would make the retry pointless, so this is the property
        that makes 'redeploy the artifact and retry' actually work."""
        good = b"weights"
        digest = hashlib.sha256(good).hexdigest()
        config = mod.model_config(_env(**{mod.ENV_MODEL_SHA256: digest}))
        with pytest.raises(mod.ModelIntegrityError):
            mod.ensure_model(config, s3_client=self._FakeS3(b"corrupt"))
        assert Path(mod.ensure_model(config, s3_client=self._FakeS3(good))).exists()


class TestTheHandlerContractIsTransportShaped:
    def test_a_caller_error_and_a_model_error_are_different_types(self) -> None:
        """They need opposite retry behaviour: a request error must not be retried,
        a download failure must. A transport that flattened both into '500' would
        make the difference unrecoverable."""
        assert issubclass(mod.InferenceRequestError, ValueError)
        assert issubclass(mod.ModelIntegrityError, RuntimeError)
        assert not issubclass(mod.ModelIntegrityError, mod.InferenceRequestError)

    def test_a_non_list_references_field_is_refused_before_any_model_loads(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            mod, "model_config_from_env", lambda *_a, **_k: mod.model_config(_env())
        )
        with pytest.raises(mod.InferenceRequestError, match="'references' list"):
            mod.handler({"references": "not-a-list"})

    def test_a_missing_references_field_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            mod, "model_config_from_env", lambda *_a, **_k: mod.model_config(_env())
        )
        with pytest.raises(mod.InferenceRequestError, match="'references' list"):
            mod.handler({})

    def test_configuration_is_read_before_the_request_is_examined(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A function with no model is broken regardless of the request, and saying
        so is more useful than complaining about the payload."""
        monkeypatch.delenv("MEDIALAKE_BUNDLE_URI", raising=False)
        with pytest.raises(RuntimeError, match="cannot be verified"):
            mod.handler({"references": "not-a-list"})


class TestNoModelIsBakedIn:
    def test_the_handler_names_no_model(self) -> None:
        """Adding a model must be one registry entry and one construct call.

        Checked against CODE lines only. Prose may name DINOv2 or 384 to explain why
        the constraint exists — the thing that would break the property is a literal
        the code branches on, not a sentence in a docstring.
        """
        source = _MODULE_PATH.read_text(encoding="utf-8")
        in_docstring = False
        offenders: list[str] = []
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.count('"""') == 1:
                in_docstring = not in_docstring
                continue
            if in_docstring or stripped.startswith("#") or not stripped:
                continue
            lowered = stripped.lower()
            if "dinov2" in lowered or "384" in stripped:
                offenders.append(stripped)
        assert not offenders, (
            f"model-specific literal(s) in code: {offenders}. Every model fact must "
            "arrive from the registry via SSM."
        )

    def test_onnxruntime_and_boto3_are_imported_lazily(self) -> None:
        """Which is what lets every test above run at all.

        `numpy` is deliberately NOT in this list any more. It was, while the handler
        only reshaped tensors a caller had already built. The handler now does the
        preprocessing itself (frames arrive as S3 references), so numpy and
        Pillow are needed on every single invocation: deferring them would buy nothing
        at runtime and would hide a hard dependency from anyone reading the imports.
        They are declared in `requirements-test.txt` at the versions the base image
        installs, because the preprocessing tests assert arithmetic and a different
        numpy is a different computation.

        `onnxruntime` and `boto3` stay lazy for the original reason: nothing in this
        file loads a session or calls S3, and the decisions worth testing are pure.
        """
        assert "onnxruntime" not in sys.modules
        source = _MODULE_PATH.read_text(encoding="utf-8")
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import boto3", "import onnxruntime", "import ort_init")):
                assert line.startswith("        ") or line.startswith("    "), (
                    f"{stripped!r} must be inside a function, not at module scope"
                )


class TestTheFullContractMatchesTheTransport:
    """The request and response shapes `internal-lambda.ts` actually speaks.

    This is the test whose absence let the feature ship broken. Both halves were
    internally consistent and tested — the handler took `items` of tensors and answered
    in snake_case, the transport sent `references` and read camelCase — and nothing
    compared them, so the first real call failed on the first field.

    `InternalEmbedRequest`  = {references: string[], geometry: string, modelVersion?}
    `InternalEmbedResponse` = {modelId, dim, count, embeddings, blackFrames?, modelVersion?}
    """

    class _FakeBody:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self) -> bytes:
            return self._data

    class _FakeS3:
        def __init__(self, frame: bytes) -> None:
            self.frame = frame
            self.requested: list[tuple[str, str]] = []

        def get_object(self, Bucket: str, Key: str):  # noqa: N803
            self.requested.append((Bucket, Key))
            return {"Body": TestTheFullContractMatchesTheTransport._FakeBody(self.frame)}

    class _FakeSession:
        """Returns a distinct row per frame so ordering is observable."""

        def __init__(self, dim: int = 384) -> None:
            self.dim = dim
            self.batch_sizes: list[int] = []

        def run(self, _outputs, feeds):
            import numpy as np

            batch = next(iter(feeds.values()))
            count = batch.shape[0]
            self.batch_sizes.append(count)
            rows = [
                np.full((self.dim,), float(len(self.batch_sizes) * 100 + i)) for i in range(count)
            ]
            return [np.stack(rows).astype(np.float32)]

    @staticmethod
    def _jpeg(width: int = 320, height: int = 180, colour=(90, 140, 40)) -> bytes:
        import io

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (width, height), colour).save(buffer, format="JPEG", quality=95)
        return buffer.getvalue()

    def _run(self, monkeypatch, references, *, frame=None, dim=384, geometry=None):
        monkeypatch.setattr(
            mod, "model_config_from_env", lambda *_a, **_k: mod.model_config(_env())
        )
        fake_s3 = self._FakeS3(frame if frame is not None else self._jpeg())
        session = self._FakeSession(dim)
        monkeypatch.setattr(
            mod,
            "fetch_frames",
            lambda refs, **_: [
                fake_s3.get_object(*mod.parse_frame_uri(ref, i))["Body"].read()
                for i, ref in enumerate(refs)
            ],
        )
        monkeypatch.setattr(mod, "get_session", lambda *_a, **_k: session)
        event = {"references": references}
        if geometry is not None:
            event["geometry"] = geometry
        return mod.handler(event), fake_s3, session

    def test_the_response_keys_are_camelCase(self, monkeypatch: pytest.MonkeyPatch) -> None:
        result, _, _ = self._run(monkeypatch, ["s3://b/frames/a.jpg"])
        assert set(result) == {
            "modelId",
            "dim",
            "count",
            "embeddings",
            "blackFrames",
            "modelVersion",
        }
        assert "model_id" not in result

    def test_it_returns_one_embedding_per_reference_in_order(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The route maps `embeddings[i]` to `input.items[i]`, so a reorder here
        attaches every embedding to the wrong frame with no error anywhere."""
        refs = [f"s3://b/frames/{i:06d}.jpg" for i in range(5)]
        result, fake_s3, _ = self._run(monkeypatch, refs)
        assert result["count"] == 5
        assert len(result["embeddings"]) == 5
        assert [key for _, key in fake_s3.requested] == [f"frames/{i:06d}.jpg" for i in range(5)]
        first_values = [row[0] for row in result["embeddings"]]
        assert first_values == sorted(first_values), "embeddings came back reordered"

    def test_the_dimension_is_reported_and_checked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        result, _, _ = self._run(monkeypatch, ["s3://b/frames/a.jpg"])
        assert result["dim"] == 384
        assert len(result["embeddings"][0]) == 384

    def test_a_dimension_disagreement_is_an_integrity_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Storing vectors of the wrong width corrupts an index in a way no read
        detects, so this must not be a warning."""
        with pytest.raises(mod.ModelIntegrityError, match="dimensional embeddings"):
            self._run(monkeypatch, ["s3://b/frames/a.jpg"], dim=128)

    def test_black_frames_are_named_by_reference_not_index(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ids rather than indices, so the list survives the artifact spill
        where positional indices would be meaningless."""
        black = self._jpeg(colour=(0, 0, 0))
        result, _, _ = self._run(
            monkeypatch, ["s3://b/frames/a.jpg", "s3://b/frames/b.jpg"], frame=black
        )
        assert result["blackFrames"] == ["s3://b/frames/a.jpg", "s3://b/frames/b.jpg"]

    def test_a_content_frame_is_not_reported_black(self, monkeypatch: pytest.MonkeyPatch) -> None:
        result, _, _ = self._run(monkeypatch, ["s3://b/frames/a.jpg"])
        assert result["blackFrames"] == []

    def test_the_requested_model_version_is_echoed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The route answers MODEL_VERSION_MISMATCH on a disagreement, which it can
        only do if the version comes back."""
        monkeypatch.setattr(
            mod, "model_config_from_env", lambda *_a, **_k: mod.model_config(_env())
        )
        monkeypatch.setattr(mod, "fetch_frames", lambda refs, **_: [self._jpeg()])
        monkeypatch.setattr(mod, "get_session", lambda *_a, **_k: self._FakeSession())
        result = mod.handler({"references": ["s3://b/frames/a.jpg"], "modelVersion": "1.0.0"})
        assert result["modelVersion"] == "1.0.0"

    def test_a_large_request_is_split_into_sub_batches(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """256 frames in one float32 tensor is ~154 MB before activations."""
        refs = [f"s3://b/frames/{i:06d}.jpg" for i in range(35)]
        result, _, session = self._run(monkeypatch, refs)
        assert session.batch_sizes == [16, 16, 3]
        assert len(result["embeddings"]) == 35

    def test_the_default_geometry_is_used_when_absent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        result, _, _ = self._run(monkeypatch, ["s3://b/frames/a.jpg"], geometry=None)
        assert result["count"] == 1

    def test_an_unknown_geometry_fails_before_any_frame_is_fetched(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            mod, "model_config_from_env", lambda *_a, **_k: mod.model_config(_env())
        )
        fetched: list[str] = []
        monkeypatch.setattr(mod, "fetch_frames", lambda refs, **_: fetched.extend(refs) or [])
        with pytest.raises(mod.InferenceRequestError, match="unknown geometry"):
            mod.handler({"references": ["s3://b/a.jpg"], "geometry": "nearest"})
        assert fetched == [], "a bad request must not cost an S3 read"


class TestTheConfigComesFromTheVerifiedBundleAndTheContract:
    """The graph pin is read from the manifest that hashes to the digest."""

    @staticmethod
    def _remote(files: dict[str, bytes]):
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
            def get_object(self, Bucket: str, Key: str):  # noqa: N803
                assert (Bucket, Key) == ("art", prefix + "_bundle.json")
                return {"Body": io.BytesIO(raw)}

        env = {
            "MEDIALAKE_BUNDLE_URI": f"s3://art/{prefix}",
            "MEDIALAKE_BUNDLE_DIGEST": digest,
            "AUDIO_MODEL_ID": "dinov2-vits14-reg-cls",
            "MEDIALAKE_MODEL_CONTRACT": (
                '{"input_name":"pixel_values","input_shape":[null,3,224,224],'
                '"output_dim":384,"output_name":"cls_embedding"}'
            ),
        }
        return env, _S3()

    def test_the_graph_pin_and_contract_resolve(self) -> None:
        env, s3 = self._remote({"model.onnx": b"graph"})
        config = mod.model_config_from_env(env, s3_client=s3)
        assert config["s3_uri"] == env["MEDIALAKE_BUNDLE_URI"] + "model.onnx"
        assert config["sha256"] == hashlib.sha256(b"graph").hexdigest()
        assert config["input_shape"] == (None, 3, 224, 224)
        assert (config["model_id"], config["output_dim"]) == ("dinov2-vits14-reg-cls", 384)

    def test_a_tampered_manifest_is_refused(self) -> None:
        env, s3 = self._remote({"model.onnx": b"graph"})
        env["MEDIALAKE_BUNDLE_DIGEST"] = "0" * 64
        with pytest.raises(RuntimeError, match="cannot be verified"):
            mod.model_config_from_env(env, s3_client=s3)

    def test_two_graphs_or_no_contract_are_refused(self) -> None:
        env, s3 = self._remote({"a.onnx": b"1", "b.onnx": b"2"})
        with pytest.raises(RuntimeError, match="exactly one .onnx"):
            mod.model_config_from_env(env, s3_client=s3)
        env, s3 = self._remote({"model.onnx": b"graph"})
        del env["MEDIALAKE_MODEL_CONTRACT"]
        with pytest.raises(RuntimeError, match="embedding contract"):
            mod.model_config_from_env(env, s3_client=s3)
