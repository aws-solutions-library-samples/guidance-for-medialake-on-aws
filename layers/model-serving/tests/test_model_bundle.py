"""The serving-side bundle verifier agrees with the staging-side encoding."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "layers" / "model-serving" / "python"))
sys.path.insert(0, str(ROOT / "scripts" / "model_runtime"))

import model_bundle as mb  # noqa: E402
import stage_bundle as sb  # noqa: E402


def _stage(tmp: Path, files: dict[str, bytes]) -> str:
    entries = [(p, hashlib.sha256(d).hexdigest(), len(d)) for p, d in files.items()]
    for p, d in files.items():
        (tmp / p).parent.mkdir(parents=True, exist_ok=True)
        (tmp / p).write_bytes(d)
    raw = sb.canonical_bundle_manifest(entries)
    (tmp / "_bundle.json").write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_a_staged_bundle_verifies(tmp_path: Path) -> None:
    digest = _stage(tmp_path, {"model.bin": b"w", "tokenizer/vocab.json": b"{}"})
    assert sorted(mb.verify_bundle(tmp_path, digest)) == ["model.bin", "tokenizer/vocab.json"]
    assert mb.verify_from_env(tmp_path, {mb.BUNDLE_DIGEST_ENV: digest})


@pytest.mark.parametrize("tamper", ["file", "manifest", "missing", "digest"])
def test_any_mismatch_refuses(tmp_path: Path, tamper: str) -> None:
    digest = _stage(tmp_path, {"model.bin": b"weights"})
    if tamper == "file":
        (tmp_path / "model.bin").write_bytes(b"swapped")
    elif tamper == "manifest":
        (tmp_path / "_bundle.json").write_bytes(b'{"files":[],"version":1}')
    elif tamper == "missing":
        (tmp_path / "model.bin").unlink()
    else:
        digest = "0" * 64
    with pytest.raises(mb.BundleVerificationError):
        mb.verify_bundle(tmp_path, digest)


def test_no_digest_refuses_to_serve(tmp_path: Path) -> None:
    _stage(tmp_path, {"model.bin": b"w"})
    with pytest.raises(mb.BundleVerificationError, match="unset"):
        mb.verify_from_env(tmp_path, {})


def test_a_manifest_naming_a_traversing_path_refuses(tmp_path: Path) -> None:
    raw = b'{"files":[{"path":"../x","sha256":"' + b"a" * 64 + b'","size":1}],"version":1}'
    (tmp_path / "_bundle.json").write_bytes(raw)
    with pytest.raises(mb.BundleVerificationError):
        mb.verify_bundle(tmp_path, hashlib.sha256(raw).hexdigest())


class _S3:
    def __init__(self, objects: dict[tuple[str, str], bytes]) -> None:
        self.objects = objects

    def get_object(self, Bucket: str, Key: str):  # noqa: N803 - boto3 shape
        import io

        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}


def _remote(files: dict[str, bytes]) -> tuple[_S3, str, str]:
    entries = [(p, hashlib.sha256(d).hexdigest(), len(d)) for p, d in files.items()]
    raw = sb.canonical_bundle_manifest(entries)
    digest = hashlib.sha256(raw).hexdigest()
    key = f"models/i/1.0.0/bundles/sha256/{digest}/_bundle.json"
    return _S3({("art", key): raw}), f"s3://art/models/i/1.0.0/bundles/sha256/{digest}/", digest


def test_pins_come_from_the_verified_manifest() -> None:
    s3, root, digest = _remote({"model.onnx": b"g", "config.json": b"{}"})
    env = {mb.BUNDLE_URI_ENV: root, mb.BUNDLE_DIGEST_ENV: digest}
    pins = mb.pins_from_env(env, s3_client=s3)
    assert pins["model.onnx"] == {
        "s3Uri": root + "model.onnx",
        "sha256": hashlib.sha256(b"g").hexdigest(),
        "size": "1",
    }
    assert set(pins) == {"model.onnx", "config.json"}


@pytest.mark.parametrize("missing", [mb.BUNDLE_URI_ENV, mb.BUNDLE_DIGEST_ENV])
def test_pins_need_both_the_uri_and_the_digest(missing: str) -> None:
    s3, root, digest = _remote({"model.onnx": b"g"})
    env = {mb.BUNDLE_URI_ENV: root, mb.BUNDLE_DIGEST_ENV: digest}
    env.pop(missing)
    with pytest.raises(mb.BundleVerificationError, match="required"):
        mb.pins_from_env(env, s3_client=s3)


def test_a_manifest_that_is_not_the_digest_is_refused() -> None:
    s3, root, digest = _remote({"model.onnx": b"g"})
    env = {mb.BUNDLE_URI_ENV: root, mb.BUNDLE_DIGEST_ENV: digest}
    s3.objects = {k: v.replace(b'"size":1', b'"size":2') for k, v in s3.objects.items()}
    with pytest.raises(mb.BundleVerificationError, match="does not hash"):
        mb.pins_from_env(env, s3_client=s3)
