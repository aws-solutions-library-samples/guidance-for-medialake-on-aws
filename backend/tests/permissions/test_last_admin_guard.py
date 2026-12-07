"""Permissions refuses changes that would remove a tenant's last admin.

Admin is holding ``*:*`` by any route. Unassigning a set, archiving a set, and
editing a set so it no longer carries ``*:*`` can each take it away, so each
asks the shared tenant-admin directory first. Edits that keep ``*:*`` (or never
had it) do not ask.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from domain.models import PermissionSet, PrincipalType

from shared_utilities.tenant_admins import Change, LastAdminError
from tests.permissions.test_system_set_management import FakePermissionsRepository

T = "t1"


class _Admins:
    def __init__(self, *refused: Change) -> None:
        self.refused = set(refused)
        self.asked: list[Change] = []

    def guard(self, tenant_id: str, change: Change) -> None:
        assert tenant_id == T
        self.asked.append(change)
        if change in self.refused:
            raise LastAdminError(tenant_id)


def _service(admins: _Admins, *sets: PermissionSet):
    from domain.services import PermissionsService

    repo = FakePermissionsRepository()
    for ps in sets:
        repo.by_id[ps.permission_set_id] = ps
    repo.unassign_principal_permission_set = MagicMock()
    return PermissionsService(repository=repo, admins=admins), repo


def _set(ps_id: str, permissions: dict[str, bool]) -> PermissionSet:
    return PermissionSet(permission_set_id=ps_id, tenant_id=T, name=ps_id, permissions=permissions)


@pytest.fixture(autouse=True)
def _no_events():
    with patch("domain.services.publish_event"):
        yield


def test_unassigning_the_last_admin_route_is_refused():
    change = Change(assignment=("USER", "u1", "ps-root"))
    service, repo = _service(_Admins(change), _set("ps-root", {"*:*": True}))
    with pytest.raises(LastAdminError):
        service.unassign_principal(T, "ps-root", PrincipalType.USER, "u1")
    repo.unassign_principal_permission_set.assert_not_called()


def test_archiving_the_last_admin_set_is_refused():
    change = Change(permission_set="ps-root")
    service, repo = _service(_Admins(change), _set("ps-root", {"*:*": True}))
    with pytest.raises(LastAdminError):
        service.archive_permission_set(T, "ps-root", "actor")
    assert repo.by_id["ps-root"].status.value == "active"


def test_editing_away_the_wildcard_asks_and_can_be_refused():
    change = Change(permission_set="ps-root")
    service, repo = _service(_Admins(change), _set("ps-root", {"*:*": True}))
    with pytest.raises(LastAdminError):
        service.update_permission_set(T, "ps-root", None, None, {"assets:*": True}, "actor")
    assert repo.by_id["ps-root"].permissions == {"*:*": True}


def test_edits_that_keep_or_never_had_the_wildcard_do_not_ask():
    admins = _Admins()
    service, _ = _service(
        admins, _set("ps-root", {"*:*": True}), _set("ps-assets", {"assets:read": True})
    )
    service.update_permission_set(
        T, "ps-root", None, None, {"*:*": True, "assets:read": True}, "actor"
    )
    service.update_permission_set(T, "ps-assets", None, None, {"assets:*": True}, "actor")
    assert admins.asked == []
