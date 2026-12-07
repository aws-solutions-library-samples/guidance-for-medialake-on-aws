"""Tests for the tenant-membership dual-path authorization gate.

``require_platform_or_tenant_admin`` is the security core of tenant-scoped member
management: a platform admin may manage ANY tenant's members; a tenant admin may
manage ONLY their own tenant's members; a tenant admin must never reach another
tenant's members (tenant isolation). All checks route through the shared
``permission_granted`` matcher so the platform carve-out is honored.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# The shared layer is importable directly.
_LAYER = str(Path(__file__).resolve().parents[2].parent / "layers" / "shared-utilities" / "python")
if _LAYER not in sys.path:
    sys.path.insert(0, _LAYER)

from shared_utilities.auth_utils import require_platform_or_tenant_admin  # noqa: E402
from shared_utilities.exceptions import ForbiddenError  # noqa: E402
from shared_utilities.permissions import permission_granted  # noqa: E402


class _Ctx:
    """Minimal RequestContext stand-in with the matcher-backed has_permission."""

    def __init__(self, scopes: list[str], tenant_id: str | None) -> None:
        self._scopes = scopes
        self.tenant_id = tenant_id

    def has_permission(self, permission: str) -> bool:
        return permission_granted(self._scopes, permission)


PLATFORM = {"platform_scope": "platform.members:write", "tenant_scope": "members:write"}


def _gate(ctx, path_tenant):
    require_platform_or_tenant_admin(ctx, path_tenant, **PLATFORM)


class TestPlatformPath:
    def test_platform_admin_manages_any_tenant(self):
        # default-tenant platform admin: *:* + platform.*:*
        ctx = _Ctx(["*:*", "platform.*:*"], "default")
        _gate(ctx, "some-other-tenant")  # no raise — cross-tenant allowed

    def test_explicit_platform_members_write_manages_any_tenant(self):
        ctx = _Ctx(["platform.members:write"], "tenant-a")
        _gate(ctx, "tenant-b")  # no raise


class TestTenantAdminPath:
    def test_tenant_admin_manages_own_tenant(self):
        ctx = _Ctx(["*:*"], "tenant-a")  # tenant admin (no platform scope)
        _gate(ctx, "tenant-a")  # no raise — own tenant

    def test_tenant_admin_denied_other_tenant(self):
        ctx = _Ctx(["*:*"], "tenant-a")
        with pytest.raises(ForbiddenError):
            _gate(ctx, "tenant-b")  # cross-tenant → DENY (tenant isolation)

    def test_explicit_members_write_own_tenant(self):
        ctx = _Ctx(["members:write"], "tenant-a")
        _gate(ctx, "tenant-a")

    def test_explicit_members_write_denied_other_tenant(self):
        ctx = _Ctx(["members:write"], "tenant-a")
        with pytest.raises(ForbiddenError):
            _gate(ctx, "tenant-b")


class TestDenials:
    def test_no_relevant_scope_denied(self):
        ctx = _Ctx(["assets:read"], "tenant-a")
        with pytest.raises(ForbiddenError):
            _gate(ctx, "tenant-a")

    def test_tenant_star_never_satisfies_platform_scope(self):
        # Carve-out: a tenant *:* must NOT grant platform.members:write, so a
        # tenant admin can only ever succeed on their OWN tenant, never cross.
        ctx = _Ctx(["*:*"], "tenant-a")
        assert ctx.has_permission("platform.members:write") is False
        with pytest.raises(ForbiddenError):
            _gate(ctx, "tenant-b")

    def test_missing_tenant_id_denies_tenant_path(self):
        # A caller with no active tenant can't use the tenant-admin path.
        ctx = _Ctx(["*:*"], None)
        with pytest.raises(ForbiddenError):
            _gate(ctx, "tenant-a")

    def test_read_gate_independent_of_write(self):
        # A read-only tenant admin (members:read) passes read but not write.
        read_ctx = _Ctx(["members:read"], "tenant-a")
        require_platform_or_tenant_admin(
            read_ctx,
            "tenant-a",
            platform_scope="platform.members:read",
            tenant_scope="members:read",
        )
        with pytest.raises(ForbiddenError):
            require_platform_or_tenant_admin(
                read_ctx,
                "tenant-a",
                platform_scope="platform.members:write",
                tenant_scope="members:write",
            )
