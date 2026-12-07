"""Read node manifests the way the platform does: authored facts in, mirrors derived.

Two authored-vs-derived pairs replaced keys that tests used to read straight off the
JSON, and every test that still did went red the day each migration landed:

* **R4** — ``parameters`` is authored; ``config_schema`` is generated from it at seed
  time (``shared_utilities.parameters.generate_config_schema``). ``fields`` and
  ``default_values`` no longer exist at all.
* **Handle contract (A, B)** — a handle authors ``kinds`` (+ optional ``shape``); the
  legacy ``types`` list is derived (``domain.handles.derived_types``), and edge
  compatibility is ``domain.handles.handles_compatible``, not set intersection.

This module is the one place node tests get those answers, from the SAME code the
seeder and pipeline validation run — so a test cannot pass against a hand-rolled
reading of a rule the platform applies differently.

Both backend modules are loaded by path under their own names so these tests do not
depend on which ``domain`` package is importable; neither has relative imports, which
is what makes that safe.

Per-node suites (``extensions/nodes/<node>/<version>/tests``) run in their own pytest
process, where this directory is not on ``sys.path``. They load this file with
:func:`load` below's pattern — see ``read-lower-thirds/1.1.0/tests/test_handler.py``.
"""

from __future__ import annotations

import importlib.util
import sys
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
_SHARED = REPO_ROOT / "layers" / "shared-utilities" / "python"
_NODES_DOMAIN = REPO_ROOT / "backend" / "src" / "nodes" / "domain"


def _load_by_path(module_name: str, path: Path) -> ModuleType:
    if str(_SHARED) not in sys.path:
        sys.path.insert(0, str(_SHARED))
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec so pydantic forward refs resolve against this module.
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@lru_cache(maxsize=1)
def _mod() -> ModuleType:
    if str(_SHARED) not in sys.path:
        sys.path.insert(0, str(_SHARED))
    import shared_utilities.parameters as parameters

    return parameters


@lru_cache(maxsize=1)
def _handles() -> ModuleType:
    return _load_by_path("_nodes_handles_for_ext_tests", _NODES_DOMAIN / "handles.py")


# Parameters (R4)


def parameters(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Top-level parameters as declared (dicts)."""
    return list(manifest.get("parameters") or [])


def parameter(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    """The one top-level parameter called ``name``; fails loudly on none or several."""
    matches = [p for p in parameters(manifest) if p.get("name") == name]
    assert len(matches) == 1, f"expected exactly one parameter {name!r}, got {len(matches)}"
    return matches[0]


def parameter_names(manifest: dict[str, Any]) -> set[str]:
    return {p["name"] for p in parameters(manifest)}


def config_schema(manifest: dict[str, Any]) -> dict[str, Any]:
    m = _mod()
    params = m.validate_parameters(
        [m.Parameter.model_validate(p) for p in parameters(manifest)]
    )
    return m.generate_config_schema(params)


def defaults(manifest: dict[str, Any]) -> dict[str, Any]:
    return {p["name"]: p["default"] for p in parameters(manifest) if p.get("default") is not None}


# Handles (kinds + shape; ``types`` derived)


def handle(manifest: dict[str, Any], direction: str, name: str) -> dict[str, Any]:
    """The ``inputs``/``outputs`` handle called ``name``, as declared."""
    matches = [h for h in manifest["connections"][direction] if h.get("name") == name]
    assert len(matches) == 1, (
        f"expected exactly one {direction} handle {name!r}, got {len(matches)}"
    )
    return matches[0]


def derived_types(declared: dict[str, Any]) -> list[str]:
    """The legacy ``types`` mirror for one declared handle — computed, never read."""
    h = _handles()
    return h.derived_types(h.Handle.model_validate(declared))


def validate_handle(declared: dict[str, Any]) -> Any:
    """Validate a declared handle against the platform's ``Handle`` model; raises on a bad one.

    This, not key presence, is the completeness contract now: the model supplies the
    defaults (``required=True``, ``description=""``) that the migration deliberately
    leaves unwritten, and it enforces what key presence never could — canonical kinds,
    no ``any`` beside specific kinds, a boolean ``required``.
    """
    return _handles().Handle.model_validate(declared)


def handles_compatible(source: dict[str, Any], target: dict[str, Any]) -> bool:
    """Whether an edge ``source -> target`` may be drawn, by the platform's own rule."""
    h = _handles()
    return h.handles_compatible(h.Handle.model_validate(source), h.Handle.model_validate(target))


def explain_incompatible(source: dict[str, Any], target: dict[str, Any]) -> str:
    """Why ``source -> target`` is refused, for an assertion message ('' when allowed)."""
    h = _handles()
    rejection = h.explain(h.Handle.model_validate(source), h.Handle.model_validate(target))
    return "" if rejection is None else f"{rejection.code}: {rejection.message}"
