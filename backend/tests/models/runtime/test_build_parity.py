"""Bundle digest, image source hash and tag parity across the three copies (task 1.1a).

The canonical bundle manifest is computed by the staging script (CodeBuild, stdlib only)
and recomputed by the finalizer; the image source hash by the asset staging (synth), the
resolver's fallback and the image buildspec. A divergence would fail every build with a
digest mismatch, so each pair is pinned to the same bytes here (the design's rule for a
tested duplicate instead of a shared import).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from models.runtime.image_sources import ImageSourceIndex, tree_source_hash
from models.runtime.state import bundle as b
from models.runtime.workers.build_events import BuildRequest, build_run_id

from .paths import REPO_ROOT

MOSS_IMAGE = "extensions/images/moss-transcribe-diarize-serving/1.0.0"


def _load(name: str, path: Path) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script() -> ModuleType:
    return _load(
        "_stage_bundle_parity", REPO_ROOT / "scripts" / "model_runtime" / "stage_bundle.py"
    )


@pytest.fixture(scope="module")
def registry() -> ModuleType:
    return _load(
        "_image_registry_parity", REPO_ROOT / "layers" / "build_config" / "image_registry.py"
    )


ROWS = [
    ("transformer/diffusion_pytorch_model-00001-of-00002.safetensors", "a" * 64, 9_999_999_999),
    ("model_index.json", "b" * 64, 512),
    ("tokenizer/vocab.json", "c" * 64, 0),
    ("ünïcode/naïve.bin", "d" * 64, 7),
]


def test_canonical_manifest_bytes_are_identical(script) -> None:
    entries = [b.BundleEntry(*row) for row in ROWS]
    assert b.canonical_bundle_manifest(entries) == script.canonical_bundle_manifest(ROWS)
    assert b.bundle_digest(entries) == script.bundle_digest(ROWS)
    assert b.bundle_digest(reversed(entries)) == b.bundle_digest(entries)


@pytest.mark.parametrize(
    "path", ["", "/a", "a\\b", "a//b", ".", "a/./b", "a/../b", "x\ty", "_bundle.json"]
)
def test_both_copies_refuse_the_same_paths(script, path: str) -> None:
    with pytest.raises(b.BundlePathError):
        b.normalize_logical_path(path)
    with pytest.raises(script.StagingError):
        script.normalize_logical_path(path)


def test_checksum_and_composite_helpers_agree(script) -> None:
    assert b.checksum_b64("e" * 64) == script.checksum_b64("e" * 64)
    parts = [bytes([i]) * 32 for i in range(3)]
    assert b.composite_checksum(parts) == script.composite_checksum(parts)
    assert b.MULTIPART_THRESHOLD == script.MULTIPART_THRESHOLD


def test_keys_agree(script) -> None:
    iid, version, digest = "01J0000000000000000000000A", "1.0.0", "f" * 64
    assert b.bundle_root(iid, version, digest) == script.bundle_prefix(iid, version, digest)
    assert b.lease_key(iid, version, digest) == script.lease_key(iid, version, digest)
    assert b.staging_result_key("b" + "1" * 40) == script.result_key("b" + "1" * 40)
    # the lease is outside the loader-visible bundle root
    assert not b.lease_key(iid, version, digest).startswith(b.bundle_root(iid, version, digest))


def test_source_hash_agrees_with_the_image_buildspec(registry) -> None:
    root = REPO_ROOT / MOSS_IMAGE
    assert tree_source_hash(root) == registry.source_hash(root)
    assert ImageSourceIndex(repo_root=REPO_ROOT).source_hash(MOSS_IMAGE) == tree_source_hash(root)


def test_tag_agrees_with_the_image_buildspec(registry) -> None:
    digest = tree_source_hash(REPO_ROOT / MOSS_IMAGE)
    image_id, version = b.parse_image_ref(MOSS_IMAGE)
    tag = b.image_tag(image_id, version, "sagemaker-serving-v1", "amd64", digest)
    assert tag == registry.content_addressed_tag(
        image_id, version, "sagemaker-serving-v1", "amd64", digest
    )
    assert tag == f"moss-transcribe-diarize-serving-1.0.0-sagemaker-serving-v1-amd64-{digest[:12]}"
    entry = registry.single_image_entry(
        image_id, version, contract="sagemaker-serving-v1", arch="amd64", repo_root=REPO_ROOT
    )
    # The image COPYs layers/model-serving/python/model_bundle.py, so the buildspec hashes
    # that file into the effective source hash (as the synth-time index does) and the tag
    # carries that hash rather than the bare version-directory hash.
    effective = entry["source_hash"]
    assert "layers/model-serving/python/model_bundle.py" in entry["copy_sources"]
    assert effective != digest
    assert entry["tag"] == b.image_tag(
        image_id, version, "sagemaker-serving-v1", "amd64", effective
    )
    assert entry["platform"] == "linux/amd64"


def test_single_image_mode_refuses_the_wrong_architecture(registry) -> None:
    with pytest.raises(registry.DerivationError, match="is built for linux/amd64"):
        registry.single_image_entry(
            "moss-transcribe-diarize-serving",
            "1.0.0",
            contract="sagemaker-serving-v1",
            arch="arm64",
            repo_root=REPO_ROOT,
        )


def test_ci_full_build_mode_is_unchanged(registry) -> None:
    """``--emit`` (the pipeline-node image CI build) still lists every image."""
    doc = registry.emit_image_manifest(REPO_ROOT)
    assert any(i["image_id"] == "moss-transcribe-diarize-serving" for i in doc["images"])
    assert all("tag" not in i and "source_hash" not in i for i in doc["images"])


def test_build_role_names_fit_iam_and_the_pattern() -> None:
    run = build_run_id("install", "01J0000000000000000000000A", "1.0.0", "package", "k")
    name = b.build_role_name("medialake", "production", run)
    assert len(name) <= 64 and name.startswith("medialake-production-modelctl-build-")
    assert run == build_run_id("install", "01J0000000000000000000000A", "1.0.0", "package", "k")
    assert run != build_run_id("upgrade", "01J0000000000000000000000A", "1.0.0", "package", "k")
    BuildRequest(
        installationId="i",
        version="1.0.0",
        profile="package",
        imageKeys=["sagemaker-serving-v1#amd64"],
        runId=run,
        operation="install",
    )
