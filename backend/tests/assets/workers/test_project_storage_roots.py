"""The storage-root repository and the projection worker, against a moto table."""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

TABLE = "test-assets-table"

pytestmark = pytest.mark.real_storage_roots


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import infra.storage_root_repository as mod

        mod._dynamodb = None
        yield ddb.Table(TABLE)
        mod._dynamodb = None


@pytest.fixture
def repo(table):
    from infra.storage_root_repository import StorageRootRepository

    return StorageRootRepository(TABLE)


def _event(detail_type="ConnectorUpdated", rev=1, **detail):
    body = {
        "connector_id": "c-1",
        "tenant_id": "t1",
        "config_rev": rev,
        "connector_type": "s3",
        "ingest_state": "enabled",
        "storage": {
            "provider": "s3",
            "bucket": "acme",
            "region": "eu-west-1",
            "prefix": "in/",
            "ownership": "customer",
        },
        "event_id": f"ev-{rev}",
        **detail,
    }
    return detail_type, body


def _root(detail_type="ConnectorUpdated", rev=1, **detail):
    from domain.storage_roots import root_from_connector_event

    dt, body = _event(detail_type, rev, **detail)
    return root_from_connector_event(dt, body, now_iso="2026-11-17T00:00:00Z")


class TestRepository:
    def test_stores_and_reads_a_root(self, repo, table):
        assert repo.put_if_newer(_root(rev=1))
        item = table.get_item(Key={"PK": "TENANT#t1#ROOT#c-1", "SK": "ROOT"})["Item"]
        assert item["entity_type"] == "storage_root"
        assert repo.get("t1", "c-1") == _root(rev=1)

    def test_only_a_newer_revision_is_written(self, repo):
        assert repo.put_if_newer(_root(rev=3, name="three"))
        assert not repo.put_if_newer(_root(rev=3, name="again"))
        assert not repo.put_if_newer(_root(rev=2, name="older"))
        assert repo.get("t1", "c-1").name == "three"
        assert repo.put_if_newer(_root(rev=4, name="four"))
        assert repo.get("t1", "c-1").name == "four"

    def test_no_root_is_written_while_the_tenant_is_being_erased(self, repo, table):
        """A connector event arriving after the erasure began (a sync still running) is refused."""
        from infra import keys

        table.put_item(Item=keys.tenant_erasing_key("t1"))
        assert not repo.put_if_newer(_root(rev=1))
        assert repo.get("t1", "c-1") is None
        # Another tenant is unaffected, and the root can be written once the marker is gone.
        assert repo.put_if_newer(_root(rev=1, tenant_id="t2"))
        table.delete_item(Key=keys.tenant_erasing_key("t1"))
        assert repo.put_if_newer(_root(rev=1))

    def test_no_root_is_written_after_the_erasure_finished(self, repo, table):
        """The marker is gone by then; the tombstone the erasure left still refuses the write."""
        from infra import keys

        table.put_item(Item=keys.tenant_erased_key("t1"))
        assert not repo.put_if_newer(_root(rev=1))
        assert repo.get("t1", "c-1") is None
        assert repo.put_if_newer(_root(rev=1, tenant_id="t2"))

    def test_roots_are_tenant_keyed(self, repo):
        repo.put_if_newer(_root(rev=1))
        assert repo.get("t2", "c-1") is None

    def test_managed_roots_come_from_the_deployment(self, repo, monkeypatch):
        from domain.storage_roots import MANAGED_DERIVED

        assert repo.get("t1", MANAGED_DERIVED) is None
        monkeypatch.setenv("MANAGED_DERIVED_BUCKET", "ml-dev-derived")
        root = repo.get("t1", MANAGED_DERIVED)
        assert root.locator.bucket == "ml-dev-derived"
        assert root.locator.region == "us-east-1"
        assert root.tenant_id == "t1"

    def test_managed_roots_are_never_stored(self, repo):
        from domain.storage_roots import MANAGED_DERIVED, managed_root

        with pytest.raises(ValueError):
            repo.put_if_newer(managed_root(MANAGED_DERIVED, "t1", bucket="b", region="r"))


@pytest.fixture
def worker(table, monkeypatch):
    import importlib

    import workers.project_storage_roots.handler as mod
    from infra.storage_root_repository import StorageRootRepository

    importlib.reload(mod)
    monkeypatch.setattr(mod, "_repository", StorageRootRepository(TABLE))
    return mod


