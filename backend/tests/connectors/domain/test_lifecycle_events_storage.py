"""Which connectors have S3 storage, what their event says, and the ``awaiting_setup`` status."""

from __future__ import annotations

import pytest

from connectors.domain import lifecycle_events as le
from connectors.domain import provisioning as run_state

_CUSTOMER = {
    "connector_id": "8c1e2f3a-4b5c-4d6e-8f70-123456789abc",
    "tenant_id": "tenant-1",
    "config_rev": 2,
    "connector_type": "customer-bucket-type",
    "name": "masters",
    "status": "active",
    "ownership": "customer",
    "deployment_account_id": "999988887777",
    "config": {"bucketName": "acme-masters", "bucketRegion": "eu-west-1", "prefix": "m/"},
}

_LANDING = {
    "connector_id": "11111111-4b5c-4d6e-8f70-123456789abc",
    "tenant_id": "tenant-1",
    "config_rev": 3,
    "connector_type": "copying-type",
    "name": "from the cloud",
    "status": "active",
    "ownership": "customer",
    "lambda_function_name": "fn",
    "landing_bucket_name": "ml2-dev-connector-11111111-xabcdef0",
    "landing_bucket_region": "us-east-1",
    "deployment_region": "us-east-1",
    "config": {"sourceBucket": "their-bucket", "projectId": "proj"},
    "source_storage": {"provider": "gcs", "bucket": "their-bucket", "account": "proj"},
}


class TestS3StorageOf:
    def test_a_customer_bucket_is_read_from_the_settings(self):
        assert le.s3_storage_of(_CUSTOMER) == {
            "provider": "s3",
            "bucket": "acme-masters",
            "region": "eu-west-1",
            "prefix": "m/",
            "ownership": "customer",
            "account_id": "999988887777",
        }

    def test_a_record_written_before_settings_were_declared_is_read_from_its_fields(self):
        record = {
            "connector_id": "c",
            "tenant_id": "t",
            "bucket_name": "old-bucket",
            "bucket_region": "us-west-2",
            "prefix": "p/",
            "bucket_ownership": "managed",
        }
        storage = le.s3_storage_of(record)
        assert (storage["bucket"], storage["region"], storage["ownership"]) == (
            "old-bucket",
            "us-west-2",
            "managed",
        )

    def test_a_managed_record_is_managed(self):
        assert le.s3_storage_of({**_CUSTOMER, "ownership": "managed"})["ownership"] == "managed"

    def test_a_landing_bucket_is_the_storage_with_landing_ownership(self):
        assert le.s3_storage_of(_LANDING) == {
            "provider": "s3",
            "bucket": "ml2-dev-connector-11111111-xabcdef0",
            "region": "us-east-1",
            "prefix": "",
            "ownership": "landing",
            "deployment_region": "us-east-1",
        }

    def test_the_landing_bucket_wins_over_settings_that_look_like_a_bucket(self):
        record = {**_LANDING, "config": {"bucketName": "their-own", "bucketRegion": "eu-west-1"}}
        assert le.s3_storage_of(record)["bucket"] == "ml2-dev-connector-11111111-xabcdef0"

    def test_the_record_itself_stays_customer_owned(self):
        assert _LANDING["ownership"] == "customer"
        assert le.s3_storage_of(_LANDING)["ownership"] == "landing"

    @pytest.mark.parametrize(
        "record",
        [
            {"connector_id": "c", "tenant_id": "t", "connector_type": "no-bucket", "config": {}},
            {"connector_id": "c", "tenant_id": "t", "config": {"sourceBucket": "x"}},
            {"connector_id": "c", "tenant_id": "t", "landing_bucket_name": ""},
            {"connector_id": "c", "tenant_id": "t", "landing_bucket_name": None},
            {"connector_id": "c", "tenant_id": "t", "config": None},
        ],
    )
    def test_a_connector_with_no_bucket_has_none(self, record):
        assert le.s3_storage_of(record) is None
        assert le.has_s3_storage(record) is False

    def test_has_s3_storage_is_the_truth_value(self):
        assert le.has_s3_storage(_CUSTOMER) is True
        assert le.has_s3_storage(_LANDING) is True

    def test_the_type_name_decides_nothing(self):
        # The same record under two type names gives the same answer.
        a = le.s3_storage_of({**_CUSTOMER, "connector_type": "s3"})
        b = le.s3_storage_of({**_CUSTOMER, "connector_type": "anything-else"})
        assert a == b


