"""Core-row repository under moto: keys, optimistic versions, grants, ownership, lifecycle, paging."""

from __future__ import annotations

import base64
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from domain import keys
from domain.errors import (
    CollectionIdConflictError,
    CollectionNotFoundError,
    CollectionStateError,
    InvalidPageTokenError,
    VersionConflictError,
)
from domain.models import (
    Collection,
    CollectionStatus,
    Grant,
    GranteeKind,
    GrantLevel,
    Grants,
    Owner,
    OwnerKind,
)
from infra.repositories import CollectionRepository

from .support import TABLE_NAME, TENANT

USER = Owner(kind=OwnerKind.USER, id="u-owner")


@pytest.fixture
def repo(dynamodb, clock):
    return CollectionRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


def make(collection_id="c1", *, name="Alpha", parent_id=None, path=None, owner=USER, **extra):
    return Collection(
        tenant_id=TENANT,
        collection_id=collection_id,
        name=name,
        owner=owner,
        parent_id=parent_id,
        path=path or [],
        created_by="u-owner",
        updated_by="u-owner",
        **extra,
    )


def grant(grantee_id="u2", kind=GranteeKind.USER, level=GrantLevel.VIEWER, **extra):
    return Grant(
        grantee_kind=kind, grantee_id=grantee_id, level=level, granted_by="u-owner", **extra
    )


def raw(dynamodb, pk, sk):
    return dynamodb.Table(TABLE_NAME).get_item(Key={"PK": pk, "SK": sk}).get("Item")


class TestCreateAndGet:
    def test_round_trip_and_keys(self, repo, dynamodb):
        repo.create(
            make(
                metadata={"count": 3, "ratio": 0.5, "tags": ["a"]},
                cover={"poster": {"source": "auto"}},
            )
        )
        stored = repo.get("c1")
        assert stored.version == 1
        assert stored.metadata == {"count": 3, "ratio": 0.5, "tags": ["a"]}
        assert stored.cover == {"poster": {"source": "auto"}}
        assert stored.grants.count == 0
        row = raw(dynamodb, keys.collection_pk(TENANT, "c1"), "META#CORE")
        assert row["PK"] == f"TENANT#{TENANT}#COLLECTION#c1"
        assert row["parentKey"] == f"TENANT#{TENANT}#PARENT#ROOT"
        assert row["nameKey"] == "alpha#c1"
        assert row["ownerKey"] == f"TENANT#{TENANT}#OWNER#user#u-owner"
        assert row["collectionKey"] == "c1"
        assert row["grants"] == {"users": {}, "teams": {}, "tenant": {}}

    def test_create_forces_version_one(self, repo):
        assert repo.create(make(version=42)).version == 1

    def test_duplicate_id_conflicts_and_keeps_the_original(self, repo):
        repo.create(make(name="First"))
        with pytest.raises(CollectionIdConflictError):
            repo.create(make(name="Second"))
        assert repo.get("c1").name == "First"

    def test_other_tenant_is_refused(self, repo):
        with pytest.raises(ValueError):
            repo.create(make().model_copy(update={"tenant_id": "other"}))

    def test_create_with_grants_is_refused(self, repo):
        with pytest.raises(ValueError):
            repo.create(make(grants=Grants(users={"u2": grant()})))

    def test_create_with_a_team_grant_is_refused(self, repo):
        with pytest.raises(ValueError):
            repo.create(make(grants=Grants(teams={"t1": grant()})))

    def test_a_tenant_wide_grant_may_be_on_the_row_from_the_start(self, repo):
        """It has no by-grantee row to write, and a pipeline's own collection needs it in
        the same write that creates it."""
        from domain.models import GranteeKind

        wide = grant().model_copy(
            update={"grantee_kind": GranteeKind.TENANT, "grantee_id": make().tenant_id}
        )
        repo.create(make(grants=Grants(tenant={wide.grantee_id: wide})))
        assert list(repo.get("c1").grants.tenant) == [wide.grantee_id]

    def test_tenants_do_not_see_each_other(self, repo, dynamodb, clock):
        repo.create(make())
        other = CollectionRepository(TABLE_NAME, "tenant-2", dynamodb=dynamodb, clock=clock)
        assert other.get("c1") is None
        assert other.list_children(None).items == []

    def test_require_raises_not_found(self, repo):
        with pytest.raises(CollectionNotFoundError):
            repo.require("missing")

    def test_get_many_reads_a_path_and_skips_missing(self, repo):
        for cid in ("a", "b", "c"):
            repo.create(make(cid, name=cid))
        found = repo.get_many(["a", "b", "zzz", "a"])
        assert set(found) == {"a", "b"}

    def test_get_many_beyond_one_batch(self, repo):
        ids = [f"c{i:03d}" for i in range(130)]
        for cid in ids:
            repo.create(make(cid, name=cid))
        assert set(repo.get_many(ids)) == set(ids)


