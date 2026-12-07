"""Tests for GET /tenants/{id}/summary endpoint.

Covers:
  1. Returns 403 when caller is not platform admin
  2. Returns 404 when tenant doesn't exist
  3. Returns correct summary with user count, team count, and status
  4. Handles DynamoDB errors gracefully

"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# The tenants route modules use bare-name imports like ``from handler import app``
# (matching the Lambda runtime where the handler root IS backend/src/tenants/api).
# Put that directory on sys.path so ``tenants.api.routes.get_tenant_summary`` can
# be imported from this test context.
_tenants_api = str(Path(__file__).resolve().parents[2] / "src" / "tenants" / "api")
if _tenants_api not in sys.path:
    sys.path.insert(0, _tenants_api)

# Pre-import the route submodule so patch("tenants.api.routes.get_tenant_summary.X")
# can resolve the attribute. Without this eager import, Python only imports the
# package ``tenants.api.routes`` and does not auto-load submodules, so patch
# lookups fail with AttributeError.
importlib.import_module("tenants.api.routes.get_tenant_summary")


# ---------------------------------------------------------------------------
# Mock shared_utilities before importing the route module
# ---------------------------------------------------------------------------


class _FakeForbiddenError(Exception):
    """Stand-in for shared_utilities.exceptions.ForbiddenError."""

    pass


class _FakeContext:
    """Minimal RequestContext stub.

    ``is_admin=True`` means a platform operator (``platform.*:*``); False means
    a tenant admin (``*:*``), which must not see another tenant's summary.
    """

    def __init__(self, *, is_admin: bool = True, tenant_id: str = "t-caller", permissions=None):
        if permissions is None:
            permissions = ["platform.*:*"] if is_admin else ["*:*"]
        self.permissions = permissions
        self.is_admin = "*:*" in permissions
        self.tenant_id = tenant_id
        self.user_id = "u-admin"

    def has_permission(self, permission: str) -> bool:
        from shared_utilities.permissions import permission_granted

        return permission_granted(self.permissions, permission)


def _build_mock_shared_utils(ctx: _FakeContext):
    """Return a dict of mock functions for shared_utilities."""
    return {
        "get_current_context": MagicMock(return_value=ctx),
        "json_response": lambda data, **kw: {
            "statusCode": kw.get("status_code", 200),
            "body": data,
        },
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGetTenantSummaryForbidden:
    """Returns 403 when caller is not platform admin."""

    def test_returns_403_for_non_admin(self):
        ctx = _FakeContext(is_admin=False)
        mocks = _build_mock_shared_utils(ctx)

        with (
            patch.dict(
                os.environ,
                {
                    "TENANTS_TABLE_NAME": "t-table",
                    "USERS_TABLE_NAME": "u-table",
                    "TEAMS_TABLE_NAME": "tm-table",
                },
            ),
            patch("shared_utilities.get_current_context", mocks["get_current_context"]),
            patch("shared_utilities.json_response", mocks["json_response"]),
        ):
            # We need to test the route function logic directly.
            # The route raises ForbiddenError when not admin.
            from shared_utilities.exceptions import ForbiddenError

            # Build a minimal mock of the route's dependencies
            mock_tenant_repo = MagicMock()
            mock_member_repo = MagicMock()
            mock_teams_repo = MagicMock()

            with (
                patch(
                    "tenants.api.routes.get_tenant_summary.get_current_context",
                    mocks["get_current_context"],
                ),
                patch("tenants.api.routes.get_tenant_summary.repository", mock_tenant_repo),
                patch("tenants.api.routes.get_tenant_summary.member_repository", mock_member_repo),
                patch(
                    "tenants.api.routes.get_tenant_summary.teams_count_repository", mock_teams_repo
                ),
            ):
                from tenants.api.routes.get_tenant_summary import get_tenant_summary

                with pytest.raises(ForbiddenError, match="Platform admin access required"):
                    get_tenant_summary("t-123")


class TestGetTenantSummaryNotFound:
    """Returns 404 when tenant doesn't exist."""

    def test_returns_404_for_missing_tenant(self):
        ctx = _FakeContext(is_admin=True)
        mocks = _build_mock_shared_utils(ctx)

        mock_tenant_repo = MagicMock()
        mock_tenant_repo.get_tenant.return_value = None

        with (
            patch(
                "tenants.api.routes.get_tenant_summary.get_current_context",
                mocks["get_current_context"],
            ),
            patch("tenants.api.routes.get_tenant_summary.repository", mock_tenant_repo),
            patch("tenants.api.routes.get_tenant_summary.member_repository", MagicMock()),
            patch("tenants.api.routes.get_tenant_summary.teams_count_repository", MagicMock()),
        ):
            from aws_lambda_powertools.event_handler.exceptions import NotFoundError

            from tenants.api.routes.get_tenant_summary import get_tenant_summary

            with pytest.raises(NotFoundError):
                get_tenant_summary("t-nonexistent")


