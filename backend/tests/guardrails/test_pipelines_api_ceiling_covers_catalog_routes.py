"""Guardrail: the ``pipelines-api`` service ceiling covers the catalog routes it calls.

Two tables have to agree for a cross-service call to succeed: the capability a
route requires (``route_permissions.ROUTE_PERMISSIONS``) and the capabilities the
calling service is granted (the ``registry`` seeded by ``ApiStack._seed_service_
registry``). The authorizer takes the intersection, so a capability missing from
either side is a runtime FORBIDDEN — which the pipelines catalog client then
reports as a 503 ``nodes-catalog``, a failure that reads as downtime.

That is exactly how an earlier change broke pipeline creation on a fresh deploy: it moved
every ``GET nodes/*`` route from ``pipelines:read`` to ``nodes:read`` and updated
the ``templates-service`` ceiling, but ``pipelines-api`` kept the comment "the
nodes routes require pipelines:read" and the grant to match. Nothing failed at
build; every pipeline create or update that had to resolve a node version failed
at runtime, including deploy-time hydration of a changed default pipeline (seen
live on a test deployment hydrating default-video-pipeline 1.9.0).

The ceiling lives in a local dict inside a stack method, so it is read out of the
source here rather than imported: synthesizing ``ApiStack`` in a unit test is what
every quarantined stack test in ``infra/tests`` tried to do.

"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
from types import ModuleType

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_ROUTE_PERMISSIONS = REPO_ROOT / "backend/src/auth/custom_authorizer/route_permissions.py"
_API_STACK = REPO_ROOT / "infra/stacks/api_stack.py"

#: The catalog routes ``backend/src/pipelines/infra/catalog_client.py`` calls, as
#: concrete paths so they resolve through the same wildcard matcher production uses.
_CATALOG_CALLS: tuple[tuple[str, str], ...] = (
    ("GET", "nodes"),
    ("GET", "nodes/mediaconvert-submit"),
    ("GET", "nodes/mediaconvert-submit/versions/2.2.0"),
)


def _load(name: str, path: pathlib.Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ROUTES = _load("route_permissions_pipelines_ceiling", _ROUTE_PERMISSIONS)


def _service_ceiling(service_id: str) -> list[str]:
    """The ``allowedActions`` list literal for ``service_id`` in the seeded registry."""
    tree = ast.parse(_API_STACK.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "registry" for t in node.targets):
            continue
        for key, value in zip(node.value.keys, node.value.values, strict=True):
            if isinstance(key, ast.Constant) and key.value == service_id:
                assert isinstance(value, ast.List), f"{service_id} ceiling is not a list literal"
                return [elt.value for elt in value.elts if isinstance(elt, ast.Constant)]
    raise AssertionError(f"no registry entry for {service_id!r} in {_API_STACK}")


def test_pipelines_api_ceiling_covers_every_catalog_route_it_calls() -> None:
    ceiling = set(_service_ceiling("pipelines-api"))
    uncovered = []
    for method, path in _CATALOG_CALLS:
        required = _ROUTES.get_required_permission(method, path)
        assert required not in (None, "NOT_FOUND"), f"{method} /{path} has no capability"
        if required not in ceiling:
            uncovered.append(f"{method} /{path} needs {required}")
    assert not uncovered, (
        "pipelines-api's service ceiling does not grant what its own catalog reads "
        f"require — every pipeline create/update will 503 on `nodes-catalog`: {uncovered}"
    )


def test_pipelines_api_ceiling_stays_least_privilege() -> None:
    """The fix is ONE read capability, not the family. ``nodes:update`` or
    ``nodes:delete`` on the pipelines service would let a compromised pipeline
    save rewrite the node catalog."""
    ceiling = set(_service_ceiling("pipelines-api"))
    assert "nodes:read" in ceiling
    assert not ceiling & {"nodes:update", "nodes:delete", "nodes:*"}, ceiling
