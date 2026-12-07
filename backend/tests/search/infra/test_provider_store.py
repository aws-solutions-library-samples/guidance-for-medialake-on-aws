"""The provider store: one provider per tenant, atomically."""

from __future__ import annotations

import boto3
import pytest
from domain.search_provider import (
    PROVIDER_BEDROCK_MANAGED_KB,
    KbRerankMode,
    ProviderResources,
    ProviderStatus,
    SearchProvider,
    SegmentationMethod,
    SegmentationSettings,
)
from moto import mock_aws

from shared_utilities.exceptions import ConflictError, NotFoundError

TABLE = "search-config-test"


@pytest.fixture
def store(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("SEARCH_CONFIG_TABLE_NAME", TABLE)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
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
        from infra import provider_store

        provider_store._dynamodb = None
        provider_store._client = None
        yield provider_store
        provider_store._dynamodb = None
        provider_store._client = None


def _provider(**overrides) -> SearchProvider:
    base = {
        "tenant_id": "t-1",
        "provider_id": "prov-1",
        "kind": PROVIDER_BEDROCK_MANAGED_KB,
        "name": "Marengo KB",
        "region": "us-east-1",
        "created_at": "2026-09-17T00:00:00+00:00",
        "updated_at": "2026-09-17T00:00:00+00:00",
    }
    base.update(overrides)
    return SearchProvider(**base)


class TestRoundTrip:
    def test_every_field_survives(self, store):
        rich = _provider(
            description="Editorial archive",
            status=ProviderStatus.READY,
            audio_segmentation=SegmentationSettings(SegmentationMethod.FIXED, 6),
            video_segmentation=SegmentationSettings(SegmentationMethod.DYNAMIC, 3),
            include_images=False,
            rerank=KbRerankMode.COHERE_RERANK_3_5,
            retrieve_depth=25,
            resources=ProviderResources(
                knowledge_base_id="KB1",
                knowledge_base_arn="arn:aws:bedrock:us-east-1:1:knowledge-base/KB1",
                data_source_id="DS1",
                last_ingestion_job_id="JOB1",
                knowledge_base_status="ACTIVE",
                last_ingestion_status="COMPLETE",
                documents_indexed=12,
                documents_failed=1,
            ),
            last_error=None,
            created_by="u-1",
            revision=4,
        )
        store.create_provider(rich)
        assert store.get_provider("t-1", "prov-1") == rich

    def test_missing_provider_is_none_and_require_raises(self, store):
        assert store.get_provider("t-1", "nope") is None
        with pytest.raises(NotFoundError):
            store.require_provider("t-1", "nope")

    def test_listing_excludes_the_pointer_row(self, store):
        store.create_provider(_provider())
        providers = store.list_providers("t-1")
        assert [p.provider_id for p in providers] == ["prov-1"]


class TestOnePerTenant:
    """The whole point of the pointer: two POSTs cannot mint two knowledge bases."""

    def test_second_provider_for_the_tenant_is_a_conflict(self, store):
        store.create_provider(_provider())
        with pytest.raises(ConflictError):
            store.create_provider(_provider(provider_id="prov-2"))
        assert [p.provider_id for p in store.list_providers("t-1")] == ["prov-1"]

    def test_a_deleting_provider_still_holds_the_slot(self, store):
        """A replacement while the old KB is torn down is the window where two KBs
        coexist and both are billed."""
        store.create_provider(_provider(status=ProviderStatus.DELETING))
        with pytest.raises(ConflictError):
            store.create_provider(_provider(provider_id="prov-2"))

    def test_other_tenants_are_independent(self, store):
        store.create_provider(_provider(tenant_id="t-1"))
        store.create_provider(_provider(tenant_id="t-2"))
        assert store.get_active_provider("t-1").tenant_id == "t-1"
        assert store.get_active_provider("t-2").tenant_id == "t-2"

    def test_active_provider_is_the_query_paths_read(self, store):
        assert store.get_active_provider("t-1") is None
        store.create_provider(_provider())
        assert store.get_active_provider("t-1").provider_id == "prov-1"


class TestUpdate:
    def test_optimistic_update_rejects_a_stale_revision(self, store):
        p = store.create_provider(_provider(revision=1))
        store.update_provider(p.with_status(ProviderStatus.INITIAL_SYNC), expected_revision=1)
        with pytest.raises(ConflictError):
            store.update_provider(p.with_status(ProviderStatus.FAILED), expected_revision=1)
        assert store.get_provider("t-1", "prov-1").status is ProviderStatus.INITIAL_SYNC


class TestDelete:
    def test_delete_releases_the_slot(self, store):
        store.create_provider(_provider())
        store.delete_provider("t-1", "prov-1")
        assert store.get_provider("t-1", "prov-1") is None
        assert store.get_active_provider_id("t-1") is None
        store.create_provider(_provider(provider_id="prov-2"))  # slot is free again

    def test_delete_is_idempotent(self, store):
        store.delete_provider("t-1", "never-existed")
        assert store.get_active_provider_id("t-1") is None
