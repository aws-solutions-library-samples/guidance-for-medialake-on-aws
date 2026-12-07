"""Unit tests for the runtime Lambda asset staging (runtime-models-huggingface task 1.1b).

``modelctl-api`` and ``deploy_model`` resolve the driver registry from
``runtime/_registry/registry.yaml`` at cold start, and ``modelctl-api`` its built-in
package manifests from ``runtime/_packages/``; a Lambda has no checkout to fall
back to. These tests pin the layout ``driver_registry.default_registry_path`` and
``packages.default_packages_root`` expect and the refusals that keep a broken bundle
from reaching a deploy.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from constructs.compute.model_runtime_asset import (
    BUILD_SOURCE_FILES,
    IMAGES_DIR,
    PACKAGES_DIR,
    REGISTRY_DIR,
    RUNTIME_SRC,
    _image_registry,
    image_source_index,
    model_build_source_dir,
    model_runtime_asset_dir,
    stage_model_build_source,
    stage_model_runtime_asset,
)
from repo_paths import REPO_ROOT


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


@pytest.fixture()
def fake_sources(tmp_path: Path) -> tuple[Path, Path, Path]:
    runtime = tmp_path / "src" / "runtime"
    (runtime / "api").mkdir(parents=True)
    (runtime / "driver_registry.py").write_text("# registry\n")
    (runtime / "api" / "handler.py").write_text("# handler\n")
    (runtime / "__pycache__").mkdir()
    (runtime / "__pycache__" / "driver_registry.cpython-313.pyc").write_bytes(b"\0")
    (runtime / "api" / "stale.pyc").write_bytes(b"\0")
    (runtime / "tests").mkdir()
    (runtime / "tests" / "test_x.py").write_text("")
    # A stray local copy must never shadow the repository registry.
    (runtime / "_registry").mkdir()
    (runtime / "_registry" / "registry.yaml").write_text("stale: true\n")
    (runtime / "_packages" / "stale" / "0.0.1").mkdir(parents=True)
    (runtime / "_packages" / "stale" / "0.0.1" / "manifest.yaml").write_text("stale: true\n")

    registry = tmp_path / "drivers"
    (registry / "alpha").mkdir(parents=True)
    (registry / "registry.yaml").write_text(
        "drivers:\n  - id: alpha\n    config_schema: alpha/1.schema.json\n"
    )
    (registry / "alpha" / "1.schema.json").write_text("{}")
    (registry / "alpha" / "acceptance.md").write_text("not a schema")
    (registry / "README.md").write_text("docs")

    packages = tmp_path / "extensions" / "models"
    (packages / "alpha-model" / "1.0.0").mkdir(parents=True)
    (packages / "alpha-model" / "1.0.0" / "manifest.yaml").write_text("kind: ModelPackage\n")
    (packages / "alpha-model" / "1.0.0" / "notes.md").write_text("not a manifest")
    (packages / "alpha-model" / "README.md").write_text("docs")
    (packages / "alpha-model" / "1.1.0").mkdir()
    (packages / "alpha-model" / "1.1.0" / "manifest.yaml").write_text("kind: ModelPackage\n")
    return runtime, registry, packages


def _stage(dest: Path, sources: tuple[Path, Path, Path]) -> Path:
    runtime, registry, packages = sources
    images = packages.parent / "images"
    version = images / "alpha-img" / "1.0.0"
    if not version.is_dir():
        (version / "__pycache__").mkdir(parents=True)
        (version / "image-manifest.json").write_text("{}")
        (version / "Dockerfile").write_text("FROM scratch\n")
        (version / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"\0")
    return stage_model_runtime_asset(
        dest, runtime_src=runtime, registry_dir=registry, packages_dir=packages, images_dir=images
    )


def test_layout_is_runtime_plus_bundled_registry_and_packages(tmp_path, fake_sources):
    _, registry, packages = fake_sources
    dest = _stage(tmp_path / "out", fake_sources)
    assert dest == tmp_path / "out"
    assert _files(dest) == {
        "runtime/driver_registry.py",
        "runtime/api/handler.py",
        "runtime/_registry/registry.yaml",
        "runtime/_registry/alpha/1.schema.json",
        # only the manifests, never notes, READMEs or a stale checked-in copy
        "runtime/_packages/alpha-model/1.0.0/manifest.yaml",
        "runtime/_packages/alpha-model/1.1.0/manifest.yaml",
        # the build resolver's image source-hash index
        "runtime/_build/image_sources.json",
    }
    assert (dest / "runtime/_packages/alpha-model/1.0.0/manifest.yaml").read_text() == (
        packages / "alpha-model" / "1.0.0" / "manifest.yaml"
    ).read_text()
    assert (dest / "runtime/_registry/registry.yaml").read_text() == (
        registry / "registry.yaml"
    ).read_text()


def test_restaging_replaces_previous_content(tmp_path, fake_sources):
    dest = tmp_path / "out"
    _stage(dest, fake_sources)
    (dest / "runtime" / "leftover.py").write_text("")
    _stage(dest, fake_sources)
    assert not (dest / "runtime" / "leftover.py").exists()


def test_refuses_without_registry_yaml(tmp_path, fake_sources):
    _, registry, _ = fake_sources
    (registry / "registry.yaml").unlink()
    with pytest.raises(FileNotFoundError, match="registry.yaml"):
        _stage(tmp_path / "out", fake_sources)
    assert not (tmp_path / "out").exists()


def test_refuses_when_a_named_schema_is_missing(tmp_path, fake_sources):
    _, registry, _ = fake_sources
    shutil.rmtree(registry / "alpha")
    with pytest.raises(FileNotFoundError, match="alpha/1.schema.json"):
        _stage(tmp_path / "out", fake_sources)


def test_refuses_without_the_runtime_package(tmp_path, fake_sources):
    _, registry, packages = fake_sources
    with pytest.raises(FileNotFoundError, match="no package"):
        stage_model_runtime_asset(
            tmp_path / "out",
            runtime_src=tmp_path / "nowhere",
            registry_dir=registry,
            packages_dir=packages,
        )


def test_refuses_without_the_package_tree(tmp_path, fake_sources):
    runtime, registry, _ = fake_sources
    with pytest.raises(FileNotFoundError, match="nowhere"):
        stage_model_runtime_asset(
            tmp_path / "out",
            runtime_src=runtime,
            registry_dir=registry,
            packages_dir=tmp_path / "nowhere",
        )
    assert not (tmp_path / "out").exists()


def test_real_sources_stage_both_shipped_schemas():
    dest = model_runtime_asset_dir()
    files = _files(dest)
    assert "runtime/driver_registry.py" in files
    assert "runtime/api/handler.py" in files
    assert "runtime/workers/deploy_model/handler.py" in files
    assert "runtime/_registry/registry.yaml" in files
    assert "runtime/_registry/sagemaker-async/1.schema.json" in files
    assert "runtime/_registry/lambda-container/1.schema.json" in files
    # every shipped package manifest and the reviewed Hub catalog, and nothing else
    shipped = {
        f"runtime/_packages/{p.relative_to(PACKAGES_DIR).as_posix()}"
        for p in PACKAGES_DIR.glob("*/*/manifest.yaml")
    } | {"runtime/_packages/huggingface-catalog.yaml", "runtime/_packages/dlc-digests.yaml"}
    assert "runtime/_packages/moss-transcribe-diarize-0-9b/1.0.0/manifest.yaml" in shipped
    assert {f for f in files if f.startswith("runtime/_packages/")} == shipped
    assert not any(f.endswith(".pyc") or "/__pycache__/" in f for f in files)
    # Staged once per process, shared by both functions and every stack.
    assert model_runtime_asset_dir() == dest
    assert RUNTIME_SRC.is_dir() and REGISTRY_DIR.is_dir() and PACKAGES_DIR.is_dir()


# ── task 1.1a: the image source-hash index and the model build source ─────


def test_image_index_names_every_image_version_by_its_source_hash(tmp_path, fake_sources):
    dest = _stage(tmp_path / "out", fake_sources)
    index = json.loads((dest / "runtime/_build/image_sources.json").read_text())
    images = fake_sources[2].parent / "images"
    assert index == {
        "extensions/images/alpha-img/1.0.0": _image_registry().source_hash(
            images / "alpha-img" / "1.0.0"
        )
    }


def test_image_index_ignores_caches(tmp_path, fake_sources):
    _stage(tmp_path / "out", fake_sources)
    images = fake_sources[2].parent / "images"
    before = image_source_index(images)
    (images / "alpha-img" / "1.0.0" / "__pycache__" / "y.cpython-313.pyc").write_bytes(b"1")
    assert image_source_index(images) == before
    (images / "alpha-img" / "1.0.0" / "Dockerfile").write_text("FROM busybox\n")
    assert image_source_index(images) != before


def _moss_effective_hash(repo_root: Path) -> str:
    """The moss serving image's effective source hash, derived from ``repo_root``."""
    registry = _image_registry()
    entries = registry.derive_image_entries(repo_root)
    entry = next(
        e
        for e in entries
        if e.image_id == "moss-transcribe-diarize-serving" and e.version == "1.0.0"
    )
    return registry.effective_source_hash(entry, repo_root, entries)


