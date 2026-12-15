"""Grants, tenant-wide grants, inheritance and the relay fields, through the service."""

from __future__ import annotations

from datetime import timedelta

import pytest
from domain.errors import (
    CollectionNotFoundError,
    CollectionStateError,
    CollectionValidationError,
    GrantLimitExceededError,
    GrantNotFoundError,
)
from domain.models import (
    MAX_GRANTS_PER_COLLECTION,
    Grant,
    GranteeKind,
    GrantLevel,
    Owner,
    OwnerKind,
)
from domain.stream_events import classify

from shared_utilities.exceptions import ForbiddenError

from .grants_support import FakeDirectory, build_grants, person, raw_core, stream_record
from .service_support import NOW, OWNER, grant_to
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


class TestWhoMayShare:
    @pytest.fixture
    def shared(self, collections, grants):
        c = make(collections)
        for user, level in (
            ("u-viewer", "viewer"),
            ("u-contrib", "contributor"),
            ("u-editor", "editor"),
            ("u-admin", "admin"),
        ):
            put(grants, c, user, level)
        return c

    @pytest.mark.parametrize("user", ["u-viewer", "u-contrib", "u-editor"])
    def test_below_admin_may_read_the_list_and_not_share(self, grants, shared, user):
        who = person(user)
        assert grants.list_grants(who, shared.collection_id).rows
        with pytest.raises(ForbiddenError):
            put(grants, shared, "u-new", who=who)
        with pytest.raises(ForbiddenError):
            grants.remove_grant(who, shared.collection_id, "user", "u-viewer")
        with pytest.raises(ForbiddenError):
            grants.set_inheritance(who, shared.collection_id, False)

    def test_a_stranger_gets_not_found_everywhere(self, grants, shared):
        for action in (
            lambda: grants.list_grants(STRANGER, shared.collection_id),
            lambda: put(grants, shared, "u-new", who=STRANGER),
            lambda: grants.remove_grant(STRANGER, shared.collection_id, "user", "u-viewer"),
            lambda: grants.set_inheritance(STRANGER, shared.collection_id, False),
        ):
            with pytest.raises(CollectionNotFoundError):
                action()

    def test_owner_granted_admin_and_tenant_admin_share(self, repo, collections, grants):
        c = make(collections)
        grant_to(repo, c.collection_id, "u-admin", GrantLevel.ADMIN)
        for who in (OWNER, person("u-admin")):
            assert put(grants, c, "u-new", who=who).level is GrantLevel.VIEWER
        t = make(collections, "Team's", owner=Owner(kind=OwnerKind.TEAM, id="t-1"), who=ADMIN)
        assert put(grants, t, "u-new", who=ADMIN).grantee_id == "u-new"

    def test_every_one_who_may_share_may_grant_admin(self, repo, collections, grants):
        c = make(collections)
        grant_to(repo, c.collection_id, "u-admin", GrantLevel.ADMIN)
        t = make(collections, "Team's", owner=Owner(kind=OwnerKind.TEAM, id="t-1"), who=ADMIN)
        team_admin = person("u-team-admin", roles={"t-1": "admin"})
        for who, collection in ((OWNER, c), (person("u-admin"), c), (ADMIN, t), (team_admin, t)):
            granted = put(grants, collection, "u-new", level="admin", who=who)
            assert granted.level is GrantLevel.ADMIN

    def test_a_plain_team_member_does_not_share(self, collections, grants):
        c = make(collections, owner=Owner(kind=OwnerKind.TEAM, id="t-1"), who=ADMIN)
        with pytest.raises(ForbiddenError):
            put(grants, c, "u-new", who=person("u-team", roles={"t-1": "member"}))

    @pytest.mark.parametrize("role", ["owner", "admin"])
    def test_an_owning_team_owner_or_admin_shares(self, collections, grants, role):
        c = make(collections, owner=Owner(kind=OwnerKind.TEAM, id="t-1"), who=ADMIN)
        who = person("u-teamlead", roles={"t-1": role})
        assert put(grants, c, "u-new", who=who).grantee_id == "u-new"

    def test_a_granted_admin_cannot_transfer_or_delete(self, grants, collections, shared):
        who = person("u-admin")
        with pytest.raises(ForbiddenError):
            grants.transfer_owner(who, shared.collection_id, Owner(kind=OwnerKind.USER, id="u-a"))
        with pytest.raises(ForbiddenError):
            collections.delete(who, shared.collection_id)

    def test_a_deleted_collection_cannot_be_shared(self, collections, grants):
        c = make(collections)
        collections.delete(OWNER, c.collection_id)
        with pytest.raises(CollectionStateError):
            put(grants, c)
        with pytest.raises(CollectionStateError):
            grants.list_grants(OWNER, c.collection_id)


