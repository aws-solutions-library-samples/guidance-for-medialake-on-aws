"""Guardrail: the node catalog and the node-preset library
resolve to the SAME capability family at the edge.

Presets live under ``/nodes/{nodeId}/presets/*`` and share the nodes DynamoDB
table; they are not a separate resource and deliberately have no
``nodes.presets`` sub-resource in the registry. That is only true as long as both
halves keep gating on ``nodes:*``. This guardrail exists because they HAVE
diverged before in the other direction — every one of these routes gated on
``pipelines:*``, on the reasoning that nodes are pipeline infrastructure, which
made preset deletion reachable only via ``pipelines:delete``: a capability no
system permission set below Admin grants. An Editor could create presets they
could never remove.

Three things are asserted:

  1. every ``/nodes`` and ``/nodes/*/presets`` route resolves to a ``nodes:*``
     capability — never ``NOT_FOUND`` (fail-closed 403 for everyone) and never a
     foreign family;
  2. the action tier per route matches the migration's contract, including the
     two deliberate exceptions: preset DELETE/restore sit on the UPDATE tier
     (decision 3a(ii) — the edge cannot see a preset's origin or owner, so the
     restriction is enforced in-handler), while catalog DELETE is the single
     route on ``nodes:delete``;
  3. every capability named validates against the shared registry, so it can
     actually be granted to a permission set.

Deliberately EXCLUDED: ``GET nodes/health``, which is platform-plane
observability (``platform.observability:read``) and not part of the tenant nodes
surface. It is asserted here so a future edit cannot quietly fold it in.
"""

from __future__ import annotations

import importlib.util
import pathlib
import re
from types import ModuleType

import pytest

from tests.guardrails._permissions_domain import load_validation

validate_permission_string = load_validation().validate_permission_string

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_ROUTE_PERMISSIONS = REPO_ROOT / "backend/src/auth/custom_authorizer/route_permissions.py"
_PRESET_ROUTES = REPO_ROOT / "backend/src/nodes/api/routes/presets.py"

#: Routes under the ``nodes`` prefix that are NOT part of the tenant nodes
#: surface, with the family they legitimately belong to.
_FOREIGN_NODES_ROUTES: dict[tuple[str, str], str] = {
    ("GET", "nodes/health"): "platform.observability:read",
}


