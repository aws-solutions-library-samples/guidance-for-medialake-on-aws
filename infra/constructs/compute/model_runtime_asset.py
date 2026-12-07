"""Stage the ``runtime`` Lambda asset with the bundled driver registry (task 1.1b) and the
built-in package manifests.

``modelctl-api`` and ``deploy_model`` run the ``runtime`` package
(``backend/src/models/runtime``) with relative imports, so the asset root must contain
``runtime/``. At cold start ``driver_registry.default_registry_path`` looks for
``runtime/_registry/registry.yaml`` beside the module, and the registry resolves each
driver's ``config_schema`` (``<id>/<major>.schema.json``) relative to that file's
directory. A Lambda has no repository checkout to fall back to, so without the copy
every cold start fails with ``REGISTRY_INVALID``. For the same reason ``modelctl-api``
resolves built-in ``ModelPackage`` manifests from ``runtime/_packages/`` (see
``runtime/packages.py::default_packages_root``): a snapshot of every
``extensions/models/<model_id>/<version>/manifest.yaml`` and nothing else (no README, no
serving code — a few kilobytes).

The staged layout::

    <dest>/runtime/**                              backend/src/models/runtime, no tests,
                                                   __pycache__ or *.pyc
    <dest>/runtime/_registry/registry.yaml         extensions/model-runtime-drivers/
    <dest>/runtime/_registry/<id>/<major>.schema.json
    <dest>/runtime/_packages/<model_id>/<version>/manifest.yaml   extensions/models/
    <dest>/runtime/_build/image_sources.json       {ref: source hash} of every
                                                   extensions/images/<id>/<version>

The build resolver derives each image's content-addressed tag from that index; the model
image buildspec recomputes the hash from the same tree with
``layers/build_config/image_registry.py::source_hash`` and refuses a mismatch, so the
index can never silently describe another checkout.

:func:`model_build_source_dir` stages the second, narrow asset: the CodeBuild SOURCE of
the model image and staging projects. It holds only what those builds read
(the image and package trees, the staging script, the image registry and the two
buildspecs), because the per-run staging role is granted exactly this one object.

The location of ``<dest>`` does not matter: ``PythonLambdaConstruct`` hashes the asset
SOURCE, so identical content is an identical asset wherever it was staged.
"""

from __future__ import annotations

import atexit
import importlib.util
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import ModuleType

from repo_paths import REPO_ROOT

RUNTIME_SRC = REPO_ROOT / "backend" / "src" / "models" / "runtime"
REGISTRY_DIR = REPO_ROOT / "extensions" / "model-runtime-drivers"
REGISTRY_FILE = "registry.yaml"
PACKAGES_DIR = REPO_ROOT / "extensions" / "models"
PACKAGE_MANIFEST = "manifest.yaml"
#: Must match ``models.runtime.hub_catalog.CATALOG_FILE``.
HUB_CATALOG_FILE = "huggingface-catalog.yaml"
#: Must match ``runtime/dlc_digests.py::DLC_DIGESTS_FILE``.
DLC_DIGESTS_FILE = "dlc-digests.yaml"
#: Beside ``driver_registry.py``; must match ``default_registry_path()``.
BUNDLED_REGISTRY_DIR = "_registry"
#: Beside ``packages.py``; must match ``packages.BUNDLED_PACKAGES_DIR``.
BUNDLED_PACKAGES_DIR = "_packages"
PACKAGE_NAME = "runtime"
#: Beside ``image_sources.py``; must match ``image_sources.BUNDLED_BUILD_DIR``.
BUNDLED_BUILD_DIR = "_build"
IMAGE_SOURCES_FILE = "image_sources.json"
IMAGES_DIR = REPO_ROOT / "extensions" / "images"
IMAGE_REGISTRY = REPO_ROOT / "layers" / "build_config" / "image_registry.py"
#: What the model image and staging builds read, relative to the repository root.
BUILD_SOURCE_TREES = ("extensions/images", "extensions/models", "scripts/model_runtime")
BUILD_SOURCE_FILES = (
    "layers/build_config/image_registry.py",
    "layers/build_config/buildspec-model-image.yml",
    "layers/build_config/buildspec-model-staging.yml",
    "layers/build_config/buildspec-model-replicate.yml",
    # Export recipes and their exact tool versions.
    "scripts/audio_model_exports.py",
    "scripts/requirements-audio-export.txt",
    "scripts/requirements-decider-export.txt",
    "scripts/requirements-router-export.txt",
)
#: Recipe code imported by ``audio_model_exports.py`` beside it.
BUILD_SOURCE_EXTRA_TREES = ("scripts/decider_export",)

