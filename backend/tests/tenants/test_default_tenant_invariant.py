"""Domain-level guards for the "always a tenant" invariant.

The default tenant (``is_default=true``) is the structural guarantee that the
platform can never reach a zero-tenant state. These tests lock the
pure-domain lifecycle guards that forbid deleting or deactivating it:

    can_delete_tenant     — False for the default tenant
    can_deactivate_tenant — False for the default tenant

The API routes (manage_tenants.delete_tenant / deactivate_tenant / reactivate_tenant)
return ``CANNOT_DELETE_DEFAULT_TENANT`` off the same ``is_default`` flag (the
canonical code, reconciled from the former ``DEFAULT_TENANT_IMMUTABLE``). These domain guards remain the load-bearing check; the route
boundary is covered by the handler-level tests in ``test_api_routes.py``.
"""

from __future__ import annotations

from domain.models import Tenant, TenantStatus  # type: ignore[import-not-found]
from domain.services import (  # type: ignore[import-not-found]
    can_deactivate_tenant,
    can_delete_tenant,
)


def _tenant(*, is_default: bool, status: TenantStatus = TenantStatus.ACTIVE) -> Tenant:
    return Tenant(
        tenant_id="default" if is_default else "t-other",
        name="Default Organization" if is_default else "Other Org",
        status=status,
        is_default=is_default,
    )


class TestDefaultTenantCannotBeDeleted:
    """AC #3 — the default tenant cannot be deleted."""

    def test_default_tenant_cannot_be_deleted(self):
        assert can_delete_tenant(_tenant(is_default=True)) is False

    def test_non_default_tenant_can_be_deleted(self):
        assert can_delete_tenant(_tenant(is_default=False)) is True


class TestDefaultTenantCannotBeDeactivated:
    """The default tenant cannot be deactivated."""

    def test_default_tenant_cannot_be_deactivated(self):
        assert can_deactivate_tenant(_tenant(is_default=True)) is False

    def test_active_non_default_tenant_can_be_deactivated(self):
        assert can_deactivate_tenant(_tenant(is_default=False)) is True

    def test_default_tenant_cannot_be_deactivated_even_when_active(self):
        # Redundant-but-explicit: even a perfectly healthy active default tenant
        # must never be deactivatable — is_default is the hard guard.
        tenant = _tenant(is_default=True, status=TenantStatus.ACTIVE)
        assert can_deactivate_tenant(tenant) is False