class TestUpdate:
    def test_update_bumps_version_and_changes_only_named_fields(self, repo):
        repo.create(make(description="d"))
        updated = repo.update("c1", expected_version=1, changes={"name": "Beta"}, updated_by="u9")
        assert (updated.version, updated.name, updated.description, updated.updated_by) == (
            2,
            "Beta",
            "d",
            "u9",
        )

    def test_stale_version_is_rejected_and_writes_nothing(self, repo):
        repo.create(make())
        repo.update("c1", expected_version=1, changes={"name": "Beta"}, updated_by="u")
        with pytest.raises(VersionConflictError):
            repo.update("c1", expected_version=1, changes={"name": "Gamma"}, updated_by="u")
        assert repo.get("c1").name == "Beta"

    def test_missing_row_is_not_found_not_a_conflict(self, repo):
        with pytest.raises(CollectionNotFoundError):
            repo.update("nope", expected_version=1, changes={"name": "x"}, updated_by="u")

    def test_rename_moves_the_by_parent_sort_key(self, repo):
        repo.create(make("a", name="Zed"))
        repo.create(make("b", name="Mid"))
        repo.update("a", expected_version=1, changes={"name": "Aardvark"}, updated_by="u")
        assert [c.collection_id for c in repo.list_children(None).items] == ["a", "b"]

    def test_none_removes_an_attribute(self, repo):
        repo.create(make(type_id="demo"))
        assert (
            repo.update("c1", expected_version=1, changes={"type_id": None}, updated_by="u").type_id
            == "default"
        )

    def test_grants_cannot_be_written_through_update(self, repo):
        repo.create(make())
        with pytest.raises(ValueError):
            repo.update("c1", expected_version=1, changes={"grants": {}}, updated_by="u")

    def test_two_writers_from_the_same_version_one_wins(self, repo):
        repo.create(make())

        def write(name):
            try:
                repo.update("c1", expected_version=1, changes={"name": name}, updated_by="u")
                return "ok"
            except VersionConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = sorted(pool.map(write, ["A", "B"]))
        assert results == ["conflict", "ok"]
        assert repo.get("c1").version == 2

    def test_metadata_float_survives(self, repo):
        repo.create(make())
        updated = repo.update(
            "c1", expected_version=1, changes={"metadata": {"x": 1.25, "n": 7}}, updated_by="u"
        )
        assert updated.metadata == {"x": 1.25, "n": 7}


