"""GET /permissions/tenant-admins — who the tenant's active administrators are.

Asked by services that must tell the administrators something (the notifications
bridges), so they need not read the Users, Permissions or Teams tables.
"""

from __future__ import annotations

import importlib
from unittest.mock import MagicMock, patch

import pytest

from tests.permissions.test_api_routes import _resolve

T = "t1"


class _Admins:
    def __init__(self, holders: set[str]) -> None:
        self._holders = holders
        self.asked: list[str] = []

    def holders(self, tenant_id: str) -> set[str]:
        self.asked.append(tenant_id)
        return self._holders


@pytest.fixture
def app():
    import handler as handler_module

    mod = importlib.import_module("routes.list_tenant_admins")
    ctx = MagicMock()
    ctx.tenant_id = T
    with patch.object(mod, "get_current_context", return_value=ctx):
        yield handler_module.app, mod


def test_it_lists_the_callers_tenants_administrators_sorted(app):
    handler_app, mod = app
    admins = _Admins({"u-b", "u-a"})
    with patch.object(mod, "tenant_admins_or_none", return_value=admins):
        status, body, _ = _resolve(handler_app, "GET", "/permissions/tenant-admins")
    assert status == 200
    assert body["data"]["userIds"] == ["u-a", "u-b"]
    assert admins.asked == [T]


def test_a_tenant_without_administrators_is_an_empty_list_not_an_error(app):
    handler_app, mod = app
    with patch.object(mod, "tenant_admins_or_none", return_value=_Admins(set())):
        status, body, _ = _resolve(handler_app, "GET", "/permissions/tenant-admins")
    assert (status, body["data"]["userIds"]) == (200, [])


def test_a_missing_directory_is_a_503_so_a_caller_retries(app):
    handler_app, mod = app
    with patch.object(mod, "tenant_admins_or_none", return_value=None):
        status, _, _ = _resolve(handler_app, "GET", "/permissions/tenant-admins")
    assert status == 503


def test_the_static_path_wins_over_the_permission_set_wildcard(app):
    handler_app, mod = app
    with patch.object(mod, "tenant_admins_or_none", return_value=_Admins({"u1"})):
        _, body, _ = _resolve(handler_app, "GET", "/permissions/tenant-admins")
    assert "userIds" in body["data"]
