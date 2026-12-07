"""Collections domain — models, permission ladder, and the capability matrix.

The capability matrix is the record-level half of the ownership/sharing model.
The load-bearing invariant these tests pin: **a shared admin can do everything
except delete / transfer ownership** — delete is reserved for the user owner,
the owning team's Owner/Admin, or a tenant admin.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[2] / "src" / "collections")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.errors import (  # noqa: E402
    BatchSizeExceededError,
    CollectionValidationError,
    HierarchyCycleError,
    MaxDepthExceededError,
)
from domain.models import (  # noqa: E402
    Collection,
    MembershipType,
    ShareGrant,
    SharePermission,
    permission_at_least,
)
from domain.validation import (  # noqa: E402
    can_delete,
    can_edit,
    can_read,
    can_share,
    can_transfer_ownership,
    can_write_contents,
    validate_batch_size,
    validate_depth,
    validate_name,
    validate_no_cycle,
    validate_ownership,
    validate_rule_conditions,
)

TENANT = "tenant-1"
OWNER = "user-owner"
OTHER = "user-other"
TEAM = "team-1"


def _collection(**overrides) -> Collection:
    base = {
        "tenant_id": TENANT,
        "collection_id": "coll-1",
        "name": "Q4 Campaign",
        "owner_id": OWNER,
    }
    base.update(overrides)
    return Collection(**base)


def _grant(permission: str) -> ShareGrant:
    return ShareGrant(permission=permission, shared_by=OWNER, shared_at="2026-01-01T00:00:00Z")


# --- permission ladder -----------------------------------------------------


class TestPermissionLadder:
    def test_higher_permission_confers_lower(self):
        assert permission_at_least(SharePermission.ADMIN.value, SharePermission.VIEWER.value)
        assert permission_at_least(SharePermission.EDITOR.value, SharePermission.CONTRIBUTOR.value)
        assert permission_at_least(SharePermission.VIEWER.value, SharePermission.VIEWER.value)

    def test_lower_permission_does_not_confer_higher(self):
        assert not permission_at_least(SharePermission.VIEWER.value, SharePermission.EDITOR.value)
        assert not permission_at_least(
            SharePermission.CONTRIBUTOR.value, SharePermission.ADMIN.value
        )

    def test_unknown_permission_fails_closed(self):
        assert not permission_at_least("superuser", SharePermission.VIEWER.value)
        assert not permission_at_least(SharePermission.ADMIN.value, "nonsense")


# --- ownership -------------------------------------------------------------


class TestOwnership:
    def test_user_owner_is_valid(self):
        validate_ownership(OWNER, None)

    def test_team_owner_is_valid(self):
        validate_ownership(None, TEAM)

    def test_both_owners_rejected(self):
        with pytest.raises(CollectionValidationError):
            validate_ownership(OWNER, TEAM)

    def test_no_owner_rejected(self):
        with pytest.raises(CollectionValidationError):
            validate_ownership(None, None)

    def test_depth_is_derived_from_ancestors(self):
        assert _collection().depth == 0
        assert _collection(ancestor_ids=["a", "b"]).depth == 2


# --- capability matrix: user-owned ----------------------------------------


class TestUserOwnedCapabilities:
    def test_owner_has_everything(self):
        c = _collection()
        for check in (can_read, can_write_contents, can_edit, can_share, can_delete):
            assert check(c, OWNER), check.__name__

    def test_stranger_has_nothing(self):
        c = _collection()
        for check in (can_read, can_write_contents, can_edit, can_share, can_delete):
            assert not check(c, OTHER), check.__name__

    def test_tenant_admin_has_everything(self):
        c = _collection()
        for check in (can_read, can_write_contents, can_edit, can_share, can_delete):
            assert check(c, OTHER, is_tenant_admin=True), check.__name__

    @pytest.mark.parametrize(
        ("permission", "read", "contents", "edit", "share"),
        [
            (SharePermission.VIEWER.value, True, False, False, False),
            (SharePermission.CONTRIBUTOR.value, True, True, False, False),
            (SharePermission.EDITOR.value, True, True, True, False),
            (SharePermission.ADMIN.value, True, True, True, True),
        ],
    )
    def test_shared_user_permission_levels(self, permission, read, contents, edit, share):
        c = _collection(shared_with_users={OTHER: _grant(permission)})
        assert can_read(c, OTHER) is read
        assert can_write_contents(c, OTHER) is contents
        assert can_edit(c, OTHER) is edit
        assert can_share(c, OTHER) is share

    def test_shared_admin_can_never_delete(self):
        """The load-bearing invariant: sharing never confers delete."""
        c = _collection(shared_with_users={OTHER: _grant(SharePermission.ADMIN.value)})
        assert can_share(c, OTHER) is True
        assert can_delete(c, OTHER) is False
        assert can_transfer_ownership(c, OTHER) is False

    def test_team_share_grants_access_to_team_members(self):
        c = _collection(shared_with_teams={TEAM: _grant(SharePermission.EDITOR.value)})
        # The caller's team membership is supplied as team_roles keys.
        assert can_edit(c, OTHER, team_roles={TEAM: "member"}) is True
        # ...but a team share still never confers delete.
        assert can_delete(c, OTHER, team_roles={TEAM: "member"}) is False

    def test_highest_of_user_and_team_share_wins(self):
        c = _collection(
            shared_with_users={OTHER: _grant(SharePermission.VIEWER.value)},
            shared_with_teams={TEAM: _grant(SharePermission.EDITOR.value)},
        )
        assert can_edit(c, OTHER, team_roles={TEAM: "viewer"}) is True


class TestExpiringShares:
    """A time-boxed share must stop conferring access once it expires.

    Sharing supports an optional ``expires_at``; if the capability check ignores
    it, a grant intended to lapse keeps working indefinitely — the access is
    silently permanent.
    """

    def _expiring_grant(self, permission: str, expires_at: str | None) -> ShareGrant:
        return ShareGrant(
            permission=permission,
            shared_by=OWNER,
            shared_at="2020-01-01T00:00:00Z",
            expires_at=expires_at,
        )

    def test_expired_user_share_confers_nothing(self):
        c = _collection(
            shared_with_users={
                OTHER: self._expiring_grant(SharePermission.ADMIN.value, "2000-01-01T00:00:00Z")
            }
        )
        assert can_read(c, OTHER) is False
        assert can_write_contents(c, OTHER) is False
        assert can_edit(c, OTHER) is False
        assert can_share(c, OTHER) is False

    def test_future_dated_user_share_still_works(self):
        c = _collection(
            shared_with_users={
                OTHER: self._expiring_grant(SharePermission.EDITOR.value, "2999-01-01T00:00:00Z")
            }
        )
        assert can_read(c, OTHER) is True
        assert can_edit(c, OTHER) is True

    def test_non_expiring_share_still_works(self):
        c = _collection(
            shared_with_users={OTHER: self._expiring_grant(SharePermission.VIEWER.value, None)}
        )
        assert can_read(c, OTHER) is True

    def test_expired_team_share_confers_nothing(self):
        c = _collection(
            shared_with_teams={
                TEAM: self._expiring_grant(SharePermission.EDITOR.value, "2000-01-01T00:00:00Z")
            }
        )
        assert can_read(c, OTHER, team_roles={TEAM: "member"}) is False

    def test_expired_share_does_not_mask_a_live_one(self):
        """The highest *non-expired* grant wins, not the highest overall."""
        c = _collection(
            shared_with_users={
                OTHER: self._expiring_grant(SharePermission.ADMIN.value, "2000-01-01T00:00:00Z")
            },
            shared_with_teams={TEAM: self._expiring_grant(SharePermission.VIEWER.value, None)},
        )
        assert can_read(c, OTHER, team_roles={TEAM: "member"}) is True
        # The expired admin grant must not confer share rights.
        assert can_share(c, OTHER, team_roles={TEAM: "member"}) is False

    def test_unparseable_expiry_fails_closed(self):
        c = _collection(
            shared_with_users={
                OTHER: self._expiring_grant(SharePermission.ADMIN.value, "not-a-date")
            }
        )
        # An unparseable expiry must be treated as expired. A lexicographic
        # comparison would fail OPEN here ('n' > '2'), which is why the check
        # parses the timestamp.
        assert can_read(c, OTHER) is False
        assert can_share(c, OTHER) is False

    def test_owner_is_unaffected_by_expiry_logic(self):
        c = _collection()
        assert can_read(c, OWNER) is True
        assert can_delete(c, OWNER) is True


# --- capability matrix: team-owned ----------------------------------------


class TestTeamOwnedCapabilities:
    def _team_collection(self) -> Collection:
        return _collection(owner_id=None, owner_team_id=TEAM)

    @pytest.mark.parametrize(
        ("role", "read", "contents", "edit", "share", "delete"),
        [
            ("owner", True, True, True, True, True),
            ("admin", True, True, True, True, True),
            ("member", True, True, True, False, False),
            ("viewer", True, False, False, False, False),
        ],
    )
    def test_team_role_matrix(self, role, read, contents, edit, share, delete):
        c = self._team_collection()
        roles = {TEAM: role}
        assert can_read(c, OTHER, team_roles=roles) is read
        assert can_write_contents(c, OTHER, team_roles=roles) is contents
        assert can_edit(c, OTHER, team_roles=roles) is edit
        assert can_share(c, OTHER, team_roles=roles) is share
        assert can_delete(c, OTHER, team_roles=roles) is delete

    def test_non_team_member_has_no_access(self):
        c = self._team_collection()
        assert can_read(c, OTHER, team_roles={"other-team": "owner"}) is False

    def test_role_is_case_insensitive(self):
        c = self._team_collection()
        assert can_delete(c, OTHER, team_roles={TEAM: "ADMIN"}) is True


# --- hierarchy -------------------------------------------------------------


class TestHierarchyValidation:
    def test_depth_within_limit_ok(self):
        validate_depth(["a", "b", "c"])

    def test_depth_at_limit_rejected(self):
        # parent already 9 deep → child would be the 10th level
        with pytest.raises(MaxDepthExceededError):
            validate_depth([f"a{i}" for i in range(9)])

    def test_self_parent_is_a_cycle(self):
        with pytest.raises(HierarchyCycleError):
            validate_no_cycle("coll-1", [], "coll-1")

    def test_descendant_parent_is_a_cycle(self):
        with pytest.raises(HierarchyCycleError):
            validate_no_cycle("coll-1", ["root", "coll-1"], "coll-child")

    def test_unrelated_parent_is_fine(self):
        validate_no_cycle("coll-1", ["root", "other"], "other")


# --- misc validation -------------------------------------------------------


class TestMiscValidation:
    def test_name_is_trimmed(self):
        assert validate_name("  Campaign  ") == "Campaign"

    def test_blank_name_rejected(self):
        with pytest.raises(CollectionValidationError):
            validate_name("   ")

    def test_overlong_name_rejected(self):
        with pytest.raises(CollectionValidationError):
            validate_name("x" * 256)

    def test_batch_cap_enforced(self):
        validate_batch_size(["a"] * 100)
        with pytest.raises(BatchSizeExceededError):
            validate_batch_size(["a"] * 101)

    def test_empty_batch_rejected(self):
        with pytest.raises(CollectionValidationError):
            validate_batch_size([])

    def test_rule_conditions_happy_path(self):
        validate_rule_conditions(
            [{"field": "metadata.department", "operator": "equals", "value": "Marketing"}],
            "AND",
        )

    def test_exists_operator_needs_no_value(self):
        validate_rule_conditions([{"field": "tags", "operator": "exists"}], "OR")

    def test_bad_logical_operator_rejected(self):
        with pytest.raises(CollectionValidationError):
            validate_rule_conditions([{"field": "a", "operator": "equals", "value": 1}], "XOR")

    def test_missing_value_rejected(self):
        with pytest.raises(CollectionValidationError):
            validate_rule_conditions([{"field": "a", "operator": "equals"}], "AND")

    def test_unknown_operator_rejected(self):
        with pytest.raises(CollectionValidationError):
            validate_rule_conditions([{"field": "a", "operator": "regex", "value": 1}], "AND")

    def test_membership_type_default_is_manual(self):
        assert _collection().membership_type == MembershipType.MANUAL.value
