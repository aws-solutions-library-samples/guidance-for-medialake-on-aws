"""The Lambda bundle layout of the ``runtime`` package (runtime-models task 1.1b).

``modelctl-api`` and ``deploy_model`` ship ``backend/src/models/runtime`` as a top-level
``runtime`` package (handlers ``runtime.api.handler.handler`` and
``runtime.workers.deploy_model.handler.handler``) with the driver registry copied beside
the module as ``runtime/_registry/`` (``infra/constructs/compute/model_runtime_asset.py``).
There is no repository checkout in a Lambda, so these tests rebuild that layout in a
temporary directory, outside the repo, and check two things a checkout run cannot see:

* both handler modules import cold under the name ``runtime`` — the relative imports up
  to the package root are what make that work, and an absolute ``models.runtime``
  import would only fail in the Lambda;
* ``load_registry`` with no path finds the BUNDLED registry (never the repository
  file, which is absent) and resolves config schemas from ``_registry/``;
* the package catalog finds the BUNDLED ``_packages/`` snapshot of ``extensions/models``
, so a preview can load the MOSS manifest inside the Lambda.
"""

from __future__ import annotations

import importlib
import json
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from .paths import MODELS_ROOT, MOSS_MANIFEST, REAL_REGISTRY, RUNTIME_SRC

HANDLERS = (
    "runtime.api.handler",
    "runtime.workers.deploy_model.handler",
    # the model-build workflow Lambdas (task 1.1a), from the same asset
    "runtime.workers.build_resolver.handler",
    "runtime.workers.build_role_manager.handler",
    "runtime.workers.build_finalizer.handler",
)


def _stage(dest: Path) -> Path:
    """The asset layout ``model_runtime_asset.stage_model_runtime_asset`` produces."""
    package = dest / "runtime"
    shutil.copytree(
        RUNTIME_SRC,
        package,
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "tests", "_registry", "_packages", "_build"
        ),
    )
    (package / "_build").mkdir()
    (package / "_build" / "image_sources.json").write_text(
        json.dumps({"extensions/images/moss-transcribe-diarize-serving/1.0.2": "e" * 64})
    )
    for manifest in MODELS_ROOT.glob("*/*/manifest.yaml"):
        target = package / "_packages" / manifest.relative_to(MODELS_ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(manifest, target)
    bundled = package / "_registry"
    bundled.mkdir()
    registry_dir = REAL_REGISTRY.parent
    shutil.copyfile(REAL_REGISTRY, bundled / "registry.yaml")
    for schema in registry_dir.glob("*/[0-9]*.schema.json"):
        target = bundled / schema.relative_to(registry_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(schema, target)
    return dest


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A staged bundle on ``sys.path`` as the Lambda's ``/var/task``; restored after."""
    root = _stage(tmp_path_factory.mktemp("lambda-task"))
    assert "runtime" not in sys.modules, "a top-level `runtime` module is already imported"
    saved_path = list(sys.path)
    sys.path.insert(0, str(root))
    try:
        yield root
    finally:
        sys.path[:] = saved_path
        for name in [n for n in sys.modules if n == "runtime" or n.startswith("runtime.")]:
            del sys.modules[name]


@pytest.fixture(scope="module")
def lambda_env() -> Iterator[None]:
    mp = pytest.MonkeyPatch()
    mp.setenv("MODELS_RUNTIME_TABLE_NAME", "ml-dev-models-runtime")
    mp.setenv("MODELS_RUNTIME_EXPERIMENTAL_DRIVERS", "sagemaker-async")
    mp.setenv("MODELCTL_ARTIFACTS_BUCKET", "ml-dev-modelctl-artifacts")
    mp.setenv("RESOURCE_PREFIX", "ml")
    mp.setenv("ENVIRONMENT", "dev")
    mp.setenv("AWS_REGION", "us-east-1")
    mp.setenv("AWS_DEFAULT_REGION", "us-east-1")
    mp.setenv("POWERTOOLS_SERVICE_NAME", "modelctl")
    mp.setenv("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/ModelRuntime")
    yield
    mp.undo()


def _import(name: str, root: Path) -> ModuleType:
    module = importlib.import_module(name)
    assert Path(module.__file__).resolve().is_relative_to(root.resolve()), module.__file__
    return module


@pytest.mark.parametrize("name", HANDLERS)
def test_handler_imports_cold_from_the_bundle(bundle, lambda_env, name):  # noqa: ARG001
    module = _import(name, bundle)
    assert callable(module.handler)


def test_load_registry_without_a_path_uses_the_bundled_copy(bundle, lambda_env):  # noqa: ARG001
    dr = _import("runtime.driver_registry", bundle)
    bundled = bundle / "runtime" / "_registry"
    assert dr.default_registry_path() == bundled / "registry.yaml"
    registry = dr.load_registry()
    assert registry.root == bundled.resolve()
    assert "sagemaker-async" in registry.driver_ids


def test_moss_config_validates_against_the_bundled_schema(bundle, lambda_env):  # noqa: ARG001
    dr = _import("runtime.driver_registry", bundle)
    registry = dr.load_registry()
    manifest = yaml.safe_load(MOSS_MANIFEST.read_text(encoding="utf-8"))
    (ref,) = manifest["spec"]["runtime"]["drivers"]
    entry = registry.resolve(ref["driver"], ref["driver_version"])
    assert (registry.root / entry.config_schema).is_relative_to(bundle.resolve())
    assert registry.validate_config(entry, ref["config"]) == []
    # The bundled schema is the one doing the validating: a wrong type is refused.
    assert registry.validate_config(entry, {**ref["config"], "max_capacity": "one"})


def test_the_worker_resolves_its_control_adapter_inside_the_bundle(bundle, lambda_env):  # noqa: ARG001
    """``.drivers.sagemaker_async`` is relative to the package, i.e. ``runtime`` here."""
    worker = _import("runtime.workers.deploy_model.handler", bundle)
    dr = _import("runtime.driver_registry", bundle)
    resolve = worker.registry_resolver(dr.load_registry(), experimental=("sagemaker-async",))
    _, driver = resolve("sagemaker-async", "1.0.0")
    assert type(driver).__module__.startswith("runtime.drivers.sagemaker_async")


def test_the_package_catalog_uses_the_bundled_snapshot(bundle, lambda_env):  # noqa: ARG001
    packages = _import("runtime.packages", bundle)
    dr = _import("runtime.driver_registry", bundle)
    root = packages.default_packages_root()
    assert root == (bundle / "runtime" / "_packages").resolve()
    catalog = packages.DirectoryPackageCatalog(root, dr.load_registry())
    package = catalog.load("moss-transcribe-diarize-0-9b", "1.0.0")
    assert package.drivers[0].entry.id == "sagemaker-async"


def test_the_resolver_uses_the_bundled_image_source_index(bundle, lambda_env):  # noqa: ARG001
    sources = _import("runtime.image_sources", bundle)
    index = sources.default_image_sources()
    ref = "extensions/images/moss-transcribe-diarize-serving/1.0.2"
    assert index.source_hash(ref) == "e" * 64  # the bundled value, not a checkout hash
