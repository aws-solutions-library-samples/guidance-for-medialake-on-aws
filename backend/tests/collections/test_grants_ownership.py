"""Ownership transfer, the people picker and the move preview, through the service."""

from __future__ import annotations

import pytest
from domain.access import Caller
from domain.errors import (
    CollectionNotFoundError,
    CollectionValidationError,
    HierarchyCycleError,
    NotTeamMemberError,
    VersionConflictError,
)
from domain.models import Owner, OwnerKind

from shared_utilities.exceptions import ForbiddenError

from .grants_support import FakeDirectory, build_grants, person, raw_core
from .service_support import OWNER, grant_to
from .support import TENANT

STRANGER = person("u-stranger")
ADMIN = person("u-tenant-admin", admin=True)


@pytest.fixture
def stack(repo):
    return build_grants(repo)


@pytest.fixture
def collections(stack):
    return stack[0]


@pytest.fixture
def grants(stack):
    return stack[1]


def make(collections, name="Alpha", parent=None, who=OWNER, **kw):
    return collections.create(who, name=name, parent_id=parent, **kw).collection


def put(grants, collection, grantee="u-viewer", level="viewer", who=OWNER, kind="user", **kw):
    return grants.put_grant(who, collection.collection_id, kind, grantee, level=level, **kw)


def user(user_id: str) -> Owner:
    return Owner(kind=OwnerKind.USER, id=user_id)


def team(team_id: str) -> Owner:
    return Owner(kind=OwnerKind.TEAM, id=team_id)


class TestTransfer:
    def test_user_to_user_hands_over_and_records_the_reason(self, collections, grants, repo):
        c = make(collections)
        result = grants.transfer_owner(OWNER, c.collection_id, user("u-new"))
        assert result.collection.owner == user("u-new")
        assert result.collection.version == c.version + 1
        assert raw_core(repo, c.collection_id)["owner_change_reason"] == "transfer"
        assert result.access.level.name == "NONE"
        assert collections.get(person("u-new"), c.collection_id).access.can_delete
        assert repo.list_by_owner(user("u-new")).items == [c.collection_id]

    def test_user_to_team_needs_membership(self, collections, grants):
        c = make(collections)
        with pytest.raises(NotTeamMemberError):
            grants.transfer_owner(OWNER, c.collection_id, team("t-1"))
        member = person("u-owner", roles={"t-1": "member"})
        assert grants.transfer_owner(member, c.collection_id, team("t-1")).collection.owner == team(
            "t-1"
        )

    def test_a_tenant_admin_may_hand_to_a_team_they_are_not_in(self, collections, grants):
        c = make(collections)
        result = grants.transfer_owner(ADMIN, c.collection_id, team("t-1"))
        assert result.collection.owner.kind is OwnerKind.TEAM

    def test_team_to_user_needs_the_owning_teams_owner_or_admin(self, collections, grants):
        c = make(collections, owner=team("t-1"), who=ADMIN)
        for role in ("member", "viewer"):
            with pytest.raises(ForbiddenError):
                grants.transfer_owner(
                    person("u-m", roles={"t-1": role}), c.collection_id, user("u-new")
                )
        for role in ("admin", "owner"):
            who = person("u-lead", roles={"t-1": role})
            moved = grants.transfer_owner(who, c.collection_id, user("u-new"))
            assert moved.collection.owner == user("u-new")
            grants.transfer_owner(ADMIN, c.collection_id, team("t-1"))

    def test_to_the_tenant_and_team_to_team_are_not_transfers(self, collections, grants):
        c = make(collections)
        with pytest.raises(CollectionValidationError) as caught:
            grants.transfer_owner(OWNER, c.collection_id, Owner(kind=OwnerKind.TENANT, id=TENANT))
        assert caught.value.error_code == "OWNER_TRANSFER_NOT_ALLOWED"
        grants.transfer_owner(ADMIN, c.collection_id, team("t-1"))
        lead = person("u-lead", roles={"t-1": "admin", "t-2": "admin"})
        with pytest.raises(CollectionValidationError):
            grants.transfer_owner(lead, c.collection_id, team("t-2"))

    def test_a_tenant_admin_reassigns_an_orphan(self, collections, grants):
        c = make(collections, owner=Owner(kind=OwnerKind.TENANT, id=TENANT), who=ADMIN)
        with pytest.raises(CollectionNotFoundError):
            grants.transfer_owner(OWNER, c.collection_id, user("u-a"))
        moved = grants.transfer_owner(ADMIN, c.collection_id, user("u-a"))
        assert moved.collection.owner.id == "u-a"

    def test_same_owner_is_a_no_op_and_a_stale_version_conflicts(self, collections, grants):
        c = make(collections)
        assert grants.transfer_owner(OWNER, c.collection_id, c.owner).collection.version == 1
        with pytest.raises(VersionConflictError):
            grants.transfer_owner(OWNER, c.collection_id, user("u-new"), expected_version=6)

    def test_a_granted_admin_and_a_stranger_cannot_transfer(self, collections, grants):
        c = make(collections)
        put(grants, c, "u-admin", "admin")
        with pytest.raises(ForbiddenError):
            grants.transfer_owner(person("u-admin"), c.collection_id, user("u-x"))
        with pytest.raises(CollectionNotFoundError):
            grants.transfer_owner(STRANGER, c.collection_id, user("u-x"))

    def test_a_later_change_does_not_repeat_the_old_reason(self, collections, grants, repo):
        c = make(collections)
        grants.transfer_owner(OWNER, c.collection_id, user("u-new"))
        repo.change_owner(
            c.collection_id,
            Owner(kind=OwnerKind.TENANT, id=TENANT),
            updated_by="system",
            expected_owner=user("u-new"),
        )
        assert "owner_change_reason" not in raw_core(repo, c.collection_id)


