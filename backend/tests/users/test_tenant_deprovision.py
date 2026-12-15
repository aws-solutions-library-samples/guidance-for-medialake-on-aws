"""Tenant cascade erasure in the users domain.

Exercises ``UserRepository.find_tenant_orphans`` and ``erase_tenant_memberships``
(the logic the deprovision worker runs on ``TenantDeletionRequested``): find the
members with no other tenant, delete the deleted tenant's membership rows and
clear stale active-tenant pointers, without touching other tenants'
memberships. Then the worker itself: identities are deleted before memberships,
and a failed identity delete fails the invocation with nothing erased and no ack.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src" / "users")
if _src not in sys.path:
    sys.path.insert(0, _src)

USERS_TABLE = "test-users-deprovision"


def _create_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=USERS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _add_membership(table, user_id: str, tenant_id: str):
    table.put_item(
        Item={
            "PK": f"USER#{user_id}",
            "SK": f"MEMBERSHIP#TENANT#{tenant_id}",
            "GSI1PK": f"TENANT#{tenant_id}",
            "GSI1SK": f"MEMBER#{user_id}",
            "user_id": user_id,
            "tenant_id": tenant_id,
            "role": "viewer",
        }
    )


def _set_active(table, user_id: str, tenant_id: str):
    table.put_item(
        Item={
            "PK": f"USER#{user_id}",
            "SK": "ACTIVE_TENANT",
            "tenant_id": tenant_id,
            "user_id": user_id,
        }
    )


def _repo():
    from infra.repositories import UserRepository

    return UserRepository(table_name=USERS_TABLE)


class TestEraseTenantMemberships:
    @mock_aws
    def test_deletes_only_the_target_tenants_memberships(self):
        table = _create_table()
        # u-both is in tenant-A + tenant-B; u-onlyA only in tenant-A.
        _add_membership(table, "u-both", "tenant-a")
        _add_membership(table, "u-both", "tenant-b")
        _add_membership(table, "u-onlyA", "tenant-a")

        assert _repo().erase_tenant_memberships("tenant-a") == 2
        # tenant-b membership for u-both survives (other tenants unaffected).
        remaining = table.get_item(
            Key={"PK": "USER#u-both", "SK": "MEMBERSHIP#TENANT#tenant-b"}
        ).get("Item")
        assert remaining is not None
        gone = table.get_item(Key={"PK": "USER#u-both", "SK": "MEMBERSHIP#TENANT#tenant-a"}).get(
            "Item"
        )
        assert gone is None

    @mock_aws
    def test_reports_orphaned_principals(self):
        table = _create_table()
        _add_membership(table, "u-both", "tenant-a")
        _add_membership(table, "u-both", "tenant-b")
        _add_membership(table, "u-onlyA", "tenant-a")

        # u-onlyA belongs to no other tenant → orphaned; u-both still has tenant-b.
        assert _repo().find_tenant_orphans("tenant-a") == ["u-onlyA"]

    @mock_aws
    def test_orphan_detection_reads_without_deleting(self):
        """Orphans are found BEFORE erasure, so a retry still sees every member."""
        table = _create_table()
        _add_membership(table, "u-onlyA", "tenant-a")

        repo = _repo()
        assert repo.find_tenant_orphans("tenant-a") == ["u-onlyA"]
        assert repo.find_tenant_orphans("tenant-a") == ["u-onlyA"]
        assert table.get_item(Key={"PK": "USER#u-onlyA", "SK": "MEMBERSHIP#TENANT#tenant-a"}).get(
            "Item"
        )

    @mock_aws
    def test_clears_stale_active_tenant_pointer(self):
        table = _create_table()
        _add_membership(table, "u-1", "tenant-a")
        _set_active(table, "u-1", "tenant-a")

        _repo().erase_tenant_memberships("tenant-a")

        active = table.get_item(Key={"PK": "USER#u-1", "SK": "ACTIVE_TENANT"}).get("Item")
        assert active is None  # pointer at the deleted tenant was cleared

    @mock_aws
    def test_preserves_active_pointer_to_other_tenant(self):
        table = _create_table()
        _add_membership(table, "u-both", "tenant-a")
        _add_membership(table, "u-both", "tenant-b")
        _set_active(table, "u-both", "tenant-b")  # active is NOT the deleted tenant

        _repo().erase_tenant_memberships("tenant-a")

        active = table.get_item(Key={"PK": "USER#u-both", "SK": "ACTIVE_TENANT"}).get("Item")
        assert active is not None
        assert active["tenant_id"] == "tenant-b"

    @mock_aws
    def test_empty_tenant_is_noop(self):
        _create_table()
        assert _repo().erase_tenant_memberships("tenant-none") == 0
        assert _repo().find_tenant_orphans("tenant-none") == []

    @mock_aws
    def test_transient_count_error_never_reports_orphan(self):
        """A DynamoDB read error must NOT be interpreted as "0 memberships".

        Previously ``_count_memberships`` swallowed ``ClientError`` and returned 0,
        so a throttle during deletion of tenant-a reported u-both orphaned and the
        worker deleted their Cognito identity while tenant-b membership survived.
        The error must propagate so EventBridge retry / DLQ engages instead.
        """
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        table = _create_table()
        _add_membership(table, "u-both", "tenant-a")
        _add_membership(table, "u-both", "tenant-b")

        repo = _repo()
        real_query = repo._table.query

        def flaky_query(**kwargs):
            if "IndexName" not in kwargs:  # the per-user membership read
                raise ClientError(
                    {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
                    "Query",
                )
            return real_query(**kwargs)

        with (
            patch.object(repo._table, "query", side_effect=flaky_query),
            pytest.raises(ClientError),
        ):
            repo.find_tenant_orphans("tenant-a")


# ---------------------------------------------------------------------------
# Worker: ordering, retry safety, ack
# ---------------------------------------------------------------------------


class _FakeCognito:
    class exceptions:  # noqa: N801 - mirrors boto3's client.exceptions namespace
        class UserNotFoundException(Exception):
            pass

    def __init__(
        self,
        fail_for: set[str] | None = None,
        gone: set[str] | None = None,
        federated: dict[str, str] | None = None,
    ):
        self.fail_for = fail_for or set()
        self.gone = gone or set()
        # sub -> username for SSO users, whose username is not their sub.
        self.federated = federated or {}
        self.deleted: list[str] = []

    def list_users(self, UserPoolId: str, Filter: str, Limit: int) -> dict:  # noqa: N803
        sub = Filter.split('"')[1]
        username = self.federated.get(sub)
        return {"Users": [{"Username": username}] if username else []}

    def admin_delete_user(self, UserPoolId: str, Username: str) -> None:  # noqa: N803
        from botocore.exceptions import ClientError

        if Username in self.fail_for:
            raise ClientError(
                {"Error": {"Code": "TooManyRequestsException", "Message": "x"}}, "AdminDeleteUser"
            )
        if Username in self.gone or Username in self.federated:
            raise self.exceptions.UserNotFoundException()
        self.deleted.append(Username)


def _worker(monkeypatch, cognito):
    _workers = str(Path(__file__).resolve().parents[2] / "src" / "users" / "workers")
    if _workers not in sys.path:
        sys.path.insert(0, _workers)
    import deprovision_tenant.handler as worker

    published: list = []
    monkeypatch.setattr(worker, "COGNITO_USER_POOL_ID", "pool-1")
    monkeypatch.setattr(worker, "_member_repo", _repo())
    monkeypatch.setattr(worker, "_cognito", cognito)

    def _publish(event):
        # The bus accepted it: an event id, as `publish_event` returns.
        published.append(event)
        return f"evt-{len(published)}"

    monkeypatch.setattr(worker, "publish_event", _publish)
    return worker, published


def _event(tenant_id: str = "tenant-a") -> dict:
    return {"detail": {"tenant_id": tenant_id, "erasure_contract_version": "1"}}


class TestDeprovisionWorker:
    @mock_aws
    def test_erases_orphans_then_memberships_then_acks(self, monkeypatch):
        table = _create_table()
        _add_membership(table, "u-onlyA", "tenant-a")
        _add_membership(table, "u-both", "tenant-a")
        _add_membership(table, "u-both", "tenant-b")
        cognito = _FakeCognito()
        worker, published = _worker(monkeypatch, cognito)

        worker.handler.__wrapped__(_event(), None)

        assert cognito.deleted == ["u-onlyA"]
        assert _repo().find_tenant_orphans("tenant-a") == []
        (ack,) = [e for e in published if e.detail_type == "TenantDataErased"]
        assert (ack.memberships_deleted, ack.principals_erased) == (2, 1)
        # Other domains (Me) erase what they hold about the person.
        gone = [e for e in published if e.detail_type == "UserDeleted"]
        assert [(e.user_id, e.tenant_id, e.identity_deleted) for e in gone] == [
            ("u-onlyA", "tenant-a", True)
        ]

    @mock_aws
    def test_erases_every_members_tenant_scoped_rows_and_only_this_tenants(self, monkeypatch):
        """Profile, settings and favorites live under TENANT#t#USER#u; tenant erasure erases them."""
        table = _create_table()
        _add_membership(table, "u-both", "tenant-a")
        _add_membership(table, "u-both", "tenant-b")
        for sk in ("PROFILE", "SETTINGS", "FAV#asset#999"):
            table.put_item(Item={"PK": "TENANT#tenant-a#USER#u-both", "SK": sk})
        table.put_item(Item={"PK": "TENANT#tenant-b#USER#u-both", "SK": "PROFILE"})
        worker, published = _worker(monkeypatch, _FakeCognito())

        worker.handler.__wrapped__(_event(), None)

        keys = {(i["PK"], i["SK"]) for i in table.scan()["Items"]}
        assert not any(pk.startswith("TENANT#tenant-a#") for pk, _ in keys), keys
        assert ("TENANT#tenant-b#USER#u-both", "PROFILE") in keys
        assert published

    @mock_aws
    def test_a_failed_identity_delete_erases_nothing_and_does_not_ack(self, monkeypatch):
        """The invocation fails so Lambda retries; members stay discoverable for the retry."""
        table = _create_table()
        _add_membership(table, "u-ok", "tenant-a")
        _add_membership(table, "u-throttled", "tenant-a")
        cognito = _FakeCognito(fail_for={"u-throttled"})
        worker, published = _worker(monkeypatch, cognito)

        with pytest.raises(RuntimeError, match="could not be deleted"):
            worker.handler.__wrapped__(_event(), None)

        assert cognito.deleted == ["u-ok"]  # every user is still attempted
        assert published == []
        assert sorted(_repo().find_tenant_orphans("tenant-a")) == ["u-ok", "u-throttled"]

        # Retry once Cognito recovers: the already-deleted identity is not recounted.
        cognito.fail_for.clear()
        cognito.gone = {"u-ok"}
        worker.handler.__wrapped__(_event(), None)
        (ack,) = [e for e in published if e.detail_type == "TenantDataErased"]
        assert (ack.memberships_deleted, ack.principals_erased) == (2, 1)

    @mock_aws
    def test_missing_pool_config_fails_instead_of_skipping_identities(self, monkeypatch):
        table = _create_table()
        _add_membership(table, "u-onlyA", "tenant-a")
        worker, published = _worker(monkeypatch, _FakeCognito())
        monkeypatch.setattr(worker, "COGNITO_USER_POOL_ID", "")

        with pytest.raises(RuntimeError, match="COGNITO_USER_POOL_ID"):
            worker.handler.__wrapped__(_event(), None)
        assert published == []

    @mock_aws
    def test_federated_identity_is_deleted_by_its_username(self, monkeypatch):
        """An SSO user's username is not their sub; the miss must not read as deleted."""
        sub = "0a1b2c3d-1111-2222-3333-444455556666"
        table = _create_table()
        _add_membership(table, sub, "tenant-a")
        cognito = _FakeCognito(federated={sub: "AcmeSSO_person@example.com"})
        worker, published = _worker(monkeypatch, cognito)

        worker.handler.__wrapped__(_event(), None)

        assert cognito.deleted == ["AcmeSSO_person@example.com"]
        (ack,) = [e for e in published if e.detail_type == "TenantDataErased"]
        assert ack.principals_erased == 1


