"""Guardrail: the ``live-source-node`` service identity can reach every route the TAMS
pipeline nodes call (live-source).

The six nodes of the TAMS Default Pipelines package call the platform as
``live-source-node`` (``X-Source-Service``), which the authorizer binds to a pipeline role
whose body holds one of them. Two tables must agree: ``route_permissions.py`` maps each
route to a capability (or an alternative one), and ``api_stack.py`` grants capabilities
to the identity. When they disagree the call is denied at the edge, the node's Lambda
never runs, and the nodes' own tests pass because they stub ``ctx.http``. This test is
how ``GET /connectors/{id}/sources`` (``connectors:list``) was found missing.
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

#: Every route a TAMS node calls (``shared_utilities.tams.nodes.Platform``), and who.
_ROUTES = (
    ("GET", "assets/a-1", "every node: the source or derived asset"),
    ("GET", "connectors/c-1", "the store nodes: the connector's integrations and settings"),
    ("GET", "connectors/c-1/sources", "timeline, availability: the watched source's settings"),
    ("POST", "integrations/i-1/resolve", "the store nodes: the integration's secret reference"),
    ("PUT", "assets/a-1/media-timeline", "timeline, availability: the timelines"),
    ("POST", "assets", "timeline: mint a derived asset; attach: its own store Source"),
    ("PUT", "assets/a-1/source-renditions", "refresh, attach: the renditions snapshot"),
    ("PUT", "connectors/c-1/sources/s-1/scope", "refresh: the source's scope"),
)


def _load_route_permissions() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "live_source_guard_route_permissions", _ROUTE_PERMISSIONS_PY
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _granted(service: str) -> set[str]:
    tree = ast.parse(_API_STACK_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=False):
            if isinstance(key, ast.Constant) and key.value == service:
                assert isinstance(value, ast.List)
                return {
                    e.value
                    for e in value.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                }
    raise AssertionError(f"{service!r} not found in {_API_STACK_PY}")


@pytest.fixture(scope="module")
def granted() -> set[str]:
    return _granted("live-source-node")


def test_the_block_was_parsed(granted) -> None:
    assert "assets.live-sources:write" in granted


@pytest.mark.parametrize(("method", "path", "why"), _ROUTES)
def test_the_identity_holds_what_each_route_demands(method, path, why, granted) -> None:
    module = _load_route_permissions()
    required = module.get_required_permission(method, path)
    assert required and required != "NOT_FOUND", f"{method} {path} is unroutable"
    accepted = {required, *module.get_alternative_permissions(method, path)}
    assert accepted & granted, (
        f"{method} {path} demands one of {sorted(accepted)}, which 'live-source-node' does "
        f"not hold: the node would be denied at the edge. Needed for {why}."
    )


def test_no_broad_write_is_granted(granted) -> None:
    """The identity writes only through the routes that check the asset's connector."""
    assert not {"assets:update", "assets:delete", "connectors:update", "*"} & granted