class TestPicker:
    def test_lists_users_and_teams_and_filters(self, repo):
        directory = FakeDirectory(
            users=[
                {"id": "u-1", "name": "Ana Ng", "email": "ana@example.com"},
                {"id": "u-2", "name": "Bo Li", "email": "bo@example.com"},
            ],
            teams=[{"id": "t-1", "name": "Design"}, {"id": "t-2", "name": "Sales"}],
            users_truncated=True,
        )
        _, grants = build_grants(repo, directory=directory)
        everyone = grants.shareable_principals(OWNER)
        assert [u["id"] for u in everyone.users] == ["u-1", "u-2"]
        assert everyone.users_truncated and not everyone.teams_truncated
        found = grants.shareable_principals(OWNER, search="BO@")
        assert [u["id"] for u in found.users] == ["u-2"] and found.teams == []
        assert [t["id"] for t in grants.shareable_principals(OWNER, search="des").teams] == ["t-1"]

    def test_a_caller_of_another_tenant_is_refused(self, repo):
        _, grants = build_grants(repo, directory=FakeDirectory())
        with pytest.raises(ForbiddenError):
            grants.shareable_principals(Caller("u-x", "other-tenant"))

    def test_an_empty_directory_gives_an_empty_picker(self, repo):
        _, grants = build_grants(repo)
        result = grants.shareable_principals(OWNER)
        assert (result.users, result.teams) == ([], [])