class TestMoveAndPath:
    def test_move_sets_parent_path_and_bumps_path_version(self, repo, dynamodb):
        repo.create(make("p", name="P"))
        repo.create(make("c1", name="C"))
        moved = repo.move("c1", expected_version=1, parent_id="p", path=["p"], updated_by="u")
        assert (moved.parent_id, moved.path, moved.path_version, moved.version) == (
            "p",
            ["p"],
            1,
            2,
        )
        assert [c.collection_id for c in repo.list_children("p").items] == ["c1"]
        assert repo.list_children(None).items[0].collection_id == "p"

    def test_move_to_root_removes_parent(self, repo):
        repo.create(make("p", name="P"))
        repo.create(make("c1", parent_id="p", path=["p"]))
        moved = repo.move("c1", expected_version=1, parent_id=None, path=[], updated_by="u")
        assert moved.parent_id is None
        assert {c.collection_id for c in repo.list_children(None).items} == {"p", "c1"}

    def test_concurrent_moves_from_the_same_version_one_wins(self, repo):
        repo.create(make("p1", name="P1"))
        repo.create(make("p2", name="P2"))
        repo.create(make("c1", name="C"))
        repo.move("c1", expected_version=1, parent_id="p1", path=["p1"], updated_by="u")
        with pytest.raises(VersionConflictError):
            repo.move("c1", expected_version=1, parent_id="p2", path=["p2"], updated_by="u")
        assert repo.get("c1").parent_id == "p1"

    def test_rewrite_path_applies_only_to_the_row_that_was_read(self, repo):
        repo.create(make("d1", parent_id="x", path=["x"]))
        read = repo.get("d1")
        assert repo.rewrite_path(
            "d1", expected=read, path=["y", "x"], path_version=1, updated_by="u"
        )
        first = repo.get("d1")
        assert first.path == ["y", "x"] and first.path_version == 1 and first.version == 2
        # A replay with the old read, or a writer that read the row before it changed, is refused.
        assert not repo.rewrite_path(
            "d1", expected=read, path=["old"], path_version=1, updated_by="u"
        )
        assert repo.get("d1").path == ["y", "x"]
        assert repo.rewrite_path("d1", expected=first, path=["z"], path_version=2, updated_by="u")
        assert repo.get("d1").path == ["z"] and repo.get("d1").path_version == 2

    def test_rewrite_path_never_lowers_path_version(self, repo):
        repo.create(make("d1", parent_id="x", path=["x"], path_version=10))
        assert repo.rewrite_path(
            "d1", expected=repo.get("d1"), path=["y"], path_version=2, updated_by="u"
        )
        assert repo.get("d1").path == ["y"] and repo.get("d1").path_version == 10

    def test_rewrite_path_is_refused_after_a_move_of_the_row(self, repo):
        repo.create(make("d1", parent_id="x", path=["x"]))
        read = repo.get("d1")
        repo.move("d1", expected_version=1, parent_id="w", path=["w"], updated_by="u")
        assert not repo.rewrite_path(
            "d1", expected=read, path=["y", "x"], path_version=1, updated_by="u"
        )
        assert repo.get("d1").path == ["w"]

    def test_a_guarded_rewrite_needs_the_guard_row_unchanged(self, repo):
        repo.create(make("m"))
        repo.create(make("d1", parent_id="m", path=["m"]))
        guard = repo.get("m")
        read = repo.get("d1")
        assert repo.rewrite_path(
            "d1", expected=read, path=["q", "m"], path_version=1, updated_by="u", guard=guard
        )
        repo.move("m", expected_version=1, parent_id="z", path=["z"], updated_by="u")
        assert not repo.rewrite_path(
            "d1",
            expected=repo.get("d1"),
            path=["q", "m", "x"],
            path_version=2,
            updated_by="u",
            guard=guard,
        )
        assert repo.get("d1").path == ["q", "m"]

    def test_rewrite_path_on_missing_row(self, repo):
        with pytest.raises(CollectionNotFoundError):
            repo.rewrite_path(
                "gone", expected=make("gone"), path=[], path_version=1, updated_by="u"
            )


