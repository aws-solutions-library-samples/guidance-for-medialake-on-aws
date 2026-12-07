"""Guardrail: the ``pipeline-node`` identity can reach what the social-reframe nodes call.

``request-download`` and ``register-renditions`` (new_asset mode) call internal APIs as
the ``pipeline-node`` service caller through ``ctx.http``. The custom authorizer resolves
that caller against ``SERVICE#pipeline-node`` whose ``allowedActions`` are declared in
``infra/stacks/api_stack.py``; the route table maps each route to a capability. When the
two tables disagree the request is denied AT THE EDGE — no Lambda log, no stack trace —
which is why this is a test and not a review note. Same shape as
``test_portrait_node_service_capabilities.py``.

``request-download`` additionally acts ON BEHALF OF the run's initiator: the authorizer
intersects the asserted user scopes with the service ceiling. The ceiling must therefore
hold ``assets:download`` or no user, however privileged, could download through a pipeline.
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
import sys
from types import ModuleType

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_API_STACK_PY = _REPO_ROOT / "infra" / "stacks" / "api_stack.py"
_ROUTE_PERMISSIONS_PY = (
    _REPO_ROOT / "backend" / "src" / "auth" / "custom_authorizer" / "route_permissions.py"
)

#: (method, path, node, why). Every one goes through ``ctx.http``.
_ROUTES = (
    ("POST", "downloads", "request-download", "create the download job for the initiator"),
    ("POST", "assets", "register-renditions", "register a reframed rendition as a new asset"),
    (
        "POST",
        "assets/abc123/relationships",
        "register-renditions",
        "link the new asset DERIVED_FROM its parent",
    ),
    (
        "POST",
        "assets/abc123/representations",
        "register-renditions",
        "register a reframed rendition as a representation of the parent",
    ),
)


def _load_route_permissions() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "social_reframe_guard_route_permissions", _ROUTE_PERMISSIONS_PY
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _service_allowed_actions(service: str) -> set[str]:
    tree = ast.parse(_API_STACK_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=False):
            if isinstance(key, ast.Constant) and key.value == service:
                assert isinstance(value, ast.List)
                return {
                    element.value
                    for element in value.elts
                    if isinstance(element, ast.Constant) and isinstance(element.value, str)
                }
    raise AssertionError(f"{service!r} service identity block not found in {_API_STACK_PY}")


@pytest.fixture(scope="module")
def granted() -> set[str]:
    return _service_allowed_actions("pipeline-node")


@pytest.mark.parametrize(("method", "path", "node", "why"), _ROUTES)
def test_every_route_resolves_and_is_granted(method, path, node, why, granted):
    module = _load_route_permissions()
    capability = module.get_required_permission(method, path)
    assert capability and capability != "NOT_FOUND", (
        f"{method} {path} ({node}: {why}) is unroutable"
    )
    assert capability in granted, (
        f"{method} {path} demands {capability!r}, which the 'pipeline-node' service identity "
        f"does not hold — {node} would be denied at the EDGE. Needed to {why}."
    )


def test_download_is_in_the_ceiling_so_on_behalf_of_can_intersect_to_it(granted):
    """An empty intersection is a 403: the ceiling must contain what the user asserts."""
    assert "assets:download" in granted


def test_the_download_route_sits_on_the_download_tier():
    """``POST downloads`` requires exactly ``assets:download`` — the scope the run-group API
    checks at trigger time (``domain.downstream_permissions``). The two must name the same
    capability or the trigger-time check would guard the wrong thing."""
    module = _load_route_permissions()
    assert module.get_required_permission("POST", "downloads") == "assets:download"

    from importlib import import_module

    sys.path.insert(0, str(_REPO_ROOT / "backend" / "src" / "pipelines"))
    try:
        downstream = import_module("domain.downstream_permissions")
    finally:
        sys.path.pop(0)
    assert downstream.NODE_ACTOR_PERMISSIONS["request-download"] == ("assets:download",)
