"""Who may reverse or remove governed entity records.

Match-exclusion create/remove and face/evidence removal change what the platform
believes about a person. They are Admin-only: the Admin set grants them through the
tenant wildcard, and neither the Viewer nor the Editor set holds them. Every route is
mapped to the permission the sets are checked against.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from route_permissions import get_required_permission  # noqa: E402

from permissions import permission_granted  # noqa: E402
from shared_utilities.system_permission_sets import (  # noqa: E402
    PLATFORM_OPERATORS_ID,
    SYSTEM_EDITOR_ID,
    SYSTEM_VIEWER_ID,
    TENANT_ADMINISTRATORS_ID,
    build_system_permission_sets,
)

ADMIN_ONLY = [
    "entities.match-exclusions:create",
    "entities.match-exclusions:remove",
    "entities.faces:remove",
    "entities.evidence:remove",
    "entities:purge",
]

ROUTES = [
    ("POST", "entities/match-exclusions", "entities.match-exclusions:create"),
    ("DELETE", "entities/match-exclusions/a/b", "entities.match-exclusions:remove"),
    ("GET", "entities/match-exclusions", "entities.match-exclusions:read"),
    ("DELETE", "entities/e1/faces/f1", "entities.faces:remove"),
    ("DELETE", "entities/e1/evidence/face/k1", "entities.evidence:remove"),
]


def _granted(set_id: str, *, default_tenant: bool = False) -> list[str]:
    sets = build_system_permission_sets(is_default=default_tenant)
    return [name for name, on in sets[set_id]["permissions"].items() if on]


@pytest.mark.parametrize("permission", ADMIN_ONLY)
def test_admin_holds_every_governed_removal(permission):
    assert permission_granted(_granted(TENANT_ADMINISTRATORS_ID), permission)


@pytest.mark.parametrize("permission", ADMIN_ONLY)
@pytest.mark.parametrize("set_id", [SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID])
def test_viewer_and_editor_never_hold_them(set_id, permission):
    assert not permission_granted(_granted(set_id), permission)


@pytest.mark.parametrize("permission", ADMIN_ONLY)
def test_the_platform_operator_set_does_not_reach_tenant_records(permission):
    assert not permission_granted(_granted(PLATFORM_OPERATORS_ID, default_tenant=True), permission)


@pytest.mark.parametrize(("method", "path", "permission"), ROUTES)
def test_each_route_requires_its_permission(method, path, permission):
    assert get_required_permission(method, path) == permission


def test_editors_can_still_read_exclusions_but_not_change_them():
    editor = _granted(SYSTEM_EDITOR_ID)
    assert permission_granted(editor, "entities.match-exclusions:read")
    assert not permission_granted(editor, "entities.match-exclusions:create")
    assert not permission_granted(editor, "entities.match-exclusions:remove")


def test_editors_restore_from_trash_but_do_not_purge():
    editor = _granted(SYSTEM_EDITOR_ID)
    assert permission_granted(editor, "entities:restore")
    assert not permission_granted(editor, "entities:purge")
