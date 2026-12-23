"""Guardrail: the ``pipeline-node`` service identity can reach every route the collections
nodes call, and holds no more than they need.

A node calls the Collections API as the ``pipeline-node`` service caller. Two tables must
agree: ``route_permissions.py`` maps each route to a capability, and ``api_stack.py`` grants
that capability to the service identity. When they disagree the request is denied at the
edge, the node's Lambda log shows nothing, and the node's own tests pass because they stub
``ctx.http``. See ``test_portrait_node_service_capabilities.py`` for the same failure on
another node.

The second half guards the other direction. ``collections:admin`` makes a caller a tenant
admin for collection access, so granting it to ``pipeline-node`` would open every
collection in the tenant to any pipeline author. A pipeline that needs that must say so in a
reviewed change that removes this assertion.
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

#: Every route the nine collections nodes call, and which node calls it. A ref key contains
#: ``#``, which the client percent-encodes, so the route table sees ``%23``.
_ROUTES = (
    ("GET", "collections/c1", "get-collection, update-collection"),
    ("GET", "collections", "list-collections, create-collection (reuse)"),
    ("POST", "collections", "create-collection"),
    ("PATCH", "collections/c1", "update-collection"),
    ("DELETE", "collections/c1", "delete-collection"),
    ("GET", "collections/c1/items", "list-collection-items, remove-collection-items"),
    ("GET", "collections/c1/items/excluded", "list-collection-items (includeExcluded)"),
    ("POST", "collections/c1/items", "add-collection-items"),
    ("POST", "collections/c1/items/remove", "remove-collection-items"),
    ("PATCH", "collections/c1/items/ASSET%23a1", "update-collection-item"),
)

#: What the nodes need and no more.
_EXPECTED = {
    "collections:list",
    "collections:read",
    "collections:create",
    "collections:update",
    "collections:delete",
    "collections.items:list",
    "collections.items:add",
    "collections.items:remove",
}


def _load_route_permissions() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "collection_nodes_guard_route_permissions", _ROUTE_PERMISSIONS_PY
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _service_allowed_actions(service: str) -> set[str]:
    """``allowedActions`` for one service identity, parsed from ``api_stack.py`` with ``ast``
    (the block's comments contain ``]``, which ends a text slice early)."""
    tree = ast.parse(_API_STACK_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=False):
            if isinstance(key, ast.Constant) and key.value == service:
                assert isinstance(value, ast.List), f"{service!r} is not a list literal any more"
                return {
                    element.value
                    for element in value.elts
                    if isinstance(element, ast.Constant) and isinstance(element.value, str)
                }
    raise AssertionError(f"{service!r} service identity block not found in {_API_STACK_PY}")


@pytest.fixture(scope="module")
def granted() -> set[str]:
    return _service_allowed_actions("pipeline-node")


def test_the_service_identity_block_was_actually_parsed(granted):
    assert len(granted) >= 10 and "assets:create" in granted


@pytest.mark.parametrize(("method", "path", "caller"), _ROUTES)
def test_the_service_identity_holds_what_each_route_demands(method, path, caller, granted):
    capability = _load_route_permissions().get_required_permission(method, path)
    assert capability and capability != "NOT_FOUND", f"{method} {path} is unroutable"
    assert capability in granted, (
        f"{method} {path} demands {capability!r}, which 'pipeline-node' does not hold: "
        f"{caller} would be denied at the edge with an empty Lambda log group."
    )


def test_the_grant_is_exactly_what_the_nodes_need(granted):
    held = {a for a in granted if a.startswith("collections")}
    assert held == _EXPECTED


def test_no_pipeline_node_is_a_collections_admin(granted):
    assert not any(a in granted for a in ("collections:admin", "collections:*", "*:admin", "*:*"))