def _load(name: str, path: pathlib.Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ROUTES = _load("route_permissions_nodes_family", _ROUTE_PERMISSIONS)


def _nodes_surface_entries() -> list[tuple[tuple[str, str], str]]:
    """Every ``nodes``-prefixed table entry minus the documented foreign ones."""
    return [
        (key, value)
        for key, value in _ROUTES.ROUTE_PERMISSIONS.items()
        if (key[1] == "nodes" or key[1].startswith("nodes/")) and key not in _FOREIGN_NODES_ROUTES
    ]


def test_the_nodes_surface_is_not_empty() -> None:
    """Catch a prefix rename that would void every assertion below."""
    entries = _nodes_surface_entries()
    assert len(entries) >= 26, f"expected the full nodes + presets surface, found {len(entries)}"
    assert any("presets" in key[1] for key, _ in entries), "no preset routes in the table"


@pytest.mark.parametrize(("key", "capability"), _nodes_surface_entries())
def test_every_nodes_route_is_on_the_nodes_family(key: tuple[str, str], capability: str) -> None:
    method, pattern = key
    assert capability is not None, (
        f"{method} {pattern} is permission-less; the nodes surface has no open routes"
    )
    assert capability.startswith("nodes:"), (
        f"{method} {pattern} gates on {capability!r}. The node catalog and its preset "
        f"library must stay on one family — see decision 8B."
    )


@pytest.mark.parametrize(("key", "capability"), sorted(_FOREIGN_NODES_ROUTES.items()))
def test_documented_foreign_nodes_routes_keep_their_family(
    key: tuple[str, str], capability: str
) -> None:
    """``nodes/health`` is platform observability, not the tenant nodes surface."""
    assert _ROUTES.ROUTE_PERMISSIONS[key] == capability


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        # Catalog reads.
        ("GET", "nodes", "nodes:read"),
        ("GET", "nodes/field-options", "nodes:read"),
        ("GET", "nodes/mediaconvert-submit", "nodes:read"),
        ("GET", "nodes/mediaconvert-submit/versions", "nodes:read"),
        ("GET", "nodes/mediaconvert-submit/versions/2.2.0", "nodes:read"),
        # Catalog writes — additionally admin-governed in-handler.
        ("POST", "nodes", "nodes:update"),
        ("PATCH", "nodes/mediaconvert-submit", "nodes:update"),
        ("POST", "nodes/mediaconvert-submit/versions", "nodes:update"),
        # The ONE delete-tier route on the whole surface.
        ("DELETE", "nodes/mediaconvert-submit", "nodes:delete"),
        # Preset reads.
        ("GET", "nodes/presets", "nodes:read"),
        ("GET", "nodes/presets/facets", "nodes:read"),
        ("GET", "nodes/mediaconvert-submit/presets", "nodes:read"),
        ("GET", "nodes/mediaconvert-submit/presets/web-proxy", "nodes:read"),
        ("GET", "nodes/mediaconvert-submit/presets/web-proxy/versions", "nodes:read"),
        ("GET", "nodes/mediaconvert-submit/presets/web-proxy/versions/3", "nodes:read"),
        ("GET", "nodes/mediaconvert-submit/versions/2.2.0/presets", "nodes:read"),
        # Preset writes — ALL on the update tier.
        ("POST", "nodes/mediaconvert-submit/presets", "nodes:update"),
        ("POST", "nodes/mediaconvert-submit/presets/from-instance", "nodes:update"),
        ("PATCH", "nodes/mediaconvert-submit/presets/web-proxy", "nodes:update"),
        ("POST", "nodes/mediaconvert-submit/presets/web-proxy/versions", "nodes:update"),
        ("POST", "nodes/mediaconvert-submit/presets/web-proxy/copy", "nodes:update"),
    ],
)
def test_route_action_tiers(method: str, path: str, expected: str) -> None:
    assert _ROUTES.get_required_permission(method, path) == expected


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", "nodes/mediaconvert-submit/presets/web-proxy"),
        ("POST", "nodes/mediaconvert-submit/presets/web-proxy/restore"),
    ],
)
def test_preset_delete_and_restore_stay_on_the_update_tier(method: str, path: str) -> None:
    """Decision 3a(ii). This is the assertion that keeps Editors able to curate.

    Moving these to ``nodes:delete`` would make preset deletion Admin-only (no
    system set below Admin holds a delete tier here), leaving an Editor able to
    author presets they cannot remove. The origin/ownership restriction those
    routes need is enforced in the handler instead, where the record is visible.
    """
    assert _ROUTES.get_required_permission(method, path) == "nodes:update"


def test_every_preset_route_in_the_handler_is_mapped() -> None:
    """The route table and the handler's decorators must not drift apart.

    A route the handler serves but the table does not know resolves to
    ``NOT_FOUND`` → fail-closed 403 for every caller, including admins.
    """
    source = _PRESET_ROUTES.read_text()
    declared = re.findall(r'@app\.(get|post|patch|delete)\("(/nodes[^"]*)"', source)
    assert declared, "no preset routes discovered — the regex is stale"

    for method, raw_path in declared:
        path = re.sub(r"<[^>]+>", "*", raw_path).strip("/")
        resolved = _ROUTES.get_required_permission(method.upper(), path)
        assert resolved != "NOT_FOUND", f"{method.upper()} {path} is unmapped → 403 for all"
        assert resolved and resolved.startswith("nodes:"), (
            f"{method.upper()} {path} resolved to {resolved!r}"
        )


@pytest.mark.parametrize(
    "capability", sorted({cap for _, cap in _nodes_surface_entries() if cap is not None})
)
def test_nodes_capabilities_are_registry_valid(capability: str) -> None:
    """A capability that does not validate cannot be granted to a permission set."""
    validate_permission_string(capability)


def test_no_nodes_route_still_gates_on_the_pipelines_family() -> None:
    """The capability flip is complete — an explicit inverse of the parametrized check.

    Kept as its own named test so a partial revert reads as "the migration was
    undone", not as an unrelated parametrized failure.
    """
    leftovers = [
        (key, cap)
        for key, cap in _nodes_surface_entries()
        if cap is not None and cap.startswith("pipelines")
    ]
    assert not leftovers, f"still on the pipelines family: {leftovers}"
