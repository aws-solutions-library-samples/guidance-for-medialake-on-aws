"""Property tests for the platform self-escalation guard.

Drives the REAL guard (``PermissionsService._enforce_platform_assignment_guard``)
and the REAL shared matcher — no re-implementation. The invariant under test:

  For ANY permission set that grants at least one ``platform`` / ``platform.*``
  capability, an assigner who does NOT hold that capability is ALWAYS denied
  (``ForbiddenError``); a tenant ``*:*`` wildcard never rescues them.

Complements the route-level tests in ``test_principal_assignment.py``.
"""

from __future__ import annotations

import pytest
from domain.models import PermissionSet
from domain.services import PermissionsService, _is_platform_scope
from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.exceptions import ForbiddenError

# A few concrete platform capabilities drawn from the registry.
_PLATFORM_CAPS = st.sampled_from(
    [
        "platform:read",
        "platform.tenants:read",
        "platform.tenants:create",
        "platform.tenants:update",
        "platform.members:write",
        "platform.*:*",
    ]
)

# Non-platform capabilities that must never rescue a platform requirement.
_NON_PLATFORM_SCOPES = st.lists(
    st.sampled_from(["*:*", "*:read", "assets:*", "assets:read", "collections:list", "teams:*"]),
    max_size=5,
)


def _ps_with(platform_cap: str) -> PermissionSet:
    return PermissionSet(
        permission_set_id="ps-prop",
        tenant_id="t",
        name="prop",
        description="",
        permissions={platform_cap: True, "assets:read": True},
    )


@settings(max_examples=200, deadline=None)
@given(platform_cap=_PLATFORM_CAPS, assigner_scopes=_NON_PLATFORM_SCOPES)
def test_platform_set_always_denies_assigner_lacking_the_scope(platform_cap, assigner_scopes):
    """Assigner holding only non-platform scopes (incl. ``*:*``) → always denied."""
    ps = _ps_with(platform_cap)
    with pytest.raises(ForbiddenError):
        PermissionsService._enforce_platform_assignment_guard(ps, assigner_scopes)


@settings(max_examples=100, deadline=None)
@given(platform_cap=_PLATFORM_CAPS)
def test_assigner_holding_matching_platform_grant_passes(platform_cap):
    """Holding the exact platform capability (or ``platform.*:*``) → allowed."""
    ps = _ps_with(platform_cap)
    # An explicit platform-prefixed grant satisfies the requirement.
    PermissionsService._enforce_platform_assignment_guard(ps, ["platform.*:*", platform_cap])


@settings(max_examples=100, deadline=None)
@given(scopes=_NON_PLATFORM_SCOPES)
def test_non_platform_set_never_denied(scopes):
    """A set with no platform capability passes regardless of assigner scopes."""
    ps = PermissionSet(
        permission_set_id="ps-basic",
        tenant_id="t",
        name="basic",
        description="",
        permissions={"assets:read": True, "collections:list": True},
    )
    PermissionsService._enforce_platform_assignment_guard(ps, scopes)


def test_is_platform_scope_detection():
    assert _is_platform_scope("platform:read")
    assert _is_platform_scope("platform.tenants:create")
    assert _is_platform_scope("platform.*:*")
    assert not _is_platform_scope("assets:read")
    assert not _is_platform_scope("*:*")
    assert not _is_platform_scope("malformed-no-colon")
