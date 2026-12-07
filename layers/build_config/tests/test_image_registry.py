"""The shared-image build set is derived from per-version manifests (images).

Extended to ``extensions/images``
when main's ``image-manifest.json`` registry was brought under the contract.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BUILD_CONFIG = Path(__file__).resolve().parents[1]
REPO_ROOT = BUILD_CONFIG.parents[1]
if str(BUILD_CONFIG) not in sys.path:
    sys.path.insert(0, str(BUILD_CONFIG))

from image_registry import (  # noqa: E402
    DEFAULT_PLATFORM,
    DerivationError,
    derive_image_entries,
    emit_image_manifest,
    parse_image_manifest,
)

IMAGES = REPO_ROOT / "extensions" / "images"


def _write_image(
    root: Path,
    directory: str,
    version: str = "1.0.0",
    *,
    build: dict | None = None,
    dockerfile: bool = True,
    **overrides,
) -> Path:
    """An image at ``extensions/images/<directory>/<version>``; the manifest declares
    ``image_id == directory`` unless ``overrides`` says otherwise."""
    image_id = directory
    version_dir = root / "extensions" / "images" / directory / version
    version_dir.mkdir(parents=True, exist_ok=True)
    if dockerfile:
        (version_dir / "Dockerfile").write_text("FROM scratch\n")
    doc = {
        "image_id": image_id,
        "version": version,
        "name": image_id,
        "description": f"{image_id} for tests",
        "runtime": "python3.13",
        "build": {} if build is None else build,
    }
    doc.update(overrides)
    (version_dir / "image-manifest.json").write_text(json.dumps(doc))
    return version_dir


class TestShippedTree:
    def test_every_version_directory_derives(self) -> None:
        dirs = {
            (p.parent.parent.name, p.parent.name) for p in IMAGES.glob("*/*/image-manifest.json")
        }
        derived_sources = {(e.source_image_id, e.version) for e in derive_image_entries(REPO_ROOT)}
        assert dirs == derived_sources

    def test_bases_come_before_dependents(self) -> None:
        seen: set[str] = set()
        for e in derive_image_entries(REPO_ROOT):
            if e.base_image:
                assert e.base_image in seen, f"{e.image_id} listed before its base {e.base_image}"
            seen.add(f"{e.image_id}@{e.version}")

    def test_emit_has_the_legacy_document_shape(self) -> None:
        doc = emit_image_manifest(REPO_ROOT)
        assert set(doc) == {"images"}
        for entry in doc["images"]:
            assert {
                "image_id",
                "version",
                "runtime",
                "platform",
                "dockerfile",
                "source_path",
            } <= set(entry)
            assert (REPO_ROOT / entry["source_path"] / entry["dockerfile"]).is_file()
            assert not Path(entry["source_path"]).is_absolute()

    def test_the_amd64_stub_is_a_variant_not_a_copy(self) -> None:
        """One source tree, two platforms, two identities, declared once (no duplication)."""
        entries = derive_image_entries(REPO_ROOT)
        arms = {e.version: e for e in entries if e.image_id == "audio-stub-serving"}
        x86s = {e.version: e for e in entries if e.image_id == "audio-stub-serving-x86"}
        assert set(arms) == set(x86s) and arms
        for version, arm in arms.items():
            x86 = x86s[version]
            assert (
                arm.source_path
                == x86.source_path
                == f"extensions/images/audio-stub-serving/{version}"
            )
            assert (arm.platform, x86.platform) == ("linux/arm64", "linux/amd64")
            assert x86.source_image_id == "audio-stub-serving"
        assert not (IMAGES / "audio-stub-serving-x86").exists()


class TestParsing:
    def test_platform_defaults_to_arm64(self) -> None:
        m = parse_image_manifest(
            {
                "image_id": "a",
                "version": "1.0.0",
                "name": "A",
                "description": "d",
                "runtime": "python3.13",
                "build": {},
            }
        )
        assert m.platform == DEFAULT_PLATFORM and m.dockerfile == "Dockerfile"

    @pytest.mark.parametrize(
        ("bad", "match"),
        [
            ({"extra": 1}, "unknown key"),
            ({"build": {"nope": 1}}, "unknown build key"),
            ({"build": {"platform": "linux/386"}}, "not in"),
            ({"build": {"dockerfile": "docker/Dockerfile"}}, "bare filename"),
            ({"build": {"base_image": "onnx-runtime-base"}}, "<image_id>@<version>"),
            ({"build": {"variants": [{"platform": "linux/amd64"}]}}, "exactly"),
            (
                {"build": {"variants": [{"platform": "linux/arm64", "image_id": "a-x"}]}},
                "declared twice",
            ),
            (
                {"build": {"variants": [{"platform": "linux/amd64", "image_id": "a"}]}},
                "distinct",
            ),
            ({"description": ""}, "non-empty"),
        ],
    )
    def test_strict_parse_refuses(self, bad: dict, match: str) -> None:
        doc = {
            "image_id": "a",
            "version": "1.0.0",
            "name": "A",
            "description": "d",
            "runtime": "python3.13",
            "build": {},
        }
        doc.update(bad)
        with pytest.raises(DerivationError, match=match):
            parse_image_manifest(doc)


class TestDerivationRules:
    def test_directory_and_manifest_identity_agree(self, tmp_path: Path) -> None:
        _write_image(tmp_path, "a", image_id="b")
        with pytest.raises(DerivationError, match="G5"):
            derive_image_entries(tmp_path)

    def test_missing_dockerfile_is_an_error(self, tmp_path: Path) -> None:
        _write_image(tmp_path, "a", dockerfile=False)
        with pytest.raises(DerivationError, match="not found"):
            derive_image_entries(tmp_path)

    def test_variants_become_their_own_builds(self, tmp_path: Path) -> None:
        _write_image(
            tmp_path,
            "stub",
            build={"variants": [{"platform": "linux/amd64", "image_id": "stub-x86"}]},
        )
        entries = derive_image_entries(tmp_path)
        assert [(e.image_id, e.platform) for e in entries] == [
            ("stub", "linux/arm64"),
            ("stub-x86", "linux/amd64"),
        ]
        assert entries[0].source_path == entries[1].source_path

    def test_a_variant_id_may_not_collide_with_an_artifact(self, tmp_path: Path) -> None:
        _write_image(tmp_path, "stub-x86", build={"platform": "linux/amd64"})
        _write_image(
            tmp_path,
            "stub",
            build={"variants": [{"platform": "linux/amd64", "image_id": "stub-x86"}]},
        )
        with pytest.raises(DerivationError, match="declared twice"):
            derive_image_entries(tmp_path)

    def test_bases_are_ordered_first_regardless_of_path_order(self, tmp_path: Path) -> None:
        # "aaa" sorts before "zzz-base" by path; the derivation must still put the base first.
        _write_image(tmp_path, "aaa", build={"base_image": "zzz-base@1.0.0"})
        _write_image(tmp_path, "zzz-base")
        assert [e.image_id for e in derive_image_entries(tmp_path)] == ["zzz-base", "aaa"]

    def test_unknown_base_is_an_error(self, tmp_path: Path) -> None:
        _write_image(tmp_path, "a", build={"base_image": "ghost@1.0.0"})
        with pytest.raises(DerivationError, match="not a shipped image"):
            derive_image_entries(tmp_path)

    def test_cross_platform_base_is_refused(self, tmp_path: Path) -> None:
        _write_image(tmp_path, "base", build={"platform": "linux/amd64"})
        _write_image(tmp_path, "a", build={"base_image": "base@1.0.0"})
        with pytest.raises(DerivationError, match="is linux/arm64 but its base_image"):
            derive_image_entries(tmp_path)

    def test_base_cycle_is_refused(self, tmp_path: Path) -> None:
        _write_image(tmp_path, "a", build={"base_image": "b@1.0.0"})
        _write_image(tmp_path, "b", build={"base_image": "a@1.0.0"})
        with pytest.raises(DerivationError, match="cycle"):
            derive_image_entries(tmp_path)

    def test_no_images_directory_is_an_empty_set(self, tmp_path: Path) -> None:
        assert derive_image_entries(tmp_path) == []


class TestSingleImageChains:
    """Single-image mode for model builds (runtime-models)."""

    def test_a_derived_image_lists_its_base_chain_and_outside_copies(self) -> None:
        from image_registry import single_image_entry

        e = single_image_entry(
            "onnx-asr", "1.0.0", contract="lambda-runtime-v1", arch="arm64", repo_root=REPO_ROOT
        )
        assert [b["image_id"] for b in e["bases"]] == ["onnx-runtime-base"]
        assert e["bases"][0]["version"] == "1.0.0"
        assert "layers/node-middleware-python/python/node_middleware" in e["copy_sources"]

    def test_a_standalone_image_keeps_its_plain_source_hash(self) -> None:
        from image_registry import single_image_entry, source_hash

        e = single_image_entry(
            "tei-cpu-serving",
            "1.0.0",
            contract="sagemaker-serving-v1",
            arch="amd64",
            repo_root=REPO_ROOT,
        )
        assert e["bases"] == [] and e["copy_sources"] == []
        assert e["source_hash"] == source_hash(
            REPO_ROOT / "extensions/images/tei-cpu-serving/1.0.0"
        )

    def test_the_hash_moves_when_the_base_or_a_copied_file_changes(self, tmp_path) -> None:
        import json
        import shutil

        from image_registry import derive_image_entries, effective_source_hash

        root = tmp_path / "repo"
        for rel in (
            "extensions/images/onnx-runtime-base/1.0.0",
            "extensions/images/onnx-asr/1.0.0",
        ):
            shutil.copytree(REPO_ROOT / rel, root / rel)
        for rel in ("layers/node-middleware-python/python", "layers/model-serving/python"):
            shutil.copytree(REPO_ROOT / rel, root / rel)

        def asr_hash() -> str:
            entries = derive_image_entries(root)
            e = next(x for x in entries if x.image_id == "onnx-asr")
            return effective_source_hash(e, root, entries)

        first = asr_hash()
        (root / "extensions/images/onnx-runtime-base/1.0.0/src/ort_init.py").write_text(
            "# changed\n"
        )
        second = asr_hash()
        (root / "layers/node-middleware-python/python/node_middleware/__init__.py").write_text(
            "# changed\n"
        )
        assert len({first, second, asr_hash()}) == 3
        assert json  # imported for parity with the module's own tests


def test_the_node_build_emits_only_what_nodes_build_from() -> None:
    """Pass 1 of the node image build builds node bases only; serving images are
    built per install by modelctl-build (test deployment 2026-11-22: building every serving
    image exceeded the x86 project's 50-minute timeout)."""
    import image_registry
    import node_registry

    every = {(e.image_id, e.version) for e in image_registry.derive_image_entries()}
    for_nodes = image_registry.node_base_entries()
    declared = {
        n.base_image for n in node_registry.derive_build_entries() if getattr(n, "base_image", None)
    }
    assert {(e.image_id, e.version) for e in for_nodes} <= every
    assert {f"{e.image_id}@{e.version}" for e in for_nodes} >= declared
    assert not any(e.image_id == "sam-serving" for e in for_nodes)


def test_the_buildspec_asks_for_node_bases_only() -> None:
    from pathlib import Path

    spec = (Path(__file__).resolve().parents[1] / "buildspec-pipeline-node-images.yml").read_text()
    assert "image_registry.py --emit --for-nodes" in spec
    assert "image_registry.py --emit >" not in spec
