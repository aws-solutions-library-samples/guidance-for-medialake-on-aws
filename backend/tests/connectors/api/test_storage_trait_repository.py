"""The repository decides by what a record has, not by its type: a bucket, a landing
bucket, a status. Against moto.

* the storage registry row is written for any connector with a bucket, and for none
  without one;
* a landing bucket is registered once the provisioning run knows it;
* the sync lock refuses a connector in ``awaiting_setup``;
* ``first_copy_started_at`` is set once;
* a sync history row keeps its ``mode``.
"""

from __future__ import annotations

import boto3
import pytest
from domain.storage_identity import StorageOverlap
from moto import mock_aws

from connectors.api.repository import ConnectorRepository

TABLE = "test-connectors"
TENANT = "t1"


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": name, "AttributeType": "S"}
                for name in ("PK", "SK", *(f"GSI{n}{k}" for n in (1, 2, 3) for k in ("PK", "SK")))
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": f"GSI{n}",
                    "KeySchema": [
                        {"AttributeName": f"GSI{n}PK", "KeyType": "HASH"},
                        {"AttributeName": f"GSI{n}SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
                for n in (1, 2, 3)
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield ConnectorRepository(connectors_table_name=TABLE, version_table_name="v")


def _create(repo, connector_type, config, tenant=TENANT, **extra):
    return repo.create_connector(
        tenant,
        {"name": "c", "connector_type": connector_type, "config": config, **extra},
        "u1",
    )


class TestRegistryByBucket:
    def test_a_connector_of_any_type_with_a_bucket_is_registered(self, repo):
        item = _create(repo, "fake-landing", {"bucketName": "media", "prefix": "a/"})

        registered, rev = repo.storage_registered(TENANT, "media")

        assert registered == {item["connector_id"]: "a/"}
        assert rev == 1

    def test_a_second_connector_of_that_type_on_an_overlapping_prefix_is_refused(self, repo):
        _create(repo, "fake-landing", {"bucketName": "media", "prefix": "a/"})

        with pytest.raises(StorageOverlap):
            _create(repo, "fake-landing", {"bucketName": "media", "prefix": "a/b/"})

    def test_the_same_bucket_in_another_tenant_is_not_an_overlap(self, repo):
        _create(repo, "fake-landing", {"bucketName": "media"}, tenant="t1")
        _create(repo, "fake-landing", {"bucketName": "media"}, tenant="t2")

    def test_a_connector_with_no_bucket_writes_no_registry_row(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "theirs", "projectId": "p"})

        assert item["connector_id"]
        scanned = repo._connectors_table.scan()["Items"]
        assert [row["SK"] for row in scanned if row["PK"].startswith("TENANT#t1#STORAGE#")] == []


class TestLandingBucketRegistration:
    def test_the_storage_root_of_a_landing_connector_is_its_whole_landing_bucket(self, repo):
        record = {
            "landing_bucket_name": "ml-dev-connector-aaaa-x1",
            "config": {"sourceBucket": "t"},
        }

        assert repo.storage_root(record) == ("ml-dev-connector-aaaa-x1", "")

    def test_the_landing_bucket_wins_over_a_setting_of_the_same_record(self, repo):
        record = {"landing_bucket_name": "landing", "config": {"bucketName": "customer"}}

        assert repo.storage_root(record) == ("landing", "")

    def test_registering_once_the_bucket_is_known_writes_the_row(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "theirs"})

        repo.register_storage(TENANT, item["connector_id"], "landing-1", "")

        registered, rev = repo.storage_registered(TENANT, "landing-1")
        assert registered == {item["connector_id"]: ""}
        assert rev == 1

    def test_registering_twice_is_a_no_op(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "theirs"})
        repo.register_storage(TENANT, item["connector_id"], "landing-1", "")

        repo.register_storage(TENANT, item["connector_id"], "landing-1", "")

        assert repo.storage_registered(TENANT, "landing-1")[1] == 1

    def test_another_connector_on_the_same_bucket_is_refused(self, repo):
        first = _create(repo, "fake-landing", {"sourceBucket": "a"})
        second = _create(repo, "fake-landing", {"sourceBucket": "b"})
        repo.register_storage(TENANT, first["connector_id"], "landing-1", "")

        with pytest.raises(StorageOverlap) as err:
            repo.register_storage(TENANT, second["connector_id"], "landing-1", "")

        assert err.value.existing_connector_id == first["connector_id"]
        assert list(repo.storage_registered(TENANT, "landing-1")[0]) == [first["connector_id"]]

    def test_the_same_bucket_name_in_another_tenant_is_allowed(self, repo):
        first = _create(repo, "fake-landing", {"sourceBucket": "a"}, tenant="t1")
        other = _create(repo, "fake-landing", {"sourceBucket": "a"}, tenant="t2")

        repo.register_storage("t1", first["connector_id"], "landing-1", "")
        repo.register_storage("t2", other["connector_id"], "landing-1", "")

    def test_no_bucket_registers_nothing(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"})

        repo.register_storage(TENANT, item["connector_id"], "", "")

        assert repo.storage_registered(TENANT, "")[0] == {}

    def test_deleting_the_connector_frees_its_landing_registration(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"})
        repo.register_storage(TENANT, item["connector_id"], "landing-1", "")
        record = {
            **repo.get_connector(item["connector_id"], TENANT),
            "landing_bucket_name": "landing-1",
        }

        repo.apply_change(
            TENANT,
            item["connector_id"],
            {"status": "deleted"},
            "u1",
            current=record,
            record_events=lambda _after: [],
            release_storage=True,
        )

        assert repo.storage_registered(TENANT, "landing-1")[0] == {}


class TestSyncLock:
    def test_a_connector_waiting_for_its_setup_cannot_take_the_lock(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"}, status="awaiting_setup")

        assert repo.acquire_sync_lock(TENANT, item["connector_id"], "job-1") is False

        record = repo.get_connector(item["connector_id"], TENANT)
        assert record["status"] == "awaiting_setup"
        assert record.get("active_sync_job_id") in (None, "NONE")

    @pytest.mark.parametrize("status", ["active", "error", "inactive"])
    def test_any_other_connector_takes_it_and_becomes_syncing(self, repo, status):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"}, status=status)

        assert repo.acquire_sync_lock(TENANT, item["connector_id"], "job-1") is True

        record = repo.get_connector(item["connector_id"], TENANT)
        assert (record["status"], record["active_sync_job_id"]) == ("syncing", "job-1")

    def test_a_second_sync_is_still_refused_while_one_runs(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"}, status="active")
        assert repo.acquire_sync_lock(TENANT, item["connector_id"], "job-1") is True

        assert repo.acquire_sync_lock(TENANT, item["connector_id"], "job-2") is False


class TestFirstCopyStarted:
    def test_it_is_set_once(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"}, status="active")
        cid = item["connector_id"]
        assert repo.get_connector(cid, TENANT).get("first_copy_started_at") is None

        assert repo.mark_first_copy_started(TENANT, cid) is True
        first = repo.get_connector(cid, TENANT)["first_copy_started_at"]
        assert repo.mark_first_copy_started(TENANT, cid) is False

        assert repo.get_connector(cid, TENANT)["first_copy_started_at"] == first

    def test_it_changes_nothing_else_and_not_the_config_revision(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"}, status="active")
        cid = item["connector_id"]
        before = repo.get_connector(cid, TENANT)

        repo.mark_first_copy_started(TENANT, cid)

        after = repo.get_connector(cid, TENANT)
        changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
        assert changed == {"first_copy_started_at"}

    def test_a_connector_that_is_gone_is_not_created_by_it(self, repo):
        assert repo.mark_first_copy_started(TENANT, "no-such-connector") is False
        assert repo._connectors_table.scan()["Items"] == []

    def test_another_tenants_connector_is_not_marked(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"}, tenant="t2")

        assert repo.mark_first_copy_started(TENANT, item["connector_id"]) is False
        assert repo.get_connector(item["connector_id"], "t2").get("first_copy_started_at") is None


class TestListByStatus:
    """``awaiting_setup`` is a status like any other to the list and its filter."""

    def _listed(self, repo, tenant=TENANT, **kwargs):
        items, _cursor = repo.list_connectors(tenant_id=tenant, limit=50, **kwargs)
        return {i["connector_id"] for i in items}

    def test_the_filter_returns_the_awaiting_connectors_only(self, repo):
        waiting = _create(repo, "fake-landing", {"sourceBucket": "a"}, status="awaiting_setup")
        live = _create(repo, "fake-landing", {"sourceBucket": "b"}, status="active")

        assert self._listed(repo, status="awaiting_setup") == {waiting["connector_id"]}
        assert self._listed(repo, status="active") == {live["connector_id"]}

    def test_the_unfiltered_list_holds_both(self, repo):
        waiting = _create(repo, "fake-landing", {"sourceBucket": "a"}, status="awaiting_setup")
        live = _create(repo, "fake-landing", {"sourceBucket": "b"}, status="active")

        assert self._listed(repo) == {waiting["connector_id"], live["connector_id"]}

    def test_another_tenants_awaiting_connector_is_not_listed(self, repo):
        _create(repo, "fake-landing", {"sourceBucket": "a"}, status="awaiting_setup", tenant="t2")

        assert self._listed(repo, status="awaiting_setup") == set()


class TestSyncHistoryMode:
    @pytest.mark.parametrize("mode", ["count", "copy"])
    def test_the_history_row_keeps_the_mode(self, repo, mode):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"}, status="active")

        row = repo.create_sync_record(TENANT, item["connector_id"], "manual", "u1", mode=mode)

        assert row["mode"] == mode
        history = repo.list_sync_history(TENANT, item["connector_id"], 10)
        assert [h["mode"] for h in history] == [mode]

    def test_a_row_without_a_mode_has_none(self, repo):
        item = _create(repo, "fake-landing", {"sourceBucket": "a"}, status="active")

        row = repo.create_sync_record(TENANT, item["connector_id"], "manual", "u1")

        assert "mode" not in row
