"""Who the server lets through to the routes behind the Assign screen.

The screen creates the one-grant set (``POST /permissions``), assigns it
(``POST /permissions/<id>/teams|users``) and takes it away (``DELETE``). The frontend hides the
screen; these are the checks that refuse everyone else.
"""

import pytest
from shared_utilities.system_permission_sets import (
    SYSTEM_EDITOR_ID,
    SYSTEM_PERMISSION_SETS,
    SYSTEM_VIEWER_ID,
    TENANT_ADMINISTRATORS_ID,
)

from permissions import permission_granted
from route_permissions import get_required_permission

ROUTES = [
    ("POST", "permissions", "permissions:create"),
    ("POST", "permissions/ps-1/teams", "permissions.assignments:add"),
    ("POST", "permissions/ps-1/users", "permissions.assignments:add"),
    ("DELETE", "permissions/ps-1/teams/team-a", "permissions.assignments:remove"),
    ("DELETE", "permissions/ps-1/users/user-a", "permissions.assignments:remove"),
    ("GET", "permissions", "permissions:list"),
]


def _granted(set_id: str) -> list[str]:
    return [k for k, v in SYSTEM_PERMISSION_SETS[set_id]["permissions"].items() if v]


@pytest.mark.parametrize(("method", "path", "required"), ROUTES)
def test_each_route_requires_its_permission(method: str, path: str, required: str) -> None:
    assert get_required_permission(method, path) == required


@pytest.mark.parametrize(("method", "path", "required"), ROUTES)
def test_a_tenant_administrator_is_let_through(method: str, path: str, required: str) -> None:
    assert permission_granted(_granted(TENANT_ADMINISTRATORS_ID), required) is True


@pytest.mark.parametrize("set_id", [SYSTEM_VIEWER_ID, SYSTEM_EDITOR_ID])
@pytest.mark.parametrize(
    "required",
    ["permissions:create", "permissions.assignments:add", "permissions.assignments:remove"],
)
def test_viewers_and_editors_are_refused_the_write_routes(set_id: str, required: str) -> None:
    assert permission_granted(_granted(set_id), required) is False


def test_the_platform_wildcard_is_refused_the_tenant_write_routes() -> None:
    assert permission_granted(["platform.*:*"], "permissions:create") is False