class TestPutAndRemove:
    def test_a_grant_is_stored_and_counted_once(self, collections, grants, repo):
        c = make(collections)
        grant = put(grants, c, "u-viewer", "editor")
        assert grant.granted_by == "u-owner"
        row = repo.get(c.collection_id)
        assert row.grants.users["u-viewer"].level is GrantLevel.EDITOR
        assert row.version == c.version + 1
        assert repo.list_by_grantee("u-viewer").items == [c.collection_id]
        put(grants, c, "u-viewer", "viewer")
        assert repo.get(c.collection_id).grants.count == 1

    def test_the_grantee_gains_and_loses_access_at_once(self, collections, grants):
        c = make(collections)
        who = person("u-viewer")
        with pytest.raises(CollectionNotFoundError):
            collections.get(who, c.collection_id)
        put(grants, c, "u-viewer")
        assert collections.get(who, c.collection_id).access.level.name == "VIEWER"
        grants.remove_grant(OWNER, c.collection_id, "user", "u-viewer")
        with pytest.raises(CollectionNotFoundError):
            collections.get(who, c.collection_id)

    def test_a_team_grant_reaches_its_members(self, collections, grants, repo):
        c = make(collections)
        put(grants, c, "t-9", "contributor", kind="team")
        member = person("u-member", roles={"t-9": "member"})
        assert collections.get(member, c.collection_id).access.level.name == "CONTRIBUTOR"
        assert repo.list_by_grantee("t-9").items == [c.collection_id]

    def test_removing_a_missing_grant_is_not_found(self, collections, grants):
        c = make(collections)
        with pytest.raises(GrantNotFoundError):
            grants.remove_grant(OWNER, c.collection_id, "user", "u-nobody")

    def test_remove_deletes_the_grantee_row(self, collections, grants, repo):
        c = make(collections)
        put(grants, c)
        grants.remove_grant(OWNER, c.collection_id, "user", "u-viewer")
        assert repo.list_by_grantee("u-viewer").items == []
        assert repo.get(c.collection_id).grants.count == 0

    @pytest.mark.parametrize(
        ("kind", "grantee", "level"),
        [
            ("group", "x", "viewer"),
            ("user", "", "viewer"),
            ("user", " padded ", "viewer"),
            ("user", "x" * 129, "viewer"),
            ("user", "u-1", "owner"),
            ("user", "u-1", "root"),
            ("tenant", "another-tenant", "viewer"),
        ],
    )
    def test_invalid_input_is_a_validation_error(self, collections, grants, kind, grantee, level):
        c = make(collections)
        with pytest.raises(CollectionValidationError):
            grants.put_grant(OWNER, c.collection_id, kind, grantee, level=level)

    def test_expiry_is_normalised_and_must_be_future(self, collections, grants):
        c = make(collections)
        grant = put(grants, c, expires_at=(NOW + timedelta(days=1)).isoformat())
        assert grant.expires_at == "2026-06-02T00:00:00Z"
        for bad in ("not-a-date", (NOW - timedelta(seconds=1)).isoformat(), NOW.isoformat()):
            with pytest.raises(CollectionValidationError) as caught:
                put(grants, c, expires_at=bad)
            assert caught.value.error_code == "INVALID_EXPIRY"

    def test_an_expired_grant_stops_counting(self, collections, grants, repo):
        c = make(collections)
        grant_to(repo, c.collection_id, "u-viewer", expires_at="2026-05-01T00:00:00Z")
        with pytest.raises(CollectionNotFoundError):
            collections.get(person("u-viewer"), c.collection_id)
        rows = grants.list_grants(OWNER, c.collection_id).rows
        assert [(r.grant.grantee_id, r.active) for r in rows] == [("u-viewer", False)]


