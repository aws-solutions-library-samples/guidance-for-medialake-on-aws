"""Unit tests for the dashboard route→permission mappings in the edge authorizer.

Covers every ``/dashboards/*`` route added to ``ROUTE_PERMISSIONS`` per the
dashboards permission table, including the platform carve-out: a tenant ``*:*``
(which grants every non-platform scope via the hierarchy wildcard) must NOT
satisfy ``platform.dashboards:manage``.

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


class TestDashboardRoutePermissions:
    """Every /dashboards route is mapped to its expected permission."""

    @pytest.mark.parametrize(
        "method,path,expected",
        [
            # Read routes
            ("GET", "dashboards", "dashboards:read"),
            ("GET", "dashboards/active", "dashboards:read"),
            ("GET", "dashboards/widgets/definitions", "dashboards:read"),
            ("GET", "dashboards/tenant-standard", "dashboards:read"),
            ("GET", "dashboards/tenant-standard/versions", "dashboards:read"),
            ("GET", "dashboards/platform-default", "dashboards:read"),
            ("GET", "dashboards/platform-default/versions", "dashboards:read"),
            ("GET", "dashboards/abc123", "dashboards:read"),
            # Create routes
            ("POST", "dashboards", "dashboards:create"),
            # Update routes
            ("PUT", "dashboards/abc123", "dashboards:update"),
            ("POST", "dashboards/abc123/set-default", "dashboards:update"),
            ("POST", "dashboards/reset", "dashboards:update"),
            ("POST", "dashboards/abc123/dismiss-update", "dashboards:update"),
            # Delete routes
            ("DELETE", "dashboards/abc123", "dashboards:delete"),
            # Tenant-standard management (dashboards:manage)
            ("PUT", "dashboards/tenant-standard", "dashboards:manage"),
            ("DELETE", "dashboards/tenant-standard", "dashboards:manage"),
            # Platform management (platform.dashboards:manage)
            ("PUT", "dashboards/platform-default", "platform.dashboards:manage"),
            ("PUT", "dashboards/widgets/definitions/workflow-status", "platform.dashboards:manage"),
        ],
    )
    def test_route_resolves_to_expected_permission(
        self, method: str, path: str, expected: str
    ) -> None:
        result = get_required_permission(method, path)
        assert result == expected, (
            f"({method}, {path!r}) resolved to {result!r}, expected {expected!r}"
        )

    def test_no_dashboard_routes_are_not_found(self) -> None:
        """No /dashboards route should resolve to NOT_FOUND (fail-closed 403)."""
        routes = [
            ("GET", "dashboards"),
            ("GET", "dashboards/active"),
            ("GET", "dashboards/widgets/definitions"),
            ("GET", "dashboards/tenant-standard"),
            ("GET", "dashboards/tenant-standard/versions"),
            ("GET", "dashboards/platform-default"),
            ("GET", "dashboards/platform-default/versions"),
            ("GET", "dashboards/some-uuid"),
            ("POST", "dashboards"),
            ("PUT", "dashboards/some-uuid"),
            ("DELETE", "dashboards/some-uuid"),
            ("POST", "dashboards/some-uuid/set-default"),
            ("POST", "dashboards/reset"),
            ("POST", "dashboards/some-uuid/dismiss-update"),
            ("PUT", "dashboards/tenant-standard"),
            ("DELETE", "dashboards/tenant-standard"),
            ("PUT", "dashboards/platform-default"),
            ("PUT", "dashboards/widgets/definitions/some-type"),
        ]
        for method, path in routes:
            result = get_required_permission(method, path)
            assert result != "NOT_FOUND", (
                f"({method}, {path!r}) resolved to NOT_FOUND — missing mapping"
            )


class TestPlatformDashboardsCarveOut:
    """Tenant ``*:*`` must NOT satisfy ``platform.dashboards:manage``.

    This is the platform carve-out: only an explicit ``platform.*:*`` or
    ``platform.dashboards:manage`` grant may pass, never the tenant wildcard.
    """

    def test_tenant_wildcard_does_not_grant_platform_dashboards(self) -> None:
        granted = ["*:*"]
        assert not permission_granted(granted, "platform.dashboards:manage")

    def test_platform_wildcard_grants_platform_dashboards(self) -> None:
        granted = ["platform.*:*"]
        assert permission_granted(granted, "platform.dashboards:manage")

    def test_explicit_platform_dashboards_grants(self) -> None:
        granted = ["platform.dashboards:manage"]
        assert permission_granted(granted, "platform.dashboards:manage")

    def test_tenant_wildcard_grants_tenant_dashboards_manage(self) -> None:
        """Tenant ``*:*`` DOES satisfy ``dashboards:manage`` (non-platform)."""
        granted = ["*:*"]
        assert permission_granted(granted, "dashboards:manage")

    def test_tenant_wildcard_grants_dashboards_read(self) -> None:
        granted = ["*:*"]
        assert permission_granted(granted, "dashboards:read")

    def test_tenant_wildcard_grants_dashboards_create(self) -> None:
        granted = ["*:*"]
        assert permission_granted(granted, "dashboards:create")

    def test_tenant_wildcard_grants_dashboards_update(self) -> None:
        granted = ["*:*"]
        assert permission_granted(granted, "dashboards:update")

    def test_tenant_wildcard_grants_dashboards_delete(self) -> None:
        granted = ["*:*"]
        assert permission_granted(granted, "dashboards:delete")