class TestGrants:
    def test_set_grant_writes_one_key_and_the_index_row(self, repo, dynamodb):
        repo.create(make())
        repo.set_grant(
            "c1",
            grant("u2", level=GrantLevel.EDITOR, expires_at="2099-01-01T00:00:00Z"),
            updated_by="u",
        )
        stored = repo.get("c1")
        assert stored.grants.users["u2"].level is GrantLevel.EDITOR
        assert stored.grants.users["u2"].expires_at == "2099-01-01T00:00:00Z"
        assert stored.version == 2
        row = raw(dynamodb, keys.grantee_pk(TENANT, "u2"), "GRANT#c1")
        assert row["PK"] == f"TENANT#{TENANT}#GRANTEE#u2"
        assert row["granteeKey"] == row["PK"]
        assert row["collectionKey"] == "c1"

    def test_grants_for_different_grantees_do_not_overwrite_each_other(self, repo):
        repo.create(make())
        repo.set_grant("c1", grant("u2"), updated_by="u")
        repo.set_grant("c1", grant("u3", level=GrantLevel.ADMIN), updated_by="u")
        repo.set_grant("c1", grant("t1", GranteeKind.TEAM), updated_by="u")
        stored = repo.get("c1")
        assert set(stored.grants.users) == {"u2", "u3"}
        assert set(stored.grants.teams) == {"t1"}
        assert stored.version == 4

    def test_replacing_a_grant_changes_the_level(self, repo):
        repo.create(make())
        repo.set_grant("c1", grant("u2"), updated_by="u")
        repo.set_grant("c1", grant("u2", level=GrantLevel.ADMIN), updated_by="u")
        assert repo.get("c1").grants.users["u2"].level is GrantLevel.ADMIN
        assert repo.list_by_grantee("u2").items == ["c1"]

    def test_tenant_grant_has_no_index_row(self, repo, dynamodb):
        repo.create(make())
        repo.set_grant("c1", grant(TENANT, GranteeKind.TENANT), updated_by="u")
        assert set(repo.get("c1").grants.tenant) == {TENANT}
        assert raw(dynamodb, keys.grantee_pk(TENANT, TENANT), "GRANT#c1") is None

    def test_set_grant_on_a_missing_collection_writes_no_index_row(self, repo, dynamodb):
        with pytest.raises(CollectionNotFoundError):
            repo.set_grant("ghost", grant("u2"), updated_by="u")
        assert raw(dynamodb, keys.grantee_pk(TENANT, "u2"), "GRANT#ghost") is None

    def test_remove_grant_removes_the_key_and_the_index_row(self, repo, dynamodb):
        repo.create(make())
        repo.set_grant("c1", grant("u2"), updated_by="u")
        repo.set_grant("c1", grant("u3"), updated_by="u")
        assert repo.remove_grant("c1", GranteeKind.USER, "u2", updated_by="u") is True
        stored = repo.get("c1")
        assert set(stored.grants.users) == {"u3"}
        assert stored.version == 4
        assert raw(dynamodb, keys.grantee_pk(TENANT, "u2"), "GRANT#c1") is None
        assert raw(dynamodb, keys.grantee_pk(TENANT, "u3"), "GRANT#c1") is not None

    def test_the_removal_reason_is_stored_and_never_outlives_its_removal(self, repo, dynamodb):
        repo.create(make())
        for grantee in ("u2", "u3", "u4"):
            repo.set_grant("c1", grant(grantee), updated_by="u")
        repo.remove_grant("c1", GranteeKind.USER, "u2", updated_by="u", reason="user_deleted")
        row = raw(dynamodb, keys.collection_pk(TENANT, "c1"), "META#CORE")
        assert row["last_grant_revoked_reason"] == "user_deleted"
        repo.remove_grant("c1", GranteeKind.USER, "u3", updated_by="u")
        row = raw(dynamodb, keys.collection_pk(TENANT, "c1"), "META#CORE")
        assert "last_grant_revoked_reason" not in row

    def test_removing_a_grant_that_is_not_there_is_a_no_op(self, repo):
        repo.create(make())
        assert repo.remove_grant("c1", GranteeKind.USER, "u2", updated_by="u") is False
        assert repo.get("c1").version == 1

    def test_remove_on_missing_collection(self, repo):
        with pytest.raises(CollectionNotFoundError):
            repo.remove_grant("ghost", GranteeKind.USER, "u2", updated_by="u")

    def test_concurrent_share_and_revoke_of_different_grantees_both_apply(self, repo):
        repo.create(make())
        repo.set_grant("c1", grant("old"), updated_by="u")

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(repo.set_grant, "c1", grant("new"), updated_by="u")
            b = pool.submit(repo.remove_grant, "c1", GranteeKind.USER, "old", updated_by="u")
            a.result()
            b.result()
        assert set(repo.get("c1").grants.users) == {"new"}

    def test_many_concurrent_shares_lose_nothing(self, repo):
        repo.create(make())
        ids = [f"u{i}" for i in range(12)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda g: repo.set_grant("c1", grant(g), updated_by="u"), ids))
        stored = repo.get("c1")
        assert set(stored.grants.users) == set(ids)
        assert stored.version == 13

    def test_a_revoked_grant_is_not_resurrected_by_an_unrelated_update(self, repo):
        repo.create(make())
        repo.set_grant("c1", grant("u2"), updated_by="u")
        version = repo.get("c1").version
        repo.remove_grant("c1", GranteeKind.USER, "u2", updated_by="u")
        # An update decided from the old read must fail, not write the old grants back.
        with pytest.raises(VersionConflictError):
            repo.update("c1", expected_version=version, changes={"name": "X"}, updated_by="u")
        assert repo.get("c1").grants.users == {}

    def test_by_grantee_listing_spans_collections(self, repo):
        for cid in ("c1", "c2", "c3"):
            repo.create(make(cid, name=cid))
            repo.set_grant(cid, grant("u2"), updated_by="u")
        repo.set_grant("c1", grant("u3"), updated_by="u")
        assert sorted(repo.list_by_grantee("u2").items) == ["c1", "c2", "c3"]
        assert repo.list_by_grantee("u3").items == ["c1"]
        assert repo.list_by_grantee("nobody").items == []


