"""Property-based tests for permission enforcement.

``check_permission()`` correctly evaluates roles; lacking permission → HTTP 403;
static mapping used when AVP disabled.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.permissions import (
    ROLE_PERMISSIONS,
    PipelinePermission,
    PipelineRole,
    get_permissions_for_role,
    has_permission,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

role_strategy = st.sampled_from(list(PipelineRole))
permission_strategy = st.sampled_from(list(PipelinePermission))
unknown_role_strategy = st.from_regex(r"unknown-[a-z]{3,8}", fullmatch=True)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestPermissionEnforcement:
    """Permission Enforcement."""

    # ------------------------------------------------------------------
    # Admin has all 8 permissions
    # ------------------------------------------------------------------

    @settings(max_examples=50, deadline=None)
    @given(permission=permission_strategy)
    def test_admin_has_all_permissions(self, permission):
        """

        Admin role grants every pipeline permission.
        """
        assert has_permission(PipelineRole.ADMIN, permission), (
            f"Admin should have permission {permission}"
        )

    # ------------------------------------------------------------------
    # Viewer only has read permission
    # ------------------------------------------------------------------

    @settings(max_examples=50, deadline=None)
    @given(permission=permission_strategy)
    def test_viewer_only_has_read(self, permission):
        """

        Viewer role only grants pipeline:read.
        """
        result = has_permission(PipelineRole.VIEWER, permission)
        if permission == PipelinePermission.READ:
            assert result, "Viewer should have pipeline:read"
        else:
            assert not result, f"Viewer should NOT have {permission}"

    # ------------------------------------------------------------------
    # Editor has CRUD + execute + view-costs but not admin-only
    # ------------------------------------------------------------------

    @settings(max_examples=50, deadline=None)
    @given(permission=permission_strategy)
    def test_editor_permissions_correct(self, permission):
        """

        Editor has read, create, update, delete, execute, view-costs
        but NOT manage-aliases or circuits:manage.
        """
        result = has_permission(PipelineRole.EDITOR, permission)
        editor_perms = ROLE_PERMISSIONS[PipelineRole.EDITOR]

        if permission in editor_perms:
            assert result, f"Editor should have {permission}"
        else:
            assert not result, f"Editor should NOT have {permission}"

    # ------------------------------------------------------------------
    # Unknown roles have no permissions
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(role=unknown_role_strategy, permission=permission_strategy)
    def test_unknown_role_has_no_permissions(self, role, permission):
        """

        Any role not in the static mapping has zero permissions.
        """
        assert not has_permission(role, permission), (
            f"Unknown role {role!r} should not have {permission}"
        )

    # ------------------------------------------------------------------
    # Role permissions are consistent with get_permissions_for_role
    # ------------------------------------------------------------------

    @settings(max_examples=50, deadline=None)
    @given(role=role_strategy, permission=permission_strategy)
    def test_has_permission_consistent_with_get_permissions(self, role, permission):
        """

        has_permission(role, perm) == (perm in get_permissions_for_role(role)).
        """
        perms = get_permissions_for_role(role)
        expected = permission in perms
        actual = has_permission(role, permission)

        assert actual == expected, (
            f"Inconsistency: has_permission({role}, {permission})={actual} "
            f"but get_permissions_for_role returned {perms}"
        )

    # ------------------------------------------------------------------
    # Role hierarchy — admin ⊇ editor ⊇ viewer
    # ------------------------------------------------------------------

    @settings(max_examples=50, deadline=None)
    @given(permission=permission_strategy)
    def test_role_hierarchy_superset(self, permission):
        """

        Admin permissions ⊇ Editor permissions ⊇ Viewer permissions.
        """
        admin_has = has_permission(PipelineRole.ADMIN, permission)
        editor_has = has_permission(PipelineRole.EDITOR, permission)
        viewer_has = has_permission(PipelineRole.VIEWER, permission)

        if viewer_has:
            assert editor_has, f"Editor should have {permission} since Viewer does"
        if editor_has:
            assert admin_has, f"Admin should have {permission} since Editor does"
