"""Guardrail: the permission-set assignment routes are mapped
to a registry-valid capability at the edge.

Before this story the assign/unassign routes were **unmapped** in
``route_permissions.py`` → ``get_required_permission`` returned ``"NOT_FOUND"``
→ the authorizer fail-closed to DENY, so team assignment was itself unreachable
through the edge. This test asserts:

  * the user + team assign/unassign routes now resolve to the dedicated
    ``permissions.assignments:add`` / ``:remove`` capability;
  * the list routes resolve to a read capability (never NOT_FOUND);
  * every capability the assignment routes require validates against the shared
    registry (so it can actually be granted).

Loaded by file path (the modules live in the authorizer tree and cannot be
imported as a package here), mirroring the other guardrails.
"""

from __future__ import annotations

import importlib.util
import pathlib
from types import ModuleType

import pytest

from tests.guardrails._permissions_domain import load_validation

validate_permission_string = load_validation().validate_permission_string

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_ROUTE_PERMISSIONS = REPO_ROOT / "backend/src/auth/custom_authorizer/route_permissions.py"


def _load(name: str, path: pathlib.Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ROUTES = _load("route_permissions_assign", _ROUTE_PERMISSIONS)


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("POST", "permissions/abc/users", "permissions.assignments:add"),
        ("DELETE", "permissions/abc/users/u1", "permissions.assignments:remove"),
        ("POST", "permissions/abc/teams", "permissions.assignments:add"),
        ("DELETE", "permissions/abc/teams/Editors", "permissions.assignments:remove"),
    ],
)
def test_assignment_routes_require_the_dedicated_capability(method, path, expected):
    assert _ROUTES.get_required_permission(method, path) == expected


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "permissions/abc/users"),
        ("GET", "permissions/abc/teams"),
    ],
)
def test_assignment_list_routes_are_mapped_and_not_denied(method, path):
    cap = _ROUTES.get_required_permission(method, path)
    assert cap not in (None, "NOT_FOUND"), f"{method} {path} must be mapped to a read capability"
    validate_permission_string(cap)


def test_previously_unmapped_team_routes_are_now_reachable():
    """The team assign/unassign routes were unmapped (→ DENY) before 3.2."""
    assert _ROUTES.get_required_permission("POST", "permissions/x/teams") != "NOT_FOUND"
    assert _ROUTES.get_required_permission("DELETE", "permissions/x/teams/T") != "NOT_FOUND"


def test_assignment_capabilities_validate_against_registry():
    for cap in ("permissions.assignments:add", "permissions.assignments:remove"):
        validate_permission_string(cap)