def _sqs(*events):
    return {
        "Records": [
            {"messageId": f"m{i}", "body": json.dumps({"detail-type": dt, "detail": d})}
            for i, (dt, d) in enumerate(events)
        ]
    }


class TestWorker:
    def test_applies_events_in_any_order(self, worker, repo, lambda_context):
        out = worker.handler(
            _sqs(
                _event("ConnectorDisabled", rev=3, ingest_state="paused"),
                _event("ConnectorCreated", rev=1),
                _event("ConnectorUpdated", rev=2, name="late"),
            ),
            lambda_context,
        )
        assert out == {"batchItemFailures": []}
        root = repo.get("t1", "c-1")
        assert root.config_rev == 3 and root.ingest_state.value == "paused"
        assert root.name == ""

    def test_delete_leaves_a_readable_tombstone(self, worker, repo, lambda_context):
        worker.handler(
            _sqs(
                _event("ConnectorCreated", rev=1),
                _event("ConnectorDeleted", rev=2, ingest_state="deleted", mode="orphan_assets"),
            ),
            lambda_context,
        )
        root = repo.get("t1", "c-1")
        assert root.ingest_state.value == "deleted" and root.readable
        assert root.deletion_mode == "orphan_assets"

    def test_a_connector_without_storage_is_skipped(self, worker, repo, lambda_context):
        out = worker.handler(
            _sqs(_event("ConnectorCreated", connector_type="tams", storage=None)), lambda_context
        )
        assert out == {"batchItemFailures": []}
        assert repo.get("t1", "c-1") is None

    def test_an_event_with_source_storage_projects_both_roots(self, worker, repo, lambda_context):
        source = {"provider": "azure-blob", "bucket": "raw", "account": "acmestore"}
        out = worker.handler(
            _sqs(
                _event("ConnectorCreated", rev=1, source_storage=source),
                _event("ConnectorDeleted", rev=2, source_storage=source, mode="keep_assets"),
            ),
            lambda_context,
        )
        assert out == {"batchItemFailures": []}
        landing, origin = repo.get("t1", "c-1"), repo.get("t1", "source:c-1")
        assert landing.locator.bucket == "acme" and landing.ingest_state.value == "deleted"
        assert origin.locator.provider == "azure-blob" and origin.locator.bucket == "raw"
        assert origin.locator.account_id == "acmestore"
        assert origin.ingest_state.value == "deleted" and not origin.accepts_intake
        assert origin.readable and origin.config_rev == 2

    def test_source_storage_without_storage_projects_the_source_root(
        self, worker, repo, lambda_context
    ):
        out = worker.handler(
            _sqs(_event("ConnectorCreated", storage=None, source_storage={"provider": "box"})),
            lambda_context,
        )
        assert out == {"batchItemFailures": []}
        assert repo.get("t1", "c-1") is None
        assert repo.get("t1", "source:c-1").locator.provider == "box"

    def test_a_source_prefixed_connector_id_is_rejected(self, worker, repo, lambda_context):
        out = worker.handler(
            _sqs(_event("ConnectorCreated", connector_id="source:c-1")), lambda_context
        )
        assert out == {"batchItemFailures": []}
        assert repo.get("t1", "source:c-1") is None

    def test_apply_event_reports_one_outcome_per_root(self, worker):
        assert worker.apply_event(*_event(source_storage={"provider": "gcs"})) == [
            "created",
            "created",
        ]
        assert worker.apply_event(*_event(source_storage={"provider": "gcs"})) == [
            "stale",
            "stale",
        ]
        assert worker.apply_event(*_event(storage=None)) == ["no_storage"]

    def test_malformed_messages_are_acknowledged(self, worker, lambda_context):
        event = _sqs(_event("ConnectorCreated", config_rev=0))
        event["Records"].append({"messageId": "bad", "body": "{not json"})
        assert worker.handler(event, lambda_context) == {"batchItemFailures": []}

    def test_a_storage_failure_retries_only_that_record(self, worker, lambda_context, monkeypatch):
        def boom(_root):
            raise RuntimeError("throttled")

        monkeypatch.setattr(worker._repository, "put_if_newer", boom)
        out = worker.handler(
            _sqs(
                _event("ConnectorCreated"),
                _event("ConnectorCreated", connector_type="tams", storage=None),
            ),
            lambda_context,
        )
        assert out == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