class TestOwner:
    def test_transfer_with_expected_version(self, repo):
        repo.create(make())
        team = Owner(kind=OwnerKind.TEAM, id="t1")
        updated = repo.change_owner("c1", team, updated_by="u", expected_version=1)
        assert updated.owner == team
        assert updated.version == 2
        assert repo.list_by_owner(USER).items == []
        assert repo.list_by_owner(team).items == ["c1"]

    def test_stale_transfer_is_rejected(self, repo):
        repo.create(make())
        repo.update("c1", expected_version=1, changes={"name": "B"}, updated_by="u")
        with pytest.raises(VersionConflictError):
            repo.change_owner(
                "c1", Owner(kind=OwnerKind.TENANT, id=TENANT), updated_by="u", expected_version=1
            )

    def test_rehoming_is_idempotent_and_does_not_undo_a_later_transfer(self, repo):
        repo.create(make())
        tenant = Owner(kind=OwnerKind.TENANT, id=TENANT)
        repo.change_owner("c1", tenant, updated_by="sys", expected_owner=USER)
        with pytest.raises(VersionConflictError):
            repo.change_owner("c1", tenant, updated_by="sys", expected_owner=USER)
        admin = Owner(kind=OwnerKind.USER, id="admin")
        repo.change_owner("c1", admin, updated_by="admin", expected_owner=tenant)
        with pytest.raises(VersionConflictError):  # replay of the first rehoming
            repo.change_owner("c1", tenant, updated_by="sys", expected_owner=USER)
        assert repo.get("c1").owner == admin

    def test_a_guard_is_required(self, repo):
        repo.create(make())
        with pytest.raises(ValueError):
            repo.change_owner("c1", USER, updated_by="u")

    def test_missing_collection(self, repo):
        with pytest.raises(CollectionNotFoundError):
            repo.change_owner("ghost", USER, updated_by="u", expected_version=1)

    def test_owner_listing_pages(self, repo):
        for i in range(5):
            repo.create(make(f"c{i}", name=f"n{i}"))
        first = repo.list_by_owner(USER, limit=2)
        second = repo.list_by_owner(USER, limit=2, token=first.next_token)
        third = repo.list_by_owner(USER, limit=2, token=second.next_token)
        assert len(first.items) == len(second.items) == 2
        assert len(third.items) == 1
        assert sorted(first.items + second.items + third.items) == [f"c{i}" for i in range(5)]


