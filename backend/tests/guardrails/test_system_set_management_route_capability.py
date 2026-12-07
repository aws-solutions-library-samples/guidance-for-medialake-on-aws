"""Guardrail: the system-set management routes stay mapped to a
registry-valid *tenant* capability at the edge — the layering is explicit.

AC #5 fixes the layering: the **edge** capability admits a tenant admin *to the
route* (unchanged — ``permissions:update`` / ``:delete`` / ``:restore``), and the
**domain-layer** platform-authority guard (AC #2) makes the system-vs-non-system
decision. A tenant admin therefore reaches the route but is denied ``403`` by the
domain guard on a system set. Two invariants this test locks:

  * the update / delete / restore routes resolve to the SAME tenant capabilities
    they mapped to before 3.3 (the edge did NOT gain a platform requirement — the
    edge does not know the target's ``is_system_set``);
  * no system-set management route is left UNMAPPED (fail-closed DENY preserved —
    ``get_required_permission`` never returns ``"NOT_FOUND"`` for these), and
    every required capability validates against the shared registry.

Mirrors the file-path load style of ``test_assignment_route_capability.py`` (the
route table lives in the authorizer tree and can't be imported as a package here).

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


_ROUTES = _load("route_permissions_system_set_mgmt", _ROUTE_PERMISSIONS)


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        # The edge admits a tenant admin to the route with a TENANT capability;
        # the domain guard (AC #2) makes the platform decision. The edge must NOT
        # require a platform.* capability here (it cannot see is_system_set).
        # NOTE: the update route is PATCH (`@app.patch("/permissions/<ps_id>")`);
        # only /restore is PUT (`@app.put("/permissions/<ps_id>/restore")`).
        ("PATCH", "permissions/system-viewer", "permissions:update"),
        ("DELETE", "permissions/system-editor", "permissions:delete"),
        ("PUT", "permissions/tenant-administrators/restore", "permissions:restore"),
    ],
)
def test_management_routes_map_to_tenant_capability_not_platform(method, path, expected):
    cap = _ROUTES.get_required_permission(method, path)
    assert cap == expected, (
        f"{method} {path} should map to the tenant capability {expected!r} at the edge "
        f"(the domain guard makes the system-vs-non-system decision), got {cap!r}."
    )
    # Explicitly assert the edge did NOT gain a platform requirement (AC #5).
    assert not cap.startswith("platform."), (
        "the edge must not require a platform.* capability for permission-set "
        "management — that decision belongs to the domain guard (AC #5 layering)."
    )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PATCH", "permissions/system-viewer"),
        ("DELETE", "permissions/system-editor"),
        ("PUT", "permissions/tenant-administrators/restore"),
    ],
)
def test_management_routes_are_never_unmapped(method, path):
    """Fail-closed preserved: no management route falls through to NOT_FOUND (DENY)."""
    cap = _ROUTES.get_required_permission(method, path)
    assert cap not in (None, "NOT_FOUND"), f"{method} {path} must be mapped (fail-closed)"
    validate_permission_string(cap)


def test_management_capabilities_validate_against_registry():
    for cap in ("permissions:update", "permissions:delete", "permissions:restore"):
        validate_permission_string(cap)
