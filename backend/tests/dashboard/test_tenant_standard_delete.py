"""Tenant-standard delete cannot erase a concurrent newer version.

``delete_tenant_standard`` was get → put-history → UNCONDITIONAL delete. An
update that committed N+1 between the read and the delete was erased, and
history held only N, so the committed version was unrecoverable while both
calls returned success. The delete is now one TransactWriteItems (history Put
+ Delete conditioned on ``version``) and an optional ``expected_version`` lets
the client refuse to delete what it has not seen.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from infra import repositories as repo_mod
from infra.repositories import DashboardRepository, VersionConflictError

from .conftest import TEST_TENANT_ID

TABLE = "test-dashboard-table"


def _repo(ddb) -> DashboardRepository:
    return DashboardRepository(TABLE, dynamodb_resource=ddb)


def _standard(ddb, version: int):
    ddb.Table(TABLE).put_item(
        Item={
            "PK": f"TENANT#{TEST_TENANT_ID}",
            "SK": "DASHBOARD#standard",
            "tenant_id": TEST_TENANT_ID,
            "version": version,
            "widgets": [{"id": f"w{version}"}],
            "enforcement": {"allow_user_customization": True},
        }
    )


def _current(ddb):
    return (
        ddb.Table(TABLE)
        .get_item(Key={"PK": f"TENANT#{TEST_TENANT_ID}", "SK": "DASHBOARD#standard"})
        .get("Item")
    )


def _history_versions(repo) -> list[int]:
    return [int(h["snapshot_version"]) for h in repo.list_tenant_standard_versions(TEST_TENANT_ID)]


class TestDeleteIsConditionalAndAtomic:
    def test_plain_delete_snapshots_exactly_the_removed_version(self, ddb_resource):
        _standard(ddb_resource, 3)
        repo = _repo(ddb_resource)

        deleted = repo.delete_tenant_standard(TEST_TENANT_ID)

        assert deleted["version"] == 3
        assert _current(ddb_resource) is None
        assert _history_versions(repo) == [3]

    def test_concurrent_update_between_read_and_delete_is_not_erased(self, ddb_resource):
        """The racing update lands N+1 after our read; the conditional delete must
        fail (409) and N+1 must survive — with no stale history row written."""
        _standard(ddb_resource, 1)
        repo = _repo(ddb_resource)
        real_get = repo._table.get_item

        def _read_then_race(**kwargs):
            response = real_get(**kwargs)
            _standard(ddb_resource, 2)  # another writer commits v2 right after our read
            return response

        with (
            patch.object(repo._table, "get_item", side_effect=_read_then_race),
            pytest.raises(VersionConflictError),
        ):
            repo.delete_tenant_standard(TEST_TENANT_ID)

        survivor = _current(ddb_resource)
        assert survivor is not None and int(survivor["version"]) == 2
        assert _history_versions(repo) == []

    def test_stale_expected_version_is_rejected_without_touching_the_row(self, ddb_resource):
        _standard(ddb_resource, 4)
        repo = _repo(ddb_resource)

        with pytest.raises(VersionConflictError):
            repo.delete_tenant_standard(TEST_TENANT_ID, expected_version=3)

        assert int(_current(ddb_resource)["version"]) == 4
        assert _history_versions(repo) == []

    def test_matching_expected_version_deletes(self, ddb_resource):
        _standard(ddb_resource, 4)
        repo = _repo(ddb_resource)

        assert repo.delete_tenant_standard(TEST_TENANT_ID, expected_version=4)["version"] == 4
        assert _current(ddb_resource) is None

    def test_missing_record_is_none_not_an_error(self, ddb_resource):
        assert _repo(ddb_resource).delete_tenant_standard(TEST_TENANT_ID) is None

    def test_history_and_delete_travel_in_one_transaction(self, ddb_resource):
        _standard(ddb_resource, 2)
        repo = _repo(ddb_resource)
        client = repo_mod._get_client()

        with patch.object(client, "transact_write_items", wraps=client.transact_write_items) as spy:
            repo.delete_tenant_standard(TEST_TENANT_ID)

        items = spy.call_args.kwargs["TransactItems"]
        kinds = sorted(next(iter(i)) for i in items)
        assert kinds == ["Delete", "Put"]
        delete = next(i["Delete"] for i in items if "Delete" in i)
        assert delete["ConditionExpression"] == "#v = :expected"
        assert delete["ExpressionAttributeValues"][":expected"] == {"N": "2"}