class TestLifecycle:
    def test_soft_delete_and_recover(self, repo):
        repo.create(make())
        deleted = repo.soft_delete("c1", deleted_by="u9")
        assert deleted.status is CollectionStatus.DELETED
        assert (deleted.deleted_by, deleted.version) == ("u9", 2)
        assert deleted.deleted_at
        recovered = repo.recover("c1", recovered_by="u8")
        assert recovered.status is CollectionStatus.ACTIVE
        assert recovered.deleted_at is None and recovered.deleted_by is None
        assert recovered.version == 3

    def test_double_delete_is_a_state_error(self, repo):
        repo.create(make())
        repo.soft_delete("c1", deleted_by="u")
        with pytest.raises(CollectionStateError) as exc:
            repo.soft_delete("c1", deleted_by="u")
        assert exc.value.error_code == "COLLECTION_ALREADY_DELETED"

    def test_recover_only_when_deleted(self, repo):
        repo.create(make())
        with pytest.raises(CollectionStateError) as exc:
            repo.recover("c1", recovered_by="u")
        assert exc.value.error_code == "COLLECTION_NOT_DELETED"
        assert repo.get("c1").version == 1

    def test_missing_collection(self, repo):
        with pytest.raises(CollectionNotFoundError):
            repo.soft_delete("ghost", deleted_by="u")
        with pytest.raises(CollectionNotFoundError):
            repo.recover("ghost", recovered_by="u")

    def test_hard_delete_only_when_deleted(self, repo):
        repo.create(make())
        with pytest.raises(CollectionStateError) as exc:
            repo.hard_delete("c1")
        assert exc.value.error_code == "COLLECTION_NOT_DELETED"
        assert repo.get("c1") is not None

    def test_hard_delete_removes_the_row_and_grantee_rows(self, repo, dynamodb):
        repo.create(make())
        repo.set_grant("c1", grant("u2"), updated_by="u")
        repo.set_grant("c1", grant("t1", GranteeKind.TEAM), updated_by="u")
        repo.soft_delete("c1", deleted_by="u")
        assert repo.hard_delete("c1") is True
        assert repo.get("c1") is None
        assert repo.list_by_grantee("u2").items == []
        assert repo.list_by_grantee("t1").items == []

    def test_hard_delete_replay_returns_false(self, repo):
        repo.create(make())
        repo.soft_delete("c1", deleted_by="u")
        assert repo.hard_delete("c1") is True
        assert repo.hard_delete("c1") is False

    def test_hard_delete_after_a_racing_recovery_removes_nothing(self, repo, monkeypatch):
        repo.create(make())
        repo.soft_delete("c1", deleted_by="u")
        real_get = repo.get
        state = {"recovered": False}

        def get_then_recover(collection_id, **kw):
            found = real_get(collection_id, **kw)
            if not state["recovered"]:
                state["recovered"] = True
                repo.recover(collection_id, recovered_by="u2")
            return found

        monkeypatch.setattr(repo, "get", get_then_recover)
        with pytest.raises(CollectionStateError):
            repo.hard_delete("c1")
        assert real_get("c1").status is CollectionStatus.ACTIVE

    def test_a_grant_added_during_hard_delete_is_not_orphaned(self, repo, monkeypatch):
        repo.create(make())
        repo.soft_delete("c1", deleted_by="u")
        real_get = repo.get
        state = {"raced": False}

        def get_then_grant(collection_id, **kw):
            found = real_get(collection_id, **kw)
            if not state["raced"]:
                state["raced"] = True
                repo.set_grant(collection_id, grant("late"), updated_by="u")
            return found

        monkeypatch.setattr(repo, "get", get_then_grant)
        assert repo.hard_delete("c1") is True
        assert repo.list_by_grantee("late").items == []

    def test_hard_delete_with_more_grantees_than_one_transaction_holds(self, repo):
        repo.create(make())
        ids = [f"u{i}" for i in range(105)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda g: repo.set_grant("c1", grant(g), updated_by="u"), ids))
        repo.soft_delete("c1", deleted_by="u")
        assert repo.hard_delete("c1") is True
        assert all(repo.list_by_grantee(g).items == [] for g in ("u0", "u99", "u104"))