class TestLimit:
    def test_a_new_grant_past_100_is_refused_and_a_change_is_not(self, collections, grants, repo):
        c = make(collections)
        for n in range(MAX_GRANTS_PER_COLLECTION):
            repo.set_grant(
                c.collection_id,
                Grant(
                    grantee_kind=GranteeKind.USER,
                    grantee_id=f"u-{n:03d}",
                    level=GrantLevel.VIEWER,
                    granted_by="u-owner",
                ),
                updated_by="u-owner",
            )
        with pytest.raises(GrantLimitExceededError):
            put(grants, c, "u-extra")
        with pytest.raises(GrantLimitExceededError):
            put(grants, c, "t-extra", kind="team")
        assert put(grants, c, "u-000", "editor").level is GrantLevel.EDITOR
        grants.remove_grant(OWNER, c.collection_id, "user", "u-001")
        assert put(grants, c, "u-extra").grantee_id == "u-extra"


class TestLimitCountsActiveGrants:
    def _fill(self, repo, c, n, expires_at=None):
        for i in range(n):
            repo.set_grant(
                c.collection_id,
                Grant(
                    grantee_kind=GranteeKind.USER,
                    grantee_id=f"x-{expires_at or 'a'}-{i:03d}",
                    level=GrantLevel.VIEWER,
                    granted_by="u-owner",
                    expires_at=expires_at,
                ),
                updated_by="u-owner",
            )

    def test_an_expired_grant_does_not_use_up_the_limit(self, collections, grants, repo):
        c = make(collections)
        self._fill(repo, c, MAX_GRANTS_PER_COLLECTION - 1)
        self._fill(repo, c, 1, expires_at="2026-05-01T00:00:00Z")
        listing = grants.list_grants(OWNER, c.collection_id)
        assert listing.active_count == MAX_GRANTS_PER_COLLECTION - 1
        assert put(grants, c, "u-last").grantee_id == "u-last"
        with pytest.raises(GrantLimitExceededError):
            put(grants, c, "u-over")

    def test_expired_grants_are_bounded_so_the_row_cannot_grow_without_end(
        self, collections, grants, repo
    ):
        c = make(collections)
        self._fill(repo, c, 2 * MAX_GRANTS_PER_COLLECTION, expires_at="2026-05-01T00:00:00Z")
        with pytest.raises(GrantLimitExceededError):
            put(grants, c, "u-new")


class TestTenantWide:
    def test_a_tenant_grant_gives_everyone_access_without_a_grantee_row(
        self, collections, grants, repo
    ):
        c = make(collections)
        grant = put(grants, c, TENANT, "editor", kind="tenant")
        assert grant.grantee_id == TENANT
        assert collections.get(STRANGER, c.collection_id).access.level.name == "EDITOR"
        assert repo.list_by_grantee(TENANT).items == []
        put(grants, c, "tenant", "viewer", kind="tenant")
        assert repo.get(c.collection_id).grants.count == 1

    def test_at_most_editor(self, collections, grants):
        c = make(collections)
        with pytest.raises(CollectionValidationError) as caught:
            put(grants, c, TENANT, "admin", kind="tenant")
        assert caught.value.error_code == "TENANT_WIDE_LEVEL_TOO_HIGH"

    def test_refused_and_ignored_when_the_tenant_setting_is_off(self, repo):
        collections, grants = build_grants(repo, tenant_wide_allowed=False)
        c = make(collections)
        with pytest.raises(CollectionValidationError) as caught:
            put(grants, c, TENANT, "viewer", kind="tenant")
        assert caught.value.error_code == "TENANT_WIDE_DISABLED"
        # A tenant grant written while the setting was on counts for nobody once it is off.
        _, on_grants = build_grants(repo)
        put(on_grants, c, TENANT, "viewer", kind="tenant")
        with pytest.raises(CollectionNotFoundError):
            collections.get(STRANGER, c.collection_id)
        listed = grants.list_grants(OWNER, c.collection_id)
        assert not listed.tenant_wide_allowed
        assert [r.active for r in listed.rows] == [False]

    def test_removing_it_works_like_any_grant(self, collections, grants):
        c = make(collections)
        put(grants, c, TENANT, "viewer", kind="tenant")
        grants.remove_grant(OWNER, c.collection_id, "tenant", TENANT)
        with pytest.raises(CollectionNotFoundError):
            collections.get(STRANGER, c.collection_id)


