"""Cross-domain helpers for tests that read shipped node manifests.

Node manifests declare ``parameters``; ``config_schema`` is derived by the shared
parameter language (``shared_utilities.parameters``), which every domain can import.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
NODES_DIR = REPO_ROOT / "extensions" / "nodes"
_SHARED = REPO_ROOT / "layers" / "shared-utilities" / "python"


@lru_cache(maxsize=1)
def _parameters_module():
    if str(_SHARED) not in sys.path:
        sys.path.insert(0, str(_SHARED))
    import shared_utilities.parameters as parameters

    return parameters


def load_node_manifest(node_id: str, version: str) -> dict[str, Any]:
    return json.loads(
        (NODES_DIR / node_id / version / "node-manifest.json").read_text(encoding="utf-8")
    )


def parameters_of(manifest: dict[str, Any]) -> list[Any]:
    mod = _parameters_module()
    return mod.validate_parameters(
        [mod.Parameter.model_validate(p) for p in manifest.get("parameters", [])]
    )


def parameter_names(manifest: dict[str, Any]) -> set[str]:
    return {p["name"] for p in manifest.get("parameters", [])}


def config_schema_of(manifest: dict[str, Any]) -> dict[str, Any]:
    """The JSON Schema the seeder generates for this manifest's configuration."""
    return _parameters_module().generate_config_schema(parameters_of(manifest))


@lru_cache(maxsize=1)
def _node_registry_module():
    path = REPO_ROOT / "layers" / "build_config"
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
    import node_registry  # noqa: PLC0415 — path added above

    return node_registry


def build_manifest() -> dict[str, Any]:
    """The derived build document (``{"nodes": [...]}``) — what the registry file used to be."""
    return _node_registry_module().emit_build_manifest(REPO_ROOT)


def hydrated_pipelines() -> list[tuple[str, str]]:
    """``(template_id, version)`` pairs a deployment hydrates — derived from the manifests (R6).

    Runs ``infra/hydration.py`` by path (it is pure Python + yaml) so backend tests
    read the same derivation CDK does instead of regex-parsing the constants file.
    """
    path = REPO_ROOT / "infra" / "hydration.py"
    spec = importlib.util.spec_from_file_location("_infra_hydration_for_tests", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return list(mod.derive_hydrated_set(REPO_ROOT).pipelines)


def make_release(**overrides):
    """A valid ReleaseRecord for publisher tests (R2). Override any field."""
    if str(_SHARED) not in sys.path:
        sys.path.insert(0, str(_SHARED))
    from shared_utilities.release import parse_release_record

    base = {
        "api_version": "medialake.release/v1",
        "released_at": "2026-09-06",
        "change_kind": "feature",
        "notes": "Test release.",
    }
    base.update(overrides)
    return parse_release_record(base)