class TestChildrenListing:
    def test_children_by_name_case_insensitive_with_full_rows(self, repo):
        repo.create(make("p", name="P"))
        for cid, name in (("a", "banana"), ("b", "Apple"), ("c", "cherry")):
            repo.create(make(cid, name=name, parent_id="p", path=["p"]))
        repo.set_grant("a", grant("u2"), updated_by="u")
        page = repo.list_children("p")
        assert [c.name for c in page.items] == ["Apple", "banana", "cherry"]
        assert page.next_token is None
        # Rows come back whole, so a permission check sees the grants.
        assert set(next(c for c in page.items if c.collection_id == "a").grants.users) == {"u2"}

    def test_deleted_children_are_hidden_unless_asked_for(self, repo):
        repo.create(make("p", name="P"))
        for cid in ("a", "b"):
            repo.create(make(cid, name=cid, parent_id="p", path=["p"]))
        repo.soft_delete("a", deleted_by="u")
        assert [c.collection_id for c in repo.list_children("p").items] == ["b"]
        assert [c.collection_id for c in repo.list_children("p", include_deleted=True).items] == [
            "a",
            "b",
        ]

    def test_paging_never_drops_the_resume_key(self, repo):
        repo.create(make("p", name="P"))
        ids = [f"c{i:02d}" for i in range(25)]
        for cid in ids:
            repo.create(make(cid, name=cid, parent_id="p", path=["p"]))
        seen, token, pages = [], None, 0
        while True:
            page = repo.list_children("p", limit=7, token=token)
            seen += [c.collection_id for c in page.items]
            pages += 1
            token = page.next_token
            if token is None:
                break
        assert seen == ids
        assert pages == 4

    def test_a_page_full_of_deleted_rows_still_resumes(self, repo):
        repo.create(make("p", name="P"))
        ids = [f"c{i:02d}" for i in range(30)]
        for cid in ids:
            repo.create(make(cid, name=cid, parent_id="p", path=["p"]))
        for cid in ids[:20]:
            repo.soft_delete(cid, deleted_by="u")
        seen, token = [], None
        while True:
            page = repo.list_children("p", limit=5, token=token)
            seen += [c.collection_id for c in page.items]
            token = page.next_token
            if token is None:
                break
        assert seen == ids[20:]

    def test_filtering_that_rejects_everything_returns_a_token_not_a_silent_end(self, repo):
        """More deleted rows than one page's query budget: the page is short but resumable."""
        repo.create(make("p", name="P"))
        ids = [f"c{i:03d}" for i in range(120)]
        for cid in ids:
            repo.create(make(cid, name=cid, parent_id="p", path=["p"]))
        for cid in ids[:110]:
            repo.soft_delete(cid, deleted_by="u")
        page = repo.list_children("p", limit=1)
        assert page.items == [] or len(page.items) == 1
        seen, token = [c.collection_id for c in page.items], page.next_token
        while token:
            page = repo.list_children("p", limit=1, token=token)
            seen += [c.collection_id for c in page.items]
            token = page.next_token
        assert seen == ids[110:]

    def test_root_listing_is_separate_from_children(self, repo):
        repo.create(make("r1", name="R"))
        repo.create(make("k1", name="K", parent_id="r1", path=["r1"]))
        assert [c.collection_id for c in repo.list_children(None).items] == ["r1"]


class TestTokens:
    def _token(self, payload):
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")

    def test_garbage_token(self, repo):
        with pytest.raises(InvalidPageTokenError):
            repo.list_children(None, token="!!!not-a-token")

    def test_token_with_the_wrong_keys(self, repo):
        with pytest.raises(InvalidPageTokenError):
            repo.list_children(None, token=self._token({"PK": f"TENANT#{TENANT}#X", "SK": "y"}))

    def test_token_from_another_tenant_is_refused(self, repo):
        token = self._token(
            {
                "PK": "TENANT#other#COLLECTION#c",
                "SK": "META#CORE",
                "parentKey": "TENANT#other#PARENT#ROOT",
                "nameKey": "a#c",
            }
        )
        with pytest.raises(InvalidPageTokenError):
            repo.list_children(None, token=token)

    def test_token_for_one_index_does_not_work_on_another(self, repo):
        repo.create(make("p", name="P"))
        for i in range(3):
            repo.create(make(f"c{i}", name=f"n{i}", parent_id="p", path=["p"]))
        token = repo.list_children("p", limit=1).next_token
        with pytest.raises(InvalidPageTokenError):
            repo.list_by_owner(USER, token=token)

    def test_limit_must_be_positive(self, repo):
        with pytest.raises(ValueError):
            repo.list_children(None, limit=0)