class TestRelayFields:
    def _events(self, repo, collection_id, action):
        old = raw_core(repo, collection_id)
        action()
        record = stream_record(old, raw_core(repo, collection_id))
        return {e.detail_type: e for e in classify(record).events}

    def test_granted_carries_the_grantor_and_a_tenant_grant_emits_none(
        self, collections, grants, repo
    ):
        c = make(collections)
        events = self._events(repo, c.collection_id, lambda: put(grants, c, "u-viewer", "editor"))
        granted = events["CollectionGranted"].detail
        assert granted["granted_by"] == "u-owner"
        assert granted["grantee"] == {"kind": "user", "id": "u-viewer"}
        assert granted["collection_name"] == "Alpha"
        events = self._events(
            repo, c.collection_id, lambda: put(grants, c, TENANT, "viewer", kind="tenant")
        )
        assert "CollectionGranted" not in events
        assert "CollectionAccessChanged" in events

    def test_revoked_names_who_revoked(self, collections, grants, repo):
        c = make(collections)
        put(grants, c)
        events = self._events(
            repo,
            c.collection_id,
            lambda: grants.remove_grant(OWNER, c.collection_id, "user", "u-viewer"),
        )
        revoked = events["CollectionGrantRevoked"].detail
        assert revoked["revoked_by"] == "u-owner"
        assert revoked["reason"] == "manual"
        assert revoked["grantee"] == {"kind": "user", "id": "u-viewer"}

    def test_owner_changed_carries_the_reason(self, collections, grants, repo):
        c = make(collections)
        events = self._events(
            repo,
            c.collection_id,
            lambda: grants.transfer_owner(
                OWNER, c.collection_id, Owner(kind=OwnerKind.USER, id="u-new"), reason="reassign"
            ),
        )
        changed = events["CollectionOwnerChanged"].detail
        assert changed["reason"] == "reassign"
        assert changed["new_owner"] == {"kind": "user", "id": "u-new"}
        assert changed["performed_by"] == "u-owner"