class TestGetTenantSummarySuccess:
    """Returns correct summary with user count, team count, and status."""

    def test_returns_correct_summary(self):
        ctx = _FakeContext(is_admin=True)
        mocks = _build_mock_shared_utils(ctx)

        # Repository returns a Tenant domain model, not a dict
        from domain.models import Tenant, TenantStatus

        mock_tenant_repo = MagicMock()
        mock_tenant_repo.get_tenant.return_value = Tenant(
            tenant_id="t-acme",
            name="Acme Corp",
            status=TenantStatus.ACTIVE,
        )

        mock_member_repo = MagicMock()
        mock_member_repo.count_members.return_value = 42

        mock_teams_repo = MagicMock()
        mock_teams_repo.count_teams.return_value = 5

        with (
            patch(
                "tenants.api.routes.get_tenant_summary.get_current_context",
                mocks["get_current_context"],
            ),
            patch("tenants.api.routes.get_tenant_summary.json_response", mocks["json_response"]),
            patch("tenants.api.routes.get_tenant_summary.repository", mock_tenant_repo),
            patch("tenants.api.routes.get_tenant_summary.member_repository", mock_member_repo),
            patch("tenants.api.routes.get_tenant_summary.teams_count_repository", mock_teams_repo),
        ):
            from tenants.api.routes.get_tenant_summary import get_tenant_summary

            result = get_tenant_summary("t-acme")

            assert result["body"]["tenantId"] == "t-acme"
            assert result["body"]["name"] == "Acme Corp"
            assert result["body"]["status"] == "active"
            assert result["body"]["userCount"] == 42
            assert result["body"]["teamCount"] == 5

            mock_member_repo.count_members.assert_called_once_with("t-acme")
            mock_teams_repo.count_teams.assert_called_once_with("t-acme")


class TestGetTenantSummaryNullRepositories:
    """Handles gracefully when member/teams repositories are None."""

    def test_returns_zero_counts_when_repos_are_none(self):
        ctx = _FakeContext(is_admin=True)
        mocks = _build_mock_shared_utils(ctx)

        from domain.models import Tenant, TenantStatus

        mock_tenant_repo = MagicMock()
        mock_tenant_repo.get_tenant.return_value = Tenant(
            tenant_id="t-acme",
            name="Acme Corp",
            status=TenantStatus.ACTIVE,
        )

        with (
            patch(
                "tenants.api.routes.get_tenant_summary.get_current_context",
                mocks["get_current_context"],
            ),
            patch("tenants.api.routes.get_tenant_summary.json_response", mocks["json_response"]),
            patch("tenants.api.routes.get_tenant_summary.repository", mock_tenant_repo),
            patch("tenants.api.routes.get_tenant_summary.member_repository", None),
            patch("tenants.api.routes.get_tenant_summary.teams_count_repository", None),
        ):
            from tenants.api.routes.get_tenant_summary import get_tenant_summary

            result = get_tenant_summary("t-acme")

            assert result["body"]["userCount"] == 0
            assert result["body"]["teamCount"] == 0


class TestPlatformScopeGate:
    """The handler checks the platform scope, not ``is_admin``."""

    def _call(self, ctx):
        with (
            patch("tenants.api.routes.get_tenant_summary.get_current_context", return_value=ctx),
            patch("tenants.api.routes.get_tenant_summary.repository") as repo,
            patch("tenants.api.routes.get_tenant_summary.member_repository", None),
            patch("tenants.api.routes.get_tenant_summary.teams_count_repository", None),
            patch(
                "tenants.api.routes.get_tenant_summary.json_response",
                side_effect=lambda data, **kw: data,
            ),
        ):
            repo.get_tenant.return_value = MagicMock(tenant_id="t-123", name="T", status="active")
            from tenants.api.routes.get_tenant_summary import get_tenant_summary

            return get_tenant_summary("t-123")

    def test_operator_who_is_not_tenant_admin_gets_the_summary(self):
        assert self._call(_FakeContext(permissions=["platform.tenants:read"])) is not None

    def test_tenant_admin_is_refused(self):
        from shared_utilities.exceptions import ForbiddenError

        with pytest.raises(ForbiddenError):
            self._call(_FakeContext(permissions=["*:*"]))