class TestMovePreview:
    @pytest.fixture
    def tree(self, collections, grants):
        old = make(collections, "Old parent")
        new = make(collections, "New parent")
        moved = make(collections, "Moved", old.collection_id)
        put(grants, old, "u-old", "editor")
        put(grants, old, "t-old", "viewer", kind="team")
        put(grants, new, "u-new", "viewer")
        put(grants, new, "u-both", "contributor")
        put(grants, old, "u-both", "viewer")
        put(grants, moved, "u-own", "viewer")
        return old, new, moved

    def test_lists_who_gains_and_who_loses(self, grants, tree):
        _, new, moved = tree
        preview = grants.move_preview(OWNER, moved.collection_id, new.collection_id)
        assert (preview.gained_count, preview.lost_count) == (2, 2)
        assert [(c.id, c.before, c.after) for c in preview.gained] == [
            ("u-both", "viewer", "contributor"),
            ("u-new", "none", "viewer"),
        ]
        assert [(c.kind, c.id, c.before, c.after) for c in preview.lost] == [
            ("team", "t-old", "viewer", "none"),
            ("user", "u-old", "editor", "none"),
        ]
        assert preview.tenant_wide is None

    def test_moving_to_the_root_loses_inherited_access_and_writes_nothing(self, grants, repo, tree):
        _, _, moved = tree
        before = repo.get(moved.collection_id)
        preview = grants.move_preview(OWNER, moved.collection_id, None)
        assert preview.gained_count == 0 and preview.lost_count == 3
        assert repo.get(moved.collection_id) == before

    def test_the_moved_collections_own_grants_never_change(self, grants, tree):
        _, new, moved = tree
        preview = grants.move_preview(OWNER, moved.collection_id, new.collection_id)
        assert "u-own" not in {c.id for c in preview.gained + preview.lost}

    def test_a_collection_that_does_not_inherit_changes_nothing(self, grants, tree):
        _, new, moved = tree
        grants.set_inheritance(OWNER, moved.collection_id, False)
        preview = grants.move_preview(OWNER, moved.collection_id, new.collection_id)
        assert (preview.gained_count, preview.lost_count) == (0, 0)

    def test_tenant_wide_access_is_reported(self, grants, tree):
        _, new, moved = tree
        put(grants, new, TENANT, "editor", kind="tenant")
        preview = grants.move_preview(OWNER, moved.collection_id, new.collection_id)
        assert preview.tenant_wide == ("none", "editor")

    def test_counts_are_complete_and_lists_are_capped_at_20(self, collections, grants, repo):
        old, new = make(collections, "Old"), make(collections, "New")
        moved = make(collections, "Moved", old.collection_id)
        for n in range(30):
            grant_to(repo, new.collection_id, f"u-{n:02d}")
        preview = grants.move_preview(OWNER, moved.collection_id, new.collection_id)
        assert preview.gained_count == 30 and len(preview.gained) == 20
        assert preview.gained[0].id == "u-00"

    def test_names_come_from_the_directory_when_it_answers(self, repo):
        directory = FakeDirectory(users=[{"id": "u-new", "name": "Ana Ng", "email": "a@x.test"}])
        collections, grants = build_grants(repo, directory=directory)
        old, new = make(collections, "Old"), make(collections, "New")
        moved = make(collections, "Moved", old.collection_id)
        put(grants, new, "u-new")
        preview = grants.move_preview(OWNER, moved.collection_id, new.collection_id)
        assert [(c.id, c.name) for c in preview.gained] == [("u-new", "Ana Ng")]
        assert directory.calls == ["users"]

    def test_same_parent_is_empty(self, grants, tree):
        old, _, moved = tree
        preview = grants.move_preview(OWNER, moved.collection_id, old.collection_id)
        assert (preview.gained_count, preview.lost_count, preview.tenant_wide) == (0, 0, None)

    def test_needs_edit_on_the_collection_and_contributor_on_the_destination(self, grants, tree):
        _, new, moved = tree
        put(grants, moved, "u-viewer", "viewer")
        with pytest.raises(ForbiddenError):
            grants.move_preview(person("u-viewer"), moved.collection_id, new.collection_id)
        put(grants, moved, "u-editor", "editor")
        with pytest.raises(CollectionNotFoundError):
            grants.move_preview(person("u-editor"), moved.collection_id, new.collection_id)
        put(grants, new, "u-editor", "viewer")
        with pytest.raises(ForbiddenError):
            grants.move_preview(person("u-editor"), moved.collection_id, new.collection_id)

    def test_a_cycle_is_refused_like_the_move(self, collections, grants, tree):
        _, _, moved = tree
        child = make(collections, "Child", moved.collection_id)
        with pytest.raises(HierarchyCycleError):
            grants.move_preview(OWNER, moved.collection_id, child.collection_id)