class TestEventDetail:
    def test_a_landing_connector_event_carries_both_storages(self):
        detail = le.connector_event_detail(le.UPDATED, _LANDING, performed_by="u")
        assert detail["storage"]["ownership"] == "landing"
        assert detail["storage"]["bucket"] == "ml2-dev-connector-11111111-xabcdef0"
        assert detail["source_storage"] == {
            "provider": "gcs",
            "bucket": "their-bucket",
            "account": "proj",
        }

    def test_a_connector_without_a_source_has_no_key(self):
        detail = le.connector_event_detail(le.UPDATED, _CUSTOMER, performed_by="u")
        assert "source_storage" not in detail
        assert detail["storage"]["bucket"] == "acme-masters"

    def test_a_connector_without_a_bucket_has_no_storage_key(self):
        record = {k: v for k, v in _LANDING.items() if not k.startswith("landing_bucket")}
        detail = le.connector_event_detail(le.UPDATED, record, performed_by="u")
        assert "storage" not in detail
        assert detail["source_storage"]["provider"] == "gcs"

    def test_only_the_three_known_keys_of_a_source_are_published(self):
        record = {
            **_LANDING,
            "source_storage": {
                "provider": "azure-blob",
                "bucket": "c",
                "account": "a",
                "secret": "no",
                "empty": "",
            },
        }
        detail = le.connector_event_detail(le.UPDATED, record, performed_by="u")
        assert detail["source_storage"] == {"provider": "azure-blob", "bucket": "c", "account": "a"}
        assert not {"secret", "empty"} & set(detail["source_storage"])

    @pytest.mark.parametrize("stored", [None, {}, {"bucket": "b"}, "gcs", ["gcs"]])
    def test_a_source_without_a_provider_is_left_out(self, stored):
        assert le.source_storage_of({"source_storage": stored}) is None

    def test_a_snapshot_carries_the_same_blocks(self):
        detail = le.storage_root_snapshot(_LANDING)["detail"]
        assert detail["storage"]["ownership"] == "landing"
        assert detail["source_storage"]["provider"] == "gcs"


class TestAwaitingSetup:
    def test_the_status_is_awaiting_setup(self):
        assert le.AWAITING_SETUP_STATUS == run_state.AWAITING_SETUP_STATUS == "awaiting_setup"

    def test_its_intake_state_is_paused(self):
        assert le.ingest_state_of("awaiting_setup") == "paused"
        record = {**_LANDING, "status": "awaiting_setup"}
        assert le.ingest_state_of_record(record) == "paused"
        assert le.connector_event_detail(le.UPDATED, record, performed_by="u")["ingest_state"] == (
            "paused"
        )

    def test_it_is_paused_even_with_a_worker(self):
        # ``error`` with a worker is enabled; awaiting_setup is never.
        assert le.ingest_state_of_record({"status": "awaiting_setup", "lambda_function_name": "f"})
        assert le.ingest_state_of_record({"status": "error", "lambda_function_name": "f"}) == (
            "enabled"
        )
        assert le.ingest_state_of_record({"status": "awaiting_setup"}) == "paused"

    def test_every_status_the_domain_knows_has_an_intake_state(self):
        expected = {
            "active": "enabled",
            "syncing": "enabled",
            "error": "enabled",
            "provisioning": "paused",
            "awaiting_setup": "paused",
            "inactive": "paused",
            "deleted": "deleted",
        }
        assert {s: le.ingest_state_of(s) for s in expected} == expected

    def test_an_unknown_status_accepts_nothing(self):
        assert le.ingest_state_of("something-new") == "paused"
        assert le.ingest_state_of(None) == "paused"

    def test_the_run_state_helpers_know_the_status(self):
        assert run_state.is_awaiting_setup({"status": "awaiting_setup"}) is True
        assert run_state.is_awaiting_setup({"status": "active"}) is False
        assert run_state.is_provisioning({"status": "awaiting_setup"}) is False
