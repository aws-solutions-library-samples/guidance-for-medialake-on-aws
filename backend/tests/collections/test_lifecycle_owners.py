"""The lifecycle consumer's owner rehoming and grant cleanup: member removed, user and team deleted."""

from __future__ import annotations

import pytest
from domain import lifecycle
from domain.errors import VersionConflictError
from domain.lifecycle_service import RowFailuresError
from domain.models import GranteeKind, GrantLevel

from .lifecycle_support import (
    ADMIN,
    OTHER,
    TEAM,
    USER,
    Tables,
    team_grant,
    team_owner,
    tenant_owner,
    user_owner,
)
from .support import TENANT


@pytest.fixture
def tables(dynamodb, clock):
    return Tables(dynamodb, clock)


def core_row(tables, collection_id):
    return tables.collections._table.get_item(
        Key={"PK": f"TENANT#{TENANT}#COLLECTION#{collection_id}", "SK": "META#CORE"}
    )["Item"]


class TestMemberRemoved:
    def build(self, tables):
        for cid in ("c1", "c2", "c3"):
            tables.collection(cid, owner=user_owner(USER))
        tables.collection("kept", owner=user_owner(OTHER))
        tables.share("kept", USER, GrantLevel.EDITOR)
        tables.share("kept", OTHER)
        tables.share("c1", USER)
        tables.share("c1", OTHER)
        tables.favorites.add(USER, "kept")
        tables.favorites.add(OTHER, "kept")

    def command(self, new_owner_id: str = ADMIN):
        return lifecycle.MemberRemoved(TENANT, ADMIN, USER, new_owner_id)

    def test_owned_collections_go_to_the_remover_and_the_grants_go(self, tables):
        self.build(tables)
        summary = tables.service().handle(self.command())
        assert summary.counts["owners_changed"] == 3
        assert all(tables.owner_of(c) == user_owner(ADMIN) for c in ("c1", "c2", "c3"))
        assert tables.owner_of("kept") == user_owner(OTHER)
        assert tables.grantees("kept") == {OTHER} and tables.grantees("c1") == {OTHER}
        assert tables.collections.list_by_grantee(USER).items == []
        assert tables.collections.list_by_grantee(OTHER).items == ["c1", "kept"]
        assert tables.favorites.list(USER).items == []
        assert [f.collection_id for f in tables.favorites.list(OTHER).items] == ["kept"]

    def test_the_row_carries_the_reason_the_relay_puts_in_the_event(self, tables):
        self.build(tables)
        tables.service().handle(self.command())
        assert core_row(tables, "c1")["owner_change_reason"] == "member_removed"
        assert tables.collections.get("c1").updated_by == ADMIN

    def test_the_grant_removal_carries_its_reason(self, tables):
        self.build(tables)
        tables.service().handle(self.command())
        assert core_row(tables, "kept")["last_grant_revoked_reason"] == "member_removed"

    def test_transfer_to_wins_over_the_remover(self, tables):
        self.build(tables)
        tables.service().handle(self.command("u-heir"))
        assert tables.owner_of("c2") == user_owner("u-heir")

    def test_with_no_new_owner_the_collections_become_the_tenants(self, tables):
        self.build(tables)
        tables.service().handle(self.command(""))
        assert tables.owner_of("c2") == tenant_owner()

    def test_removing_oneself_leaves_the_collections_to_the_tenant(self, tables):
        self.build(tables)
        tables.service().handle(self.command(USER))
        assert tables.owner_of("c2") == tenant_owner()

    def test_a_replay_changes_nothing(self, tables):
        self.build(tables)
        service = tables.service()
        service.handle(self.command())
        version = tables.collections.get("c2").version
        assert service.handle(self.command()).counts["owners_changed"] == 0
        assert tables.collections.get("c2").version == version

    def test_a_collection_transferred_in_between_keeps_its_new_owner(self, tables):
        self.build(tables)
        real = tables.collections
        calls = []

        class Racing:
            def __getattr__(self, name):
                return getattr(real, name)

            def change_owner(self, collection_id, new_owner, **kwargs):
                if collection_id == "c2" and not calls:
                    calls.append(1)
                    real.change_owner(
                        "c2",
                        user_owner("u-someone"),
                        updated_by="u",
                        expected_owner=user_owner(USER),
                    )
                return real.change_owner(collection_id, new_owner, **kwargs)

        summary = tables.service(collections=Racing()).handle(self.command())
        assert tables.owner_of("c2") == user_owner("u-someone")
        assert summary.counts["owners_skipped"] == 1 and summary.counts["owners_changed"] == 2

    def test_pages_of_one_row(self, tables):
        self.build(tables)
        tables.service(page_size=1).handle(self.command())
        assert tables.collections.list_by_owner(user_owner(USER)).items == []

    def test_a_failed_row_is_retried_alone(self, tables):
        self.build(tables)
        real = tables.collections
        broken = {"on": True}

        class Flaky:
            def __getattr__(self, name):
                return getattr(real, name)

            def change_owner(self, collection_id, *args, **kwargs):
                if collection_id == "c3" and broken["on"]:
                    raise RuntimeError("throttled")
                return real.change_owner(collection_id, *args, **kwargs)

        with pytest.raises(RowFailuresError):
            tables.service(collections=Flaky()).handle(self.command())
        assert tables.grantees("kept") == {OTHER}  # grants were still cleaned in the same pass
        assert tables.owner_of("c3") == user_owner(USER)
        broken["on"] = False
        summary = tables.service(collections=Flaky()).handle(self.command())
        assert summary.counts["owners_changed"] == 1
        assert tables.owner_of("c3") == user_owner(ADMIN)

    def test_a_grant_row_whose_collection_is_gone_is_cleaned(self, tables):
        tables.collection("c1", owner=user_owner(OTHER))
        tables.share("c1", USER)
        tables.collections._table.delete_item(
            Key={"PK": f"TENANT#{TENANT}#COLLECTION#c1", "SK": "META#CORE"}
        )
        summary = tables.service().handle(self.command())
        assert summary.counts["grant_rows_cleaned"] == 1
        assert tables.collections.list_by_grantee(USER).items == []

    def test_a_grant_row_with_no_grant_is_cleaned(self, tables):
        tables.collection("c1", owner=user_owner(OTHER))
        tables.share("c1", USER)
        tables.collections.remove_grant("c1", GranteeKind.USER, USER, updated_by="u")
        tables.collections._table.put_item(  # an interrupted write left the index row behind
            Item={
                "PK": f"TENANT#{TENANT}#GRANTEE#{USER}",
                "SK": "GRANT#c1",
                "granteeKey": f"TENANT#{TENANT}#GRANTEE#{USER}",
                "collectionKey": "c1",
            }
        )
        summary = tables.service().handle(self.command())
        assert summary.counts["grant_rows_cleaned"] == 1
        assert tables.collections.list_by_grantee(USER).items == []