#: ``<id>/<major>.schema.json`` — the only schema layout the registry accepts.
_SCHEMA_GLOB = "*/[0-9]*.schema.json"
_CONFIG_SCHEMA = re.compile(r"^\s*config_schema:\s*([^\s#]+)", re.MULTILINE)
_IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "*.pyo",
    "tests",
    BUNDLED_REGISTRY_DIR,
    BUNDLED_PACKAGES_DIR,
    BUNDLED_BUILD_DIR,
    ".pytest_cache",
)
#: ``<model_id>/<version>/manifest.yaml`` — the layout the package catalog reads.
_MANIFEST_GLOB = f"*/*/{PACKAGE_MANIFEST}"


def stage_model_runtime_asset(
    dest: Path,
    *,
    runtime_src: Path = RUNTIME_SRC,
    registry_dir: Path = REGISTRY_DIR,
    packages_dir: Path = PACKAGES_DIR,
    images_dir: Path = IMAGES_DIR,
) -> Path:
    """Write the ``runtime`` asset into ``dest`` (replacing it) and return ``dest``.

    Raises:
        FileNotFoundError: ``registry.yaml``, the runtime package, a schema the registry
            names, or the package tree is missing — staging a bundle that cannot load its
            registry or its packages would only move the failure to the first request.
    """
    registry = registry_dir / REGISTRY_FILE
    if not registry.is_file():
        raise FileNotFoundError(f"refusing to stage the runtime asset: no {registry}")
    if not (runtime_src / "driver_registry.py").is_file():
        raise FileNotFoundError(f"refusing to stage the runtime asset: no package at {runtime_src}")
    schemas = sorted(registry_dir.glob(_SCHEMA_GLOB))
    named = set(_CONFIG_SCHEMA.findall(registry.read_text(encoding="utf-8")))
    present = {p.relative_to(registry_dir).as_posix() for p in schemas}
    if missing := sorted(named - present):
        raise FileNotFoundError(
            f"refusing to stage the runtime asset: {registry} names schemas that do not "
            f"exist under {registry_dir}: {missing}"
        )

    if not packages_dir.is_dir():
        raise FileNotFoundError(f"refusing to stage the runtime asset: no {packages_dir}")
    manifests = sorted(packages_dir.glob(_MANIFEST_GLOB))

    if dest.exists():
        shutil.rmtree(dest)
    package = dest / PACKAGE_NAME
    shutil.copytree(runtime_src, package, ignore=_IGNORE)
    bundled = package / BUNDLED_REGISTRY_DIR
    bundled.mkdir()
    shutil.copyfile(registry, bundled / REGISTRY_FILE)
    for schema in schemas:
        target = bundled / schema.relative_to(registry_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(schema, target)
    for manifest in manifests:
        target = package / BUNDLED_PACKAGES_DIR / manifest.relative_to(packages_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(manifest, target)
    # The reviewed Hub catalog beside the manifests: the preflight API and its finalizer
    # bind and check Hub imports against it.
    # Beside them, the regional DLC digests a placement outside home checks.
    for name in (HUB_CATALOG_FILE, DLC_DIGESTS_FILE):
        source = packages_dir / name
        if source.is_file():
            target = package / BUNDLED_PACKAGES_DIR / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    build = package / BUNDLED_BUILD_DIR
    build.mkdir()
    (build / IMAGE_SOURCES_FILE).write_text(
        json.dumps(image_source_index(images_dir), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return dest


def _image_registry() -> ModuleType:
    """``layers/build_config/image_registry.py`` (stdlib only), loaded by path."""
    name = "_modelctl_image_registry"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, IMAGE_REGISTRY)
    if spec is None or spec.loader is None:  # pragma: no cover - repository layout guard
        raise FileNotFoundError(f"cannot load {IMAGE_REGISTRY}")
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve their module through sys.modules while the class is created.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def image_source_index(images_dir: Path = IMAGES_DIR) -> dict[str, str]:
    """``{"extensions/images/<id>/<version>": source hash}`` for every image version.

    The hash is ``image_registry.effective_source_hash``: the version directory, plus its
    in-repo base chain and any file its Dockerfile copies from elsewhere, so the tag the
    resolver computes is the one the image buildspec derives.
    """
    registry = _image_registry()
    repo_root = images_dir.resolve().parents[1]
    try:
        entries = registry.derive_image_entries(repo_root)
    except registry.DerivationError:
        # A tree the strict derivation refuses (G6 reports it) is hashed per directory.
        entries = []
    primary = {
        (e.image_id, e.version): e
        for e in entries
        if e.image_id == (e.source_image_id or e.image_id)
    }
    index: dict[str, str] = {}
    for manifest in sorted(images_dir.glob("*/*/image-manifest.json")):
        version_dir = manifest.parent
        key = (version_dir.parent.name, version_dir.name)
        ref = f"extensions/images/{key[0]}/{key[1]}"
        entry = primary.get(key)
        index[ref] = (
            registry.effective_source_hash(entry, repo_root, entries)
            if entry is not None
            else registry.source_hash(version_dir)
        )
    return index


_STAGED: dict[tuple[Path, Path, Path], Path] = {}


def model_runtime_asset_dir(
    *,
    runtime_src: Path = RUNTIME_SRC,
    registry_dir: Path = REGISTRY_DIR,
    packages_dir: Path = PACKAGES_DIR,
) -> Path:
    """The staged asset for this synth process, staged once and shared by every caller.

    Staged into a temporary directory that is removed at interpreter exit, which is
    after ``app.synth()`` has copied it into the cloud assembly.
    """
    key = (runtime_src.resolve(), registry_dir.resolve(), packages_dir.resolve())
    if key not in _STAGED:
        root = Path(tempfile.mkdtemp(prefix="modelctl-runtime-asset-"))
        atexit.register(shutil.rmtree, root, ignore_errors=True)
        _STAGED[key] = stage_model_runtime_asset(
            root / "asset",
            runtime_src=runtime_src,
            registry_dir=registry_dir,
            packages_dir=packages_dir,
        )
    return _STAGED[key]


_BUILD_SOURCE_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv"
)


def stage_model_build_source(dest: Path, *, repo_root: Path = REPO_ROOT) -> Path:
    """Write the model build SOURCE into ``dest`` (replacing it) and return ``dest``.

    ``scripts/model_runtime/tests`` is left out (it is not run in CodeBuild); every image
    tree keeps its ``tests/`` because the image source hash covers the whole version
    directory, exactly as the resolver's index does.
    """
    if dest.exists():
        shutil.rmtree(dest)
    for tree in BUILD_SOURCE_TREES:
        source = repo_root / tree
        if not source.is_dir():
            raise FileNotFoundError(f"refusing to stage the model build source: no {source}")
        ignore = (
            shutil.ignore_patterns("tests", "__pycache__", "*.pyc", ".pytest_cache")
            if tree == "scripts/model_runtime"
            else _BUILD_SOURCE_IGNORE
        )
        shutil.copytree(source, dest / tree, ignore=ignore)
    for name in BUILD_SOURCE_FILES:
        source = repo_root / name
        if not source.is_file():
            raise FileNotFoundError(f"refusing to stage the model build source: no {source}")
        (dest / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest / name)
    # Files image Dockerfiles copy from outside extensions/images (the ONNX base copies the
    # node middleware), derived from the Dockerfiles so a new COPY cannot be forgotten.
    registry = _image_registry()
    extras = set(BUILD_SOURCE_EXTRA_TREES)
    for entry in registry.derive_image_entries(repo_root):
        extras.update(registry.external_copy_sources(entry, repo_root))
    for rel in sorted(extras):
        source = repo_root / rel
        if rel.startswith("extensions/images/") or (dest / rel).exists():
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, dest / rel, ignore=_BUILD_SOURCE_IGNORE)
        else:
            shutil.copyfile(source, dest / rel)
    return dest


_BUILD_SOURCE: dict[Path, Path] = {}


def model_build_source_dir(*, repo_root: Path = REPO_ROOT) -> Path:
    """The staged build source for this synth process (staged once, removed at exit)."""
    key = repo_root.resolve()
    if key not in _BUILD_SOURCE:
        root = Path(tempfile.mkdtemp(prefix="modelctl-build-source-"))
        atexit.register(shutil.rmtree, root, ignore_errors=True)
        _BUILD_SOURCE[key] = stage_model_build_source(root / "source", repo_root=repo_root)
    return _BUILD_SOURCE[key]


__all__ = [
    "BUILD_SOURCE_FILES",
    "BUILD_SOURCE_TREES",
    "BUNDLED_BUILD_DIR",
    "BUNDLED_PACKAGES_DIR",
    "BUNDLED_REGISTRY_DIR",
    "PACKAGES_DIR",
    "REGISTRY_DIR",
    "RUNTIME_SRC",
    "image_source_index",
    "model_build_source_dir",
    "model_runtime_asset_dir",
    "stage_model_build_source",
    "stage_model_runtime_asset",
]