def test_real_index_covers_the_moss_serving_image():
    index = json.loads(
        (model_runtime_asset_dir() / "runtime/_build/image_sources.json").read_text()
    )
    ref = "extensions/images/moss-transcribe-diarize-serving/1.0.0"
    # The serving image also copies layers/model-serving/python/model_bundle.py, so its
    # index entry is the effective hash (own tree plus outside COPY sources), not the
    # plain directory hash.
    assert index[ref] == _moss_effective_hash(REPO_ROOT)
    assert index[ref] != _image_registry().source_hash(REPO_ROOT / ref)
    assert set(index) == {
        f"extensions/images/{p.parent.parent.name}/{p.parent.name}"
        for p in IMAGES_DIR.glob("*/*/image-manifest.json")
    }


def test_build_source_is_only_what_the_builds_read(tmp_path):
    dest = stage_model_build_source(tmp_path / "src")
    tops = sorted(p.relative_to(dest).as_posix() for p in dest.iterdir())
    assert tops == ["extensions", "layers", "scripts"]
    assert sorted(p.name for p in (dest / "extensions").iterdir()) == ["images", "models"]
    layer_files = {
        p.relative_to(dest).as_posix() for p in (dest / "layers").rglob("*") if p.is_file()
    }
    # The build_config files, plus only what an image Dockerfile copies from layers/.
    assert {f for f in BUILD_SOURCE_FILES if f.startswith("layers/")} <= layer_files
    assert all(
        f.startswith(
            (
                "layers/build_config/",
                "layers/node-middleware-python/python/",
                "layers/model-serving/python/",
            )
        )
        for f in layer_files
    )
    for name in BUILD_SOURCE_FILES:
        assert (dest / name).is_file(), name
    assert (dest / "scripts/decider_export/__init__.py").is_file()
    assert (dest / "scripts/model_runtime/stage_bundle.py").is_file()
    assert (dest / "scripts/model_runtime/image_lint.py").is_file()
    assert not (dest / "scripts/model_runtime/tests").exists()
    assert not list(dest.rglob("__pycache__"))
    # The image tree hashes exactly as the resolver's index describes it.
    ref = "extensions/images/moss-transcribe-diarize-serving/1.0.0"
    assert _moss_effective_hash(dest) == image_source_index()[ref]
    assert model_build_source_dir() == model_build_source_dir()
