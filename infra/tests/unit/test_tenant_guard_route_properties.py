"""Property-based tests for tenant guard route-level enforcement.

**Tenant Guard Route-Level Enforcement** — for any pair of JWT
tenant_id and resource tenant_id, allow iff equal, raise TenantMismatchError
otherwise.

"""

from __future__ import annotations

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from shared_utilities.exceptions import TenantMismatchError
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)
from shared_utilities.tenant_guard import (
    enforce_tenant_isolation,
    reset_allowlist,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

tenant_id_strategy = st.text(
    min_size=1,
    max_size=50,
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_guarded_handler():
    """Return a decorated handler that extracts tenant_id from kwargs."""

    @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
    def handler(tenant_id: str) -> str:
        return f"ok:{tenant_id}"

    return handler


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestTenantGuardRouteEnforcement:
    """Tenant Guard Route-Level Enforcement."""

    def setup_method(self) -> None:
        clear_request_context()
        reset_allowlist()

    def teardown_method(self) -> None:
        clear_request_context()
        reset_allowlist()

    @settings(max_examples=100)
    @given(tenant_id=tenant_id_strategy)
    def test_equal_tenants_allow_request(self, tenant_id: str) -> None:
        """For any tenant_id, when JWT tenant equals resource tenant the
        handler executes successfully.

        """
        set_request_context(RequestContext(tenant_id=tenant_id, user_id="u-test"))
        handler = _make_guarded_handler()

        result = handler(tenant_id=tenant_id)

        assert result == f"ok:{tenant_id}"

    @settings(max_examples=100)
    @given(jwt_tenant=tenant_id_strategy, resource_tenant=tenant_id_strategy)
    def test_different_tenants_raise_mismatch(self, jwt_tenant: str, resource_tenant: str) -> None:
        """For any pair where JWT tenant != resource tenant, a
        TenantMismatchError is raised.

        """
        assume(jwt_tenant != resource_tenant)

        set_request_context(RequestContext(tenant_id=jwt_tenant, user_id="u-test"))
        handler = _make_guarded_handler()

        with pytest.raises(TenantMismatchError) as exc_info:
            handler(tenant_id=resource_tenant)

        assert exc_info.value.status_code == 403
        assert exc_info.value.error_code == "TENANT_MISMATCH"

    @settings(max_examples=100)
    @given(jwt_tenant=tenant_id_strategy, resource_tenant=tenant_id_strategy)
    def test_allow_iff_equal(self, jwt_tenant: str, resource_tenant: str) -> None:
        """For any pair of tenant IDs, the decorator allows iff equal and
        raises TenantMismatchError otherwise — the core biconditional property.

        """
        set_request_context(RequestContext(tenant_id=jwt_tenant, user_id="u-test"))
        handler = _make_guarded_handler()

        if jwt_tenant == resource_tenant:
            result = handler(tenant_id=resource_tenant)
            assert result == f"ok:{resource_tenant}"
        else:
            with pytest.raises(TenantMismatchError):
                handler(tenant_id=resource_tenant)