class TestUserDeleted:
    def test_collections_still_owned_become_the_tenants_and_grants_go(self, tables):
        tables.collection("c1", owner=user_owner(USER))
        tables.collection("c2", owner=user_owner(OTHER))
        tables.share("c1", OTHER, GrantLevel.EDITOR)
        tables.share("c2", USER)
        tables.favorites.add(USER, "c2")
        tables.service().handle(lifecycle.UserDeleted(TENANT, ADMIN, USER))
        assert tables.owner_of("c1") == tenant_owner()
        assert core_row(tables, "c1")["owner_change_reason"] == "user_deleted"
        assert tables.grantees("c1") == {OTHER}  # other people's grants stay
        assert tables.grantees("c2") == set()
        assert core_row(tables, "c2")["last_grant_revoked_reason"] == "user_deleted"
        assert tables.favorites.list(USER).items == []
        assert tables.collections.list_by_owner(tenant_owner()).items == ["c1"]

    def test_after_a_member_removal_there_is_nothing_left_to_do(self, tables):
        tables.collection("c1", owner=user_owner(USER))
        tables.service().handle(lifecycle.MemberRemoved(TENANT, ADMIN, USER, ADMIN))
        summary = tables.service().handle(lifecycle.UserDeleted(TENANT, ADMIN, USER))
        assert summary.counts["owners_changed"] == 0
        assert tables.owner_of("c1") == user_owner(ADMIN)

    def test_a_replay_changes_nothing(self, tables):
        tables.collection("c1", owner=user_owner(USER))
        tables.service().handle(lifecycle.UserDeleted(TENANT, ADMIN, USER))
        again = tables.service().handle(lifecycle.UserDeleted(TENANT, ADMIN, USER))
        assert not any(again.counts[k] for k in ("owners_changed", "grants_removed"))


class TestTeamDeleted:
    def test_team_owned_collections_become_the_tenants_and_team_grants_go(self, tables):
        tables.collection("c1", owner=team_owner(TEAM))
        tables.collection("c2", owner=user_owner(OTHER))
        tables.collection("c3", owner=team_owner("team-2"))
        team_grant("c2", tables)
        tables.share("c2", USER)
        command = lifecycle.TeamDeleted(TENANT, ADMIN, TEAM)
        tables.service().handle(command)
        assert tables.owner_of("c1") == tenant_owner()
        assert core_row(tables, "c1")["owner_change_reason"] == "team_deleted"
        assert tables.owner_of("c3") == team_owner("team-2")
        assert tables.grantees("c2") == {USER}
        assert core_row(tables, "c2")["last_grant_revoked_reason"] == "team_deleted"
        assert tables.collections.list_by_grantee(TEAM).items == []
        again = tables.service().handle(command)
        assert not any(again.counts[k] for k in ("owners_changed", "grants_removed"))

    def test_a_user_grant_whose_id_equals_the_team_id_stays(self, tables):
        tables.collection("c1", owner=user_owner(OTHER))
        tables.share("c1", TEAM)
        tables.service().handle(lifecycle.TeamDeleted(TENANT, ADMIN, TEAM))
        assert tables.grantees("c1") == {TEAM}


class TestOwnerChangeWrite:
    def test_the_guard_refuses_a_stale_owner(self, tables):
        tables.collection("c1", owner=user_owner(USER))
        with pytest.raises(VersionConflictError):
            tables.collections.change_owner(
                "c1", tenant_owner(), updated_by="x", expected_owner=user_owner(OTHER)
            )

    def test_the_by_owner_index_follows(self, tables):
        tables.collection("c1", owner=user_owner(USER))
        tables.collections.change_owner(
            "c1", tenant_owner(), updated_by="x", expected_owner=user_owner(USER), reason="reassign"
        )
        assert tables.collections.list_by_owner(user_owner(USER)).items == []
        assert tables.collections.list_by_owner(tenant_owner()).items == ["c1"]
