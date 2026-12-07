"""G6 — the derivations resolve: build set, hydrated set, agent versions.

The registry file and the pin tuples are gone; these derivations replaced them.
This gate runs each one against the tree and reports what it refuses, so a
manifest edit that breaks a derivation fails lint rather than synth.
"""

from __future__ import annotations

import importlib.util
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import common
from .common import GateResult
from .gates_release import Context


@lru_cache(maxsize=2)
def _load_by_path(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def gate_g6_derivations(ctx: Context) -> GateResult:
    result = GateResult(
        "G6",
        "build sets (nodes, images), hydrated set and agent versions derive from the manifests",
    )
    root = common.REPO_ROOT

    # Build set — layers/build_config/node_registry.py (imports node_runtimes by name)
    build_config = root / "layers" / "build_config"
    if str(build_config) not in sys.path:
        sys.path.insert(0, str(build_config))
    result.checked += 1
    try:
        registry = _load_by_path(
            "_extlint_node_registry", build_config / "node_registry.py"
        )
        entries = registry.derive_build_entries(root)
        with_build = {
            (v.artifact_id, v.version)
            for v in ctx.versions
            if v.family == "node"
            and v.manifest.is_file()
            and (common.load_json(v.manifest).get("build") is not None)
        }
        derived = {(e.node_id, e.version) for e in entries}
        if derived != with_build:
            result.add(
                "layers/build_config/node_registry.py",
                f"build set {sorted(derived ^ with_build)} disagrees with manifests",
            )
    except Exception as exc:  # noqa: BLE001
        result.add(
            "layers/build_config/node_registry.py", f"build derivation failed: {exc}"
        )

    # Image build set — layers/build_config/image_registry.py. Every image version
    # directory must derive (an image without a build is not a thing), bases must
    # order before dependents, and a variant may not collide with an artifact —
    # the derivation raises on each of those.
    result.checked += 1
    try:
        image_registry = common.image_registry()
        image_entries = image_registry.derive_image_entries(root)
        image_dirs = {
            (v.artifact_id, v.version) for v in ctx.versions if v.family == "image"
        }
        derived_images = {(e.source_image_id, e.version) for e in image_entries}
        if derived_images != image_dirs:
            result.add(
                "layers/build_config/image_registry.py",
                f"image build set {sorted(derived_images ^ image_dirs)} disagrees with manifests",
            )
    except Exception as exc:  # noqa: BLE001
        result.add(
            "layers/build_config/image_registry.py", f"image derivation failed: {exc}"
        )

    # Hydrated set — infra/hydration.py
    result.checked += 1
    try:
        hydration = _load_by_path("_extlint_hydration", root / "infra" / "hydration.py")
        h = hydration.derive_hydrated_set(root)
        if not h.pipelines:
            result.add(
                "infra/hydration.py",
                "hydrated pipeline set is empty; no manifest declares hydration.platform: true",
            )
        if h.unrouted:
            result.add(
                "infra/hydration.py",
                f"platform: true on kinds no hydration path consumes: {h.unrouted}",
            )
        result.checked += 1
        agents_root = root / "extensions" / "agents"
        for agent_dir in sorted(p for p in agents_root.iterdir() if p.is_dir()):
            hydration.latest_agent_version(agent_dir.name, root)
    except Exception as exc:  # noqa: BLE001
        result.add("infra/hydration.py", f"hydration/agent derivation failed: {exc}")
    return result
