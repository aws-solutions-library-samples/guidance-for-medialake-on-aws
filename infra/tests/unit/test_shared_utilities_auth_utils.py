"""Properties of the tenant and self-access guards in ``shared_utilities.auth_utils``.

Carried over from the retired ``tests/quarantine/test_shared_utilities_auth_utils.py``
(it imported ``require_admin`` and the context-based guards, all removed). The
example-based cases for these guards live in
``layers/shared-utilities/tests/test_auth_utils.py``; what that file lacks, and
this one keeps, is the property form: equal tenants never raise and different
tenants always raise, for any identifiers.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared_utilities.auth_utils import require_self_access, require_tenant_match
from shared_utilities.exceptions import ForbiddenError, TenantMismatchError

_ids = st.text(min_size=1, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_")


@settings(max_examples=50)
@given(tenant_id=_ids)
def test_the_same_tenant_never_raises(tenant_id: str) -> None:
    require_tenant_match(tenant_id, tenant_id)


@settings(max_examples=50)
@given(jwt_tenant=_ids, resource_tenant=_ids)
def test_different_tenants_always_raise(jwt_tenant: str, resource_tenant: str) -> None:
    if jwt_tenant == resource_tenant:
        return
    with pytest.raises(TenantMismatchError):
        require_tenant_match(jwt_tenant, resource_tenant)


@settings(max_examples=50)
@given(user_id=_ids)
def test_a_user_can_always_reach_their_own_resources(user_id: str) -> None:
    require_self_access(user_id, user_id)


@settings(max_examples=50)
@given(caller=_ids, target=_ids)
def test_another_users_resources_need_the_admin_scope(caller: str, target: str) -> None:
    if caller == target:
        return
    with pytest.raises(ForbiddenError):
        require_self_access(caller, target)
    # The admin scope (`*:*`) is the only bypass.
    require_self_access(caller, target, user_permissions=["*:*"])
