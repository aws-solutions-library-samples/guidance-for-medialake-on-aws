"""Unit tests for pipeline permissions and auth decorator."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.permissions import (
    ROLE_PERMISSIONS,
    PipelinePermission,
    PipelineRole,
    get_permissions_for_role,
    has_permission,
)


class TestPipelinePermissions:
    """Unit tests for the static permission model."""

    def test_admin_has_every_permission(self):
        perms = get_permissions_for_role("admin")
        assert len(perms) == len(list(PipelinePermission))
        for p in PipelinePermission:
            assert has_permission("admin", p)

    def test_editor_permissions(self):
        perms = get_permissions_for_role("editor")
        assert len(perms) == 7
        assert has_permission("editor", "pipelines:read")
        assert has_permission("editor", "pipelines:create")
        assert has_permission("editor", "pipelines:update")
        assert has_permission("editor", "pipelines:delete")
        assert has_permission("editor", "pipelines:execute")
        assert has_permission("editor", "pipelines.costs:read")
        # An Editor debugs what they build, so raw log content is part of the job.
        assert has_permission("editor", "pipelines:read_logs")

    def test_viewer_cannot_read_log_content(self):
        """``pipelines:read`` must not imply ``pipelines:read_logs``.

        A Viewer sees status, timing and error class; log lines can disclose
        payload detail, so they are a separately grantable capability.
        """
        assert has_permission("viewer", "pipelines:read")
        assert not has_permission("viewer", "pipelines:read_logs")

    def test_editor_lacks_admin_only_permissions(self):
        assert not has_permission("editor", "pipelines.aliases:manage")
        assert not has_permission("editor", "pipelines.circuits:manage")

    def test_viewer_has_read_only(self):
        perms = get_permissions_for_role("viewer")
        assert perms == ["pipelines:read"]
        assert has_permission("viewer", "pipelines:read")
        assert not has_permission("viewer", "pipelines:create")
        assert not has_permission("viewer", "pipelines:execute")

    def test_unknown_role_has_no_permissions(self):
        assert get_permissions_for_role("unknown") == []
        assert not has_permission("unknown", "pipelines:read")

    def test_role_hierarchy_superset(self):
        viewer_perms = set(get_permissions_for_role("viewer"))
        editor_perms = set(get_permissions_for_role("editor"))
        admin_perms = set(get_permissions_for_role("admin"))

        assert viewer_perms.issubset(editor_perms)
        assert editor_perms.issubset(admin_perms)

    def test_all_permissions_are_strings(self):
        for role in PipelineRole:
            for perm in ROLE_PERMISSIONS[role]:
                assert isinstance(perm, str)
                assert perm.startswith("pipelines:") or perm.startswith("pipelines.")


class TestCheckPermissionDecorator:
    """Unit tests for the check_permission decorator."""

    def test_decorator_allows_admin(self):
        from pipelines.api.auth import check_permission

        mock_ctx = MagicMock()
        mock_ctx.role = "admin"
        mock_ctx.user_id = "user-1"
        mock_ctx.tenant_id = "tenant-1"
        # Isolate the ROLE path. A bare MagicMock returns a truthy object from
        # has_permission(), which would grant via the scope path and make this
        # test pass without exercising the role table at all.
        mock_ctx.has_permission.return_value = False
        mock_ctx.permissions = []

        @check_permission("pipelines:read")
        def my_handler():
            return {"status": "ok"}

        with patch("shared_utilities.get_current_context", return_value=mock_ctx):
            result = my_handler()
            assert result == {"status": "ok"}

    def test_decorator_denies_viewer_for_create(self):
        from pipelines.api.auth import check_permission

        mock_ctx = MagicMock()
        mock_ctx.role = "viewer"
        mock_ctx.user_id = "user-1"
        mock_ctx.tenant_id = "tenant-1"
        # Isolate the ROLE path — see the note in test_decorator_allows_admin.
        # Without this a bare MagicMock grants via the scope path and the
        # expected denial never happens.
        mock_ctx.has_permission.return_value = False
        mock_ctx.permissions = []

        @check_permission("pipelines:create")
        def my_handler():
            return {"status": "ok"}

        with patch("shared_utilities.get_current_context", return_value=mock_ctx):
            from aws_lambda_powertools.event_handler.exceptions import UnauthorizedError

            with pytest.raises(UnauthorizedError):
                my_handler()

    def test_decorator_defaults_to_viewer_when_no_role(self):
        from pipelines.api.auth import check_permission

        mock_ctx = MagicMock(spec=[])
        mock_ctx.user_id = "user-1"
        mock_ctx.tenant_id = "tenant-1"

        @check_permission("pipelines:create")
        def my_handler():
            return {"status": "ok"}

        with patch("shared_utilities.get_current_context", return_value=mock_ctx):
            from aws_lambda_powertools.event_handler.exceptions import UnauthorizedError

            with pytest.raises(UnauthorizedError):
                my_handler()
