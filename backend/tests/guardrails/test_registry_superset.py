"""Guardrail: the capability registry is a SUPERSET
of every capability actually used — the seeded system permission sets and the
authorizer's route→permission enforcement grammar.

If a capability is *enforced* at a route or *granted* by a seeded set but is
absent from the registry, that capability can never validate — the route denies
every caller and the seed can never be authored. That is the retro A-5 failure
class this story closes. These tests fail if the registry ever drifts below what
is used, forcing a catalog edit (register the data — AC #2's no-engine-rework
path) rather than a silent divergence.

The two producers live in different trees:
  * seeds  → infra/custom_resources/seed_permission_sets/handler.py
  * routes → backend/src/auth/custom_authorizer/route_permissions.py
so we load each directly from its file path.
"""

from __future__ import annotations

import importlib.util
import pathlib
from types import ModuleType

import pytest

from tests.guardrails._permissions_domain import load_validation

validate_permission_string = load_validation().validate_permission_string

# parents[3] is the repository root (backend/tests/guardrails/<file>).
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

_SEED_HANDLER = REPO_ROOT / "infra/custom_resources/seed_permission_sets/handler.py"
_ROUTE_PERMISSIONS = REPO_ROOT / "backend/src/auth/custom_authorizer/route_permissions.py"
_PIPELINE_PERMISSIONS = REPO_ROOT / "backend/src/pipelines/domain/permissions.py"


def _load(name: str, path: pathlib.Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_capabilities() -> set[str]:
    seed = _load("seed_permission_sets_handler", _SEED_HANDLER)
    caps: set[str] = set()
    for definition in seed.SYSTEM_PERMISSION_SETS.values():
        caps.update(definition["permissions"].keys())
    return caps


# Capabilities that are enforced at a route but are INTENTIONALLY absent from
# the registry, so they can never be authored into a permission set from
# ``GET /permissions/registry``. Each entry must carry its rationale; anything
# not listed here that fails validation is real drift and must be registered.
#
# ``agents.costs:write`` was the per-turn cost-facts write
# (``POST /agents/*/cost-facts``). The Agent Fabric change removed that route —
# a run's usage now arrives through run ingest, so no route enforces the
# capability and the exclusion would be stale (ISPEC "What lands in the change",
# row "Invocation completion and cost facts"; "Route permissions").
DELIBERATELY_UNREGISTERED: frozenset[str] = frozenset()


def _route_capabilities() -> set[str]:
    routes = _load("route_permissions_module", _ROUTE_PERMISSIONS)
    return {
        value
        for value in routes.ROUTE_PERMISSIONS.values()
        if value is not None and value != "NOT_FOUND" and value not in DELIBERATELY_UNREGISTERED
    }


def _pipeline_capabilities() -> set[str]:
    """The pipelines domain's internal capability vocabulary (``PipelinePermission``).

    This enum previously carried un-authorable forms
    (singular ``pipeline`` resource, hyphenated actions, double-colon). Every
    value must validate against the shared registry so the pipelines vocabulary
    can be represented in a permission set authored from ``GET /permissions/registry``.
    """
    module = _load("pipeline_permissions_module", _PIPELINE_PERMISSIONS)
    return {str(member.value) for member in module.PipelinePermission}


# Materialise the capability sets once so parametrize ids are the capabilities.
_SEED_CAPS = sorted(_seed_capabilities())
_ROUTE_CAPS = sorted(_route_capabilities())
_PIPELINE_CAPS = sorted(_pipeline_capabilities())


def test_seed_and_route_capability_sets_are_non_empty() -> None:
    """Sanity: the loaders actually found capabilities (guards a vacuous pass)."""
    assert _SEED_CAPS, "no seeded capabilities discovered — loader broken?"
    assert _ROUTE_CAPS, "no route capabilities discovered — loader broken?"
    assert _PIPELINE_CAPS, "no pipeline capabilities discovered — loader broken?"


@pytest.mark.parametrize("capability", _SEED_CAPS)
def test_every_seeded_capability_validates(capability: str) -> None:
    """Every capability in the seeded system permission sets validates.

    Validates: seeded sets consist only of registry-valid
    capabilities, and missing ones are fixed by registering data.
    """
    validate_permission_string(capability)


def test_deliberately_unregistered_capabilities_stay_out_of_catalog() -> None:
    """Each deliberately-unregistered capability must (a) still be enforced by
    at least one route — otherwise the exclusion is dead and must be removed —
    and (b) still FAIL validation — if someone registers it, the exclusion is
    stale and must be removed so the superset guardrail re-covers it.

    Looped, not parametrized: the set is legitimately empty, and an empty parameter
    set made pytest skip the test.
    """
    routes = _load("route_permissions_for_exclusions", _ROUTE_PERMISSIONS)
    enforced = set(routes.ROUTE_PERMISSIONS.values())
    for capability in sorted(DELIBERATELY_UNREGISTERED):
        assert capability in enforced, (
            f"{capability!r} is in DELIBERATELY_UNREGISTERED but no route enforces it — "
            "remove the stale exclusion."
        )
        with pytest.raises(ValueError):
            validate_permission_string(capability)


@pytest.mark.parametrize("capability", _ROUTE_CAPS)
def test_every_route_required_permission_validates(capability: str) -> None:
    """Every required-permission string in ROUTE_PERMISSIONS validates.

    Validates: the enforcement grammar and the catalog cannot
    drift apart (the class of bug that denies every request).
    """
    validate_permission_string(capability)


@pytest.mark.parametrize("capability", _PIPELINE_CAPS)
def test_every_pipeline_capability_validates(capability: str) -> None:
    """Every ``PipelinePermission`` value validates against the shared registry.

    Validates: every pipeline capability is authorable. If a future edit reintroduces
    a singular ``pipeline:*``, a hyphenated action, or a double-colon form — any
    capability the platform uses but that cannot be authored from the registry —
    this fails the build.
    """
    validate_permission_string(capability)
