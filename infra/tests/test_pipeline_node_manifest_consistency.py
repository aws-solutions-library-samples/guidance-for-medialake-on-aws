"""Consistency gate for the pipeline-node build manifest (multi-language).

Every entry in the derived node build set (``node_registry.derive_build_entries``,
from the manifests carrying a ``build`` block) must:

* declare a ``runtime`` the node runtime registry
  (``layers/build_config/node_runtimes.py``) recognises;
* declare an ``architecture`` (when present) that is ``arm64`` or ``x86_64``
  and is supported by that runtime;
* carry a ``build`` hint that resolves to a known build strategy, if present;
* agree with its per-version ``node-manifest.json`` on ``runtime`` when that
  file exists.

These are the invariants the zip buildspec and the provisioner both rely on;
catching a bad manifest here fails CI instead of a deploy.

"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BUILD_CONFIG = _REPO_ROOT / "layers" / "build_config"
_REGISTRY_PATH = _BUILD_CONFIG / "node_runtimes.py"


def _load_registry():
    spec = importlib.util.spec_from_file_location("node_runtimes_consistency", _REGISTRY_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["node_runtimes_consistency"] = module
    spec.loader.exec_module(module)
    return module


def _entries() -> list[dict]:
    """The build set, derived from the node manifests (R5) — the registry file is gone."""
    if str(_BUILD_CONFIG) not in sys.path:
        sys.path.insert(0, str(_BUILD_CONFIG))
    import node_registry  # noqa: PLC0415

    return node_registry.emit_build_manifest(_REPO_ROOT)["nodes"]


def test_registry_exists_and_build_set_is_non_empty():
    assert _REGISTRY_PATH.is_file()
    assert _entries()


def test_every_entry_runtime_is_supported():
    registry = _load_registry()
    bad = [
        f"{e['node_id']}@{e['version']} runtime={e.get('runtime')!r}"
        for e in _entries()
        if not registry.is_supported(e.get("runtime", ""))
    ]
    assert not bad, f"unsupported runtimes in manifest: {bad}"


def test_every_entry_architecture_is_valid_and_supported():
    registry = _load_registry()
    problems = []
    for e in _entries():
        arch = e.get("architecture")
        if arch is None:
            continue  # optional; defaults to arm64
        try:
            normalized = registry.normalize_architecture(arch)
        except ValueError as exc:
            problems.append(f"{e['node_id']}@{e['version']}: {exc}")
            continue
        if not registry.supports_architecture(e.get("runtime", ""), normalized):
            problems.append(
                f"{e['node_id']}@{e['version']}: runtime {e.get('runtime')} "
                f"does not support {normalized}"
            )
    assert not problems, f"architecture problems: {problems}"


def test_build_hints_resolve():
    registry = _load_registry()
    problems = []
    for e in _entries():
        build = e.get("build")
        if not build:
            continue
        try:
            registry.resolve_build_strategy(e.get("runtime", ""), build)
        except registry.UnsupportedRuntimeError as exc:
            problems.append(f"{e['node_id']}@{e['version']}: {exc}")
    assert not problems, f"bad build hints: {problems}"


def test_aggregate_runtime_matches_per_version_manifest():
    """Where a per-version node-manifest.json exists, its runtime must match."""
    mismatches = []
    for e in _entries():
        node_id, version = e["node_id"], e["version"]
        agg_runtime = e.get("runtime")
        # Per-version manifest lives next to the source; source_path may be the
        # version dir (container/rust) or .../src (python/node).
        src = _REPO_ROOT / e["source_path"]
        candidates = [
            src / "node-manifest.json",
            src.parent / "node-manifest.json",
        ]
        pv = next((c for c in candidates if c.is_file()), None)
        if pv is None:
            continue
        pv_runtime = json.loads(pv.read_text(encoding="utf-8")).get("runtime")
        if pv_runtime and pv_runtime != agg_runtime:
            mismatches.append(
                f"{node_id}@{version}: aggregate={agg_runtime} per-version={pv_runtime}"
            )
    assert not mismatches, f"runtime mismatches: {mismatches}"


def test_reference_rust_node_is_registered_and_consistent():
    """The echo-rs reference node exercises the provided.al2023 + rust path."""
    entries = {(e["node_id"], e["version"]): e for e in _entries()}
    echo = entries.get(("echo-rs", "1.0.0"))
    assert echo is not None, "reference Rust node echo-rs@1.0.0 missing from manifest"
    assert echo["runtime"] == "provided.al2023"
    assert echo["build"] == "rust"
    assert echo.get("handler") == "bootstrap"


def test_reference_rust_ecs_node_is_registered_and_consistent():
    """The echo-ecs-rs reference node exercises the ecs_fargate + container path."""
    entries = {(e["node_id"], e["version"]): e for e in _entries()}
    ecs = entries.get(("echo-ecs-rs", "1.0.0"))
    assert ecs is not None, "reference Rust ECS node echo-ecs-rs@1.0.0 missing from manifest"
    assert ecs["runtime"] == "provided.al2023"
    assert ecs["build"] == "rust"
    assert ecs["packaging"] == "container"
    # Per-version manifest must declare the ecs_fargate execution pattern.
    pv = _REPO_ROOT / ecs["source_path"] / "node-manifest.json"
    assert pv.is_file()
    assert json.loads(pv.read_text(encoding="utf-8"))["execution_pattern"] == "ecs_fargate"


@pytest.mark.skip(
    reason="echo-java is temporarily not built: its build block lives in "
    "extensions/nodes/echo-java/1.0.0/build.disabled.json (see DISABLED.md there)"
)
def test_reference_java_node_is_registered_and_consistent():
    """The echo-java reference node exercises the managed java21 path."""
    entries = {(e["node_id"], e["version"]): e for e in _entries()}
    java = entries.get(("echo-java", "1.0.0"))
    assert java is not None, "reference Java node echo-java@1.0.0 missing from manifest"
    assert java["runtime"] == "java21"
    assert java["build"] == "java"
    # Java nodes carry an explicit package.Class::method handler.
    assert "::" in java.get("handler", "")


def test_reference_java_node_is_kept_but_not_built():
    """While disabled, echo-java stays in the tree but out of the build set.

    The build block is parked in ``build.disabled.json`` so re-enabling is a copy; this
    fails if it is dropped or if the node is built without the skip above being lifted.
    """
    entries = {(e["node_id"], e["version"]) for e in _entries()}
    assert ("echo-java", "1.0.0") not in entries
    vdir = _REPO_ROOT / "extensions" / "nodes" / "echo-java" / "1.0.0"
    parked = json.loads((vdir / "build.disabled.json").read_text(encoding="utf-8"))["build"]
    assert parked["strategy"] == "java"
    assert "::" in parked["handler"]
    assert "build" not in json.loads((vdir / "node-manifest.json").read_text(encoding="utf-8"))