_ME_SK_FAMILIES = (
    "PROFILE",
    "SETTINGS",
    "FAV#asset#a-1",
    "RECENT#ASSET#a-1",
    "SEARCH_PREFS",
    "SEARCHHIST#9999_x",
    "SAVEDSEARCH#9999_y",
)


def _seed_user_partition(table, tenant_id: str, user_id: str) -> None:
    for sk in _ME_SK_FAMILIES:
        table.put_item(Item={"PK": f"TENANT#{tenant_id}#USER#{user_id}", "SK": sk})


def _partition(table, tenant_id: str, user_id: str) -> list[dict]:
    from boto3.dynamodb.conditions import Key

    return table.query(KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant_id}#USER#{user_id}"))[
        "Items"
    ]


class TestErasePerUserTenantData:
    """Tenant and user deletion remove the per-tenant user data, not only memberships."""

    @mock_aws
    def test_tenant_erasure_removes_every_users_partition_in_that_tenant_only(self, monkeypatch):
        table = _create_table()
        _add_membership(table, "u-1", "tenant-a")
        _seed_user_partition(table, "tenant-a", "u-1")
        # Removed from tenant-a earlier: no membership row, partition still there.
        _seed_user_partition(table, "tenant-a", "u-former")
        _seed_user_partition(table, "tenant-b", "u-1")
        # A tenant whose id shares a prefix must not be touched.
        _seed_user_partition(table, "tenant-a2", "u-1")

        from tests.users.test_deprovision_worker_erases_user_data import _load_worker

        deleted = _load_worker(monkeypatch)._erase_tenant_user_records(table, "tenant-a")

        assert deleted == 2 * len(_ME_SK_FAMILIES)
        assert _partition(table, "tenant-a", "u-1") == []
        assert _partition(table, "tenant-a", "u-former") == []
        assert len(_partition(table, "tenant-b", "u-1")) == len(_ME_SK_FAMILIES)
        assert len(_partition(table, "tenant-a2", "u-1")) == len(_ME_SK_FAMILIES)
