"""Tenant admin is counted from every route: role, team and direct grant.

The last-admin rule asks whether a change would leave the tenant without any
active holder of ``*:*``. These tests build real rows (moto) with the same
writers production uses and check each route to admin and each kind of change.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities.membership import MembershipStatus, MembershipStore
from shared_utilities.membership_types import MemberRole
from shared_utilities.system_permission_sets import (
    TENANT_ADMINISTRATORS_ID,
    seed_tenant_system_sets,
    user_pk,
)
from shared_utilities.tenant_admins import Change, LastAdminError, TenantAdmins

T = "t1"


def _table(ddb, name: str, gsis: tuple[str, ...]):
    attrs = [
        {"AttributeName": "PK", "AttributeType": "S"},
        {"AttributeName": "SK", "AttributeType": "S"},
    ]
    indexes = []
    for gsi in gsis:
        attrs += [
            {"AttributeName": f"{gsi}PK", "AttributeType": "S"},
            {"AttributeName": f"{gsi}SK", "AttributeType": "S"},
        ]
        indexes.append(
            {
                "IndexName": gsi,
                "KeySchema": [
                    {"AttributeName": f"{gsi}PK", "KeyType": "HASH"},
                    {"AttributeName": f"{gsi}SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        )
    return ddb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=attrs,
        GlobalSecondaryIndexes=indexes,
        BillingMode="PAY_PER_REQUEST",
    )


class World:
    def __init__(self) -> None:
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        self.users = _table(ddb, "users", ("GSI1",))
        self.perms = _table(ddb, "perms", ("GSI1", "GSI2"))
        self.teams = _table(ddb, "teams", ("GSI1",))
        seed_tenant_system_sets(self.perms, T, is_default=False)
        self.store = MembershipStore(self.users)
        self.admins = TenantAdmins(
            users_table=self.users, permissions_table=self.perms, teams_table=self.teams
        )

    def member(self, user: str, role: MemberRole = MemberRole.VIEWER) -> None:
        self.store.add(user, T, role=role)

    def team(self, team_id: str, *, sets: tuple[str, ...] = (), status: str = "active") -> None:
        self.teams.put_item(
            Item={"PK": f"TENANT#{T}#TEAM#{team_id}", "SK": "METADATA", "status": status}
        )
        for ps in sets:
            self._assign("TEAM", team_id, ps)

    def join(self, team_id: str, user: str) -> None:
        self.teams.put_item(Item={"PK": f"TENANT#{T}#TEAM#{team_id}", "SK": f"MEMBER#{user}"})

    def grant(self, user: str, ps: str = TENANT_ADMINISTRATORS_ID) -> None:
        self._assign("USER", user, ps)

    def _assign(self, principal_type: str, principal_id: str, ps: str) -> None:
        self.perms.put_item(
            Item={
                "PK": f"TENANT#{T}#{principal_type}#{principal_id}",
                "SK": f"PS_ASSIGNMENT#{ps}",
                "GSI2PK": f"TENANT#{T}#PS#{ps}",
                "GSI2SK": f"{principal_type}#{principal_id}",
                "permission_set_id": ps,
            }
        )

    def custom_set(self, ps: str, permissions: dict[str, bool], status: str = "active") -> None:
        self.perms.put_item(
            Item={
                "PK": f"TENANT#{T}#PS#{ps}",
                "SK": "METADATA",
                "GSI1PK": f"TENANT#{T}#PERMISSION_SETS",
                "GSI1SK": f"PS#{ps}",
                "permission_set_id": ps,
                "permissions": permissions,
                "status": status,
            }
        )


@pytest.fixture
def w():
    with mock_aws():
        yield World()


class TestRoutes:
    def test_the_admin_role(self, w):
        w.member("a", MemberRole.ADMIN)
        w.member("v")
        assert w.admins.holders(T) == {"a"}

    def test_a_team_holding_the_admin_set(self, w):
        w.member("a", MemberRole.NONE)
        w.team("ops", sets=(TENANT_ADMINISTRATORS_ID,))
        w.join("ops", "a")
        assert w.admins.holders(T) == {"a"}

    def test_a_direct_grant(self, w):
        w.member("a")
        w.grant("a")
        assert w.admins.holders(T) == {"a"}

    def test_a_custom_set_carrying_the_wildcard(self, w):
        w.member("a")
        w.custom_set("ps-root", {"*:*": True})
        w.grant("a", "ps-root")
        assert w.admins.holders(T) == {"a"}

    def test_narrower_sets_are_not_admin(self, w):
        w.member("a")
        w.custom_set("ps-assets", {"assets:*": True})
        w.grant("a", "ps-assets")
        assert w.admins.holders(T) == set()

    def test_suspended_members_do_not_count(self, w):
        w.member("a", MemberRole.ADMIN)
        w.store.set_status("a", T, MembershipStatus.SUSPENDED, expected={MembershipStatus.ACTIVE})
        assert w.admins.holders(T) == set()

    def test_a_grant_to_someone_outside_the_tenant_does_not_count(self, w):
        w.grant("gone")
        assert w.admins.holders(T) == set()

    def test_a_deleted_team_does_not_count(self, w):
        w.member("a", MemberRole.NONE)
        w.team("ops", sets=(TENANT_ADMINISTRATORS_ID,), status="deleted")
        w.join("ops", "a")
        assert w.admins.holders(T) == set()

    def test_an_archived_set_does_not_count(self, w):
        w.member("a")
        w.custom_set("ps-root", {"*:*": True}, status="archived")
        w.grant("a", "ps-root")
        assert w.admins.holders(T) == set()


class TestLastAdmin:
    def test_demoting_the_only_admin_is_refused(self, w):
        w.member("a", MemberRole.ADMIN)
        assert w.admins.would_remove_last_admin(T, Change(role_of="a"))

    def test_demoting_is_fine_when_admin_also_comes_from_a_team(self, w):
        w.member("a", MemberRole.ADMIN)
        w.team("ops", sets=(TENANT_ADMINISTRATORS_ID,))
        w.join("ops", "a")
        assert not w.admins.would_remove_last_admin(T, Change(role_of="a"))

    def test_removing_the_only_team_admin_from_the_team_is_refused(self, w):
        w.member("a", MemberRole.NONE)
        w.team("ops", sets=(TENANT_ADMINISTRATORS_ID,))
        w.join("ops", "a")
        assert w.admins.would_remove_last_admin(T, Change(team_member=("ops", "a")))
        assert w.admins.would_remove_last_admin(T, Change(team="ops"))

    def test_suspending_or_removing_the_only_admin_is_refused(self, w):
        w.member("a")
        w.grant("a")
        assert w.admins.would_remove_last_admin(T, Change(member="a"))

    def test_unassigning_or_archiving_the_last_route_is_refused(self, w):
        w.member("a")
        w.custom_set("ps-root", {"*:*": True})
        w.grant("a", "ps-root")
        assert w.admins.would_remove_last_admin(T, Change(assignment=("USER", "a", "ps-root")))
        assert w.admins.would_remove_last_admin(T, Change(permission_set="ps-root"))

    def test_another_admin_makes_any_change_fine(self, w):
        w.member("a", MemberRole.ADMIN)
        w.member("b")
        w.grant("b")
        assert not w.admins.would_remove_last_admin(T, Change(member="a"))
        assert not w.admins.would_remove_last_admin(T, Change(member="b"))

    def test_guard_raises_a_typed_409(self, w):
        w.member("a", MemberRole.ADMIN)
        with pytest.raises(LastAdminError) as err:
            w.admins.guard(T, Change(member="a"))
        assert err.value.status_code == 409
        assert err.value.error_code == "CANNOT_REMOVE_LAST_ADMIN"
        w.admins.guard(T, Change(member="someone-else"))  # no raise

    def test_a_tenant_with_no_admin_does_not_block_changes(self, w):
        """Nothing to protect: refusing would only stop people fixing it."""
        w.member("v")
        assert not w.admins.would_remove_last_admin(T, Change(member="v"))


def test_the_user_key_shape_matches_the_seed():
    assert user_pk(T, "a") == f"TENANT#{T}#USER#a"