class TestListAndInheritance:
    def test_inherited_rows_name_their_source(self, collections, grants):
        root = make(collections, "Root")
        child = make(collections, "Child", root.collection_id)
        leaf = make(collections, "Leaf", child.collection_id)
        put(grants, root, "u-root", "editor")
        put(grants, child, "u-child", "viewer")
        put(grants, leaf, "u-leaf", "contributor")
        rows = grants.list_grants(OWNER, leaf.collection_id).rows
        assert [(r.grant.grantee_id, r.source_id, r.source_name) for r in rows] == [
            ("u-leaf", None, None),
            ("u-child", child.collection_id, "Child"),
            ("u-root", root.collection_id, "Root"),
        ]
        assert [r.inherited for r in rows] == [False, True, True]

    def test_never_names_an_ancestor_the_caller_cannot_read(self, collections, grants):
        root = make(collections, "Secret root")
        child = make(collections, "Child", root.collection_id)
        put(grants, root, "u-root")
        put(grants, child, "u-reader")
        # A grant on the child never reaches up: u-reader cannot read the root.
        rows = grants.list_grants(person("u-reader"), child.collection_id).rows
        assert [(r.grant.grantee_id, r.source_name) for r in rows] == [("u-reader", None)]

    def test_a_reader_through_an_ancestor_sees_that_ancestors_rows(self, collections, grants):
        root = make(collections, "Root")
        child = make(collections, "Child", root.collection_id)
        put(grants, root, "u-reader")
        rows = grants.list_grants(person("u-reader"), child.collection_id).rows
        assert [(r.grant.grantee_id, r.source_name) for r in rows] == [("u-reader", "Root")]

    def test_the_switch_stops_inheritance_and_back(self, collections, grants):
        root = make(collections, "Root")
        child = make(collections, "Child", root.collection_id)
        put(grants, root, "u-root", "editor")
        who = person("u-root")
        assert collections.get(who, child.collection_id).access.source_id == root.collection_id
        assert grants.set_inheritance(OWNER, child.collection_id, False).collection.inherit is False
        with pytest.raises(CollectionNotFoundError):
            collections.get(who, child.collection_id)
        assert grants.list_grants(OWNER, child.collection_id).rows == []
        put(grants, child, "u-own")
        assert collections.get(person("u-own"), child.collection_id).access.level.name == "VIEWER"
        assert grants.set_inheritance(OWNER, child.collection_id, True).collection.inherit is True
        assert collections.get(who, child.collection_id).access.level.name == "EDITOR"

    def test_the_switch_is_idempotent(self, collections, grants):
        c = make(collections)
        assert grants.set_inheritance(OWNER, c.collection_id, True).collection.version == 1

    def test_an_expired_ancestor_grant_is_listed_inactive(self, collections, grants, repo):
        root = make(collections, "Root")
        child = make(collections, "Child", root.collection_id)
        grant_to(repo, root.collection_id, "u-x", expires_at="2026-05-01T00:00:00Z")
        (row,) = grants.list_grants(OWNER, child.collection_id).rows
        assert (row.inherited, row.active) == (True, False)

    def test_a_child_can_raise_above_what_it_inherits_never_lower(self, collections, grants):
        root = make(collections, "Root")
        child = make(collections, "Child", root.collection_id)
        put(grants, root, "u-x", "editor")
        put(grants, child, "u-x", "viewer")
        assert collections.get(person("u-x"), child.collection_id).access.level.name == "EDITOR"
        put(grants, child, "u-x", "admin")
        assert collections.get(person("u-x"), child.collection_id).access.level.name == "ADMIN"


class TestGranteeMustExist:
    @pytest.fixture
    def known(self, repo):
        directory = FakeDirectory(
            users=[{"id": "u-real", "name": "Real", "email": ""}],
            teams=[{"id": "t-real", "name": "Real team"}],
            strict=True,
        )
        return build_grants(repo, directory=directory)

    def test_a_listed_user_and_team_can_be_granted(self, known):
        collections, grants = known
        col = make(collections)
        assert put(grants, col, "u-real").grantee_id == "u-real"
        assert put(grants, col, "t-real", kind="team").grantee_id == "t-real"

    @pytest.mark.parametrize("kind", ["user", "team"])
    def test_an_id_the_tenant_does_not_list_is_refused_with_one_error(self, known, kind):
        # An id that exists in another tenant is, to this tenant's directory, an id that is not
        # there: the same error, so nothing about other tenants leaks.
        collections, grants = known
        col = make(collections)
        with pytest.raises(CollectionValidationError) as caught:
            put(grants, col, "u-elsewhere", kind=kind)
        assert caught.value.error_code == "GRANTEE_NOT_FOUND"
        assert "u-elsewhere" not in str(caught.value)
        assert grants.list_grants(OWNER, col.collection_id).rows == []

    def test_the_tenant_grant_needs_no_directory_lookup(self, repo):
        directory = FakeDirectory(strict=True)
        collections, grants = build_grants(repo, directory=directory)
        put(grants, make(collections), TENANT, "viewer", kind="tenant")
        assert directory.lookups == []

    def test_a_directory_that_cannot_say_does_not_block_sharing(self, repo):
        collections, grants = build_grants(repo, directory=FakeDirectory())
        assert put(grants, make(collections), "u-anyone").grantee_id == "u-anyone"

    def test_changing_an_existing_grant_asks_nobody(self, repo):
        directory = FakeDirectory(users=[{"id": "u-real", "name": "R", "email": ""}], strict=True)
        collections, grants = build_grants(repo, directory=directory)
        col = make(collections)
        put(grants, col, "u-real")
        directory.lookups.clear()
        put(grants, col, "u-real", "editor")
        assert directory.lookups == []
