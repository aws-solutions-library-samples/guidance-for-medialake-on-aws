"""The KB provisioning worker: one Bedrock call per step, checkpointed on the row.

Bedrock is a ``MagicMock`` injected as the gateway's client; DynamoDB is moto. The
assertions are about the WORKER's contract — what it records, when it registers,
what it publishes, and that a redelivered event never mints a second knowledge
base — not about Bedrock's behaviour.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from domain.search_provider import (
    PROVIDER_BEDROCK_MANAGED_KB,
    ProviderResources,
    ProviderStatus,
    SearchProvider,
)
from moto import mock_aws

from shared_utilities import EventTypes

TABLE = "search-config-test"
_KB_ARN = "arn:aws:bedrock:us-east-1:123456789012:knowledge-base/KB1"


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        for key, value in {
            "SEARCH_CONFIG_TABLE_NAME": TABLE,
            "SEARCH_KB_SERVICE_ROLE_ARN": "arn:aws:iam::123456789012:role/ml2-dev-search-kb-service-role",
            "SEARCH_KB_SOURCE_BUCKET": "ml2-dev-derived",
            "SEARCH_KB_SUPPLEMENTAL_BUCKET": "ml2-dev-search-kb-supplemental",
            "SEARCH_KB_MIRROR_BUCKET": "ml2-dev-search-kb-source",
            "SEARCH_KB_DEPLOYMENT": "ml2-dev",
            "AWS_ACCOUNT_ID": "123456789012",
            "AWS_DEFAULT_REGION": "us-east-1",
            "EVENT_BUS_NAME": "ml2-dev-events",
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv("SEARCH_KB_PROVISIONER_QUEUE_URL", raising=False)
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
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="ml2-dev-search-kb-supplemental")
        s3.create_bucket(Bucket="ml2-dev-derived")
        s3.create_bucket(Bucket="ml2-dev-search-kb-source")
        # A proxy and a thumbnail tile for the mirror to select between.
        s3.put_object(
            Bucket="ml2-dev-derived",
            Key="tenant/t-1/assets/a1/representations/r1/v1/proxy.mp4",
            Body=b"mp4",
        )
        s3.put_object(
            Bucket="ml2-dev-derived",
            Key="tenant/t-1/assets/a1/representations/r1/v1/thumb-320.webp",
            Body=b"jpg",
        )
        from infra import provider_store
        from infra.bedrock_kb_gateway import KnowledgeBaseAdmin
        from workers.provision_search_provider import handler as mod

        provider_store._dynamodb = None
        provider_store._client = None
        mod._sts_account = None
        mod._s3 = None
        mod._sqs = None
        bedrock = MagicMock(name="bedrock-agent")
        mod._admin = KnowledgeBaseAdmin(bedrock)
        published: list = []
        monkeypatch.setattr(mod, "publish_event", lambda e, **_: published.append(e) or "id")
        yield mod, provider_store, bedrock, published
        mod._admin = None
        provider_store._dynamodb = None
        provider_store._client = None


def _seed(store, **overrides) -> SearchProvider:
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
    return store.create_provider(SearchProvider(**base))


def mod_event(detail_type: str, **detail):
    """An event envelope with EXACTLY the given detail — for events that name no provider."""
    return detail_type, detail


def _event(detail_type: str, **detail):
    detail.setdefault("tenant_id", "t-1")
    detail.setdefault("provider_id", "prov-1")
    return detail_type, detail


def _registry_rows(tenant="t-1"):
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
    items = table.query(
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": f"TENANT#{tenant}"},
    )["Items"]
    return [i for i in items if i.get("SK", "").startswith("RESOURCE#")]


def _published_types(published):
    return [e.detail_type for e in published]


class TestProvisionStepOne:
    def test_creates_the_kb_records_it_registers_it_and_polls(self, env):
        mod, store, bedrock, published = env
        _seed(store)
        bedrock.create_knowledge_base.return_value = {
            "knowledgeBase": {
                "knowledgeBaseId": "KB1",
                "knowledgeBaseArn": _KB_ARN,
                "status": "CREATING",
            }
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_REQUESTED))

        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.PROVISIONING
        assert row.resources.knowledge_base_id == "KB1"
        assert row.resources.knowledge_base_status == "CREATING"
        assert row.revision == 2
        # Registered BEFORE anything else could fail.
        types = {r["resource_type"] for r in _registry_rows()}
        assert types == {"bedrock_knowledge_base"}
        # A poll was scheduled for the ACTIVE transition.
        assert _published_types(published) == [EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED]
        assert published[0].poll_job_id == ""

    def test_the_kb_is_named_and_tagged_for_this_deployment(self, env):
        mod, store, bedrock, _ = env
        _seed(store)
        bedrock.create_knowledge_base.return_value = {
            "knowledgeBase": {
                "knowledgeBaseId": "KB1",
                "knowledgeBaseArn": _KB_ARN,
                "status": "CREATING",
            }
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_REQUESTED))
        kwargs = bedrock.create_knowledge_base.call_args.kwargs
        assert kwargs["name"] == "ml2-dev-kb-t-1-prov-1"
        assert kwargs["tags"]["medialake:deployment"] == "ml2-dev"

    def test_redelivery_after_step_one_does_not_create_a_second_kb(self, env):
        """The checkpoint on the row is what makes at-least-once delivery safe."""
        mod, store, bedrock, _ = env
        _seed(
            store, resources=ProviderResources(knowledge_base_id="KB1", knowledge_base_arn=_KB_ARN)
        )
        bedrock.get_knowledge_base.return_value = {
            "knowledgeBase": {"knowledgeBaseId": "KB1", "status": "CREATING"}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_REQUESTED))
        bedrock.create_knowledge_base.assert_not_called()

    def test_create_failure_marks_the_provider_failed_with_the_stage(self, env):
        mod, store, bedrock, published = env
        _seed(store)
        bedrock.create_knowledge_base.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "no PassRole"}},
            "CreateKnowledgeBase",
        )
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_REQUESTED))
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.FAILED
        assert row.last_error.startswith("create_knowledge_base:")
        assert "AccessDenied" in row.last_error
        failed = [e for e in published if e.detail_type == EventTypes.SEARCH_PROVIDER_FAILED]
        assert failed and failed[0].stage == "create_knowledge_base"
        assert _registry_rows() == []  # nothing was created, nothing to sweep


class TestProvisionStepTwo:
    def _seed_with_kb(self, store):
        return _seed(
            store,
            resources=ProviderResources(
                knowledge_base_id="KB1",
                knowledge_base_arn=_KB_ARN,
                knowledge_base_status="CREATING",
            ),
        )

    def test_still_creating_just_polls_again(self, env):
        mod, store, bedrock, published = env
        self._seed_with_kb(store)
        bedrock.get_knowledge_base.return_value = {
            "knowledgeBase": {"knowledgeBaseId": "KB1", "status": "CREATING"}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED))
        bedrock.create_data_source.assert_not_called()
        assert _published_types(published) == [EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED]

    def test_active_creates_the_data_source_registers_it_and_polls(self, env):
        """CreateDataSource returns while the source is still CREATING, and Bedrock refuses
        StartIngestionJob until it is AVAILABLE (ConflictException, seen live). So this
        step records the data source and schedules a poll rather than syncing at once."""
        mod, store, bedrock, published = env
        self._seed_with_kb(store)
        bedrock.get_knowledge_base.return_value = {
            "knowledgeBase": {"knowledgeBaseId": "KB1", "status": "ACTIVE"}
        }
        bedrock.create_data_source.return_value = {
            "dataSource": {"dataSourceId": "DS1", "status": "CREATING"}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED))

        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.PROVISIONING
        assert row.resources.data_source_id == "DS1"
        assert row.resources.knowledge_base_status == "ACTIVE"
        bedrock.start_ingestion_job.assert_not_called()
        rows = {r["resource_type"]: r for r in _registry_rows()}
        assert set(rows) == {"bedrock_knowledge_base", "bedrock_data_source"}
        assert rows["bedrock_data_source"]["extra"]["knowledge_base_id"] == "KB1"
        assert published[-1].detail_type == EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED
        assert published[-1].poll_job_id == ""

    def _seed_with_ds(self, store):
        return _seed(
            store,
            resources=ProviderResources(
                knowledge_base_id="KB1",
                knowledge_base_arn=_KB_ARN,
                knowledge_base_status="ACTIVE",
                data_source_id="DS1",
            ),
        )

    def test_a_creating_data_source_just_polls_again(self, env):
        mod, store, bedrock, published = env
        self._seed_with_ds(store)
        bedrock.get_knowledge_base.return_value = {
            "knowledgeBase": {"knowledgeBaseId": "KB1", "status": "ACTIVE"}
        }
        bedrock.get_data_source.return_value = {
            "dataSource": {"dataSourceId": "DS1", "status": "CREATING"}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED))
        bedrock.start_ingestion_job.assert_not_called()
        assert published[-1].detail_type == EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED

    def test_an_available_data_source_starts_the_first_sync(self, env):
        mod, store, bedrock, published = env
        self._seed_with_ds(store)
        bedrock.get_knowledge_base.return_value = {
            "knowledgeBase": {"knowledgeBaseId": "KB1", "status": "ACTIVE"}
        }
        bedrock.get_data_source.return_value = {
            "dataSource": {"dataSourceId": "DS1", "status": "AVAILABLE"}
        }
        bedrock.start_ingestion_job.return_value = {
            "ingestionJob": {"ingestionJobId": "JOB1", "status": "STARTING"}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED))
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.INITIAL_SYNC
        assert row.resources.last_ingestion_job_id == "JOB1"
        assert published[-1].poll_job_id == "JOB1"
        # The mirror ran BEFORE the job: exactly the proxy, never the thumbnail tile.
        keys = {
            o["Key"]
            for o in boto3.client("s3", region_name="us-east-1")
            .list_objects_v2(Bucket="ml2-dev-search-kb-source", Prefix="kb-source/")
            .get("Contents", [])
        }
        assert keys == {"kb-source/t-1/assets/a1/representations/r1/proxy.mp4"}

    def test_a_failed_data_source_fails_the_provider(self, env):
        mod, store, bedrock, _ = env
        self._seed_with_ds(store)
        bedrock.get_knowledge_base.return_value = {
            "knowledgeBase": {"knowledgeBaseId": "KB1", "status": "ACTIVE"}
        }
        bedrock.get_data_source.return_value = {
            "dataSource": {
                "dataSourceId": "DS1",
                "status": "DELETE_UNSUCCESSFUL",
                "failureReasons": ["x"],
            }
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED))
        assert store.get_provider("t-1", "prov-1").status is ProviderStatus.FAILED

    def test_a_failed_kb_fails_the_provider_with_bedrocks_reasons(self, env):
        mod, store, bedrock, _ = env
        self._seed_with_kb(store)
        # Step one already registered the KB; the failure path must not undo that.
        from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

        RuntimeResourceRegistry(table_name=TABLE).register(
            tenant_id="t-1",
            service="search",
            resource_type=ResourceType.BEDROCK_KNOWLEDGE_BASE,
            physical_id="KB1",
            arn=_KB_ARN,
            parent_entity_id="prov-1",
        )
        bedrock.get_knowledge_base.return_value = {
            "knowledgeBase": {
                "knowledgeBaseId": "KB1",
                "status": "FAILED",
                "failureReasons": ["role cannot read the supplemental bucket"],
            }
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED))
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.FAILED
        assert "supplemental bucket" in row.last_error
        # The KB row stays registered: FAILED KBs still exist and must be swept.
        assert {r["resource_type"] for r in _registry_rows()} == {"bedrock_knowledge_base"}


class TestSyncAndPoll:
    def _ready(self, store, **overrides):
        resources = {
            "knowledge_base_id": "KB1",
            "knowledge_base_arn": _KB_ARN,
            "data_source_id": "DS1",
            "knowledge_base_status": "ACTIVE",
            "last_ingestion_job_id": "JOB0",
            "last_ingestion_status": "COMPLETE",
        }
        status = overrides.pop("status", ProviderStatus.READY)
        resources.update(overrides)
        return _seed(store, status=status, resources=ProviderResources(**resources))

    def test_operator_sync_starts_a_job_and_marks_syncing(self, env):
        mod, store, bedrock, published = env
        self._ready(store)
        bedrock.start_ingestion_job.return_value = {
            "ingestionJob": {"ingestionJobId": "JOB1", "status": "STARTING"}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, performed_by="u-1"))
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.SYNCING
        assert row.resources.last_ingestion_job_id == "JOB1"
        assert row.is_queryable  # still serving the last good index
        assert published[-1].poll_job_id == "JOB1"

    def test_a_sync_while_a_job_runs_folds_into_that_job(self, env):
        """Bedrock allows one job per data source, and a second would rescan the same prefix.

        The row's `IN_PROGRESS` is CHECKED against Bedrock, not trusted: the request asks for
        the real status, and only when the job is genuinely still running does it fold in.
        """
        mod, store, bedrock, published = env
        self._ready(store, status=ProviderStatus.SYNCING, last_ingestion_status="IN_PROGRESS")
        bedrock.get_ingestion_job.return_value = {
            "ingestionJob": {"ingestionJobId": "JOB0", "status": "IN_PROGRESS", "statistics": {}}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, performed_by="u-1"))
        bedrock.get_ingestion_job.assert_called_once()
        bedrock.start_ingestion_job.assert_not_called()
        assert published[-1].poll_job_id == "JOB0"
        # Exactly ONE poll re-armed. Two would be two chains, which is how the last
        # SendMessage got deleted with the wrong batch and the chain died.
        assert sum(1 for e in published if getattr(e, "poll_job_id", "") == "JOB0") == 1

    def test_a_sync_repairs_a_row_frozen_on_a_job_bedrock_finished(self, env):
        """The stuck-forever case, seen live.

        The poll chain is the only observer of a job finishing. When it broke, the row sat
        on `IN_PROGRESS` / 24 documents for fourteen hours after Bedrock reported COMPLETE
        with 109 — and every sync request folded into the dead job instead of starting the
        one that was asked for. Asking Bedrock first is what makes the request self-heal.
        """
        mod, store, bedrock, published = env
        self._ready(store, status=ProviderStatus.SYNCING, last_ingestion_status="IN_PROGRESS")
        bedrock.get_ingestion_job.return_value = {
            "ingestionJob": {
                "ingestionJobId": "JOB0",
                "status": "COMPLETE",
                "statistics": {"numberOfNewDocumentsIndexed": 109},
            }
        }
        bedrock.start_ingestion_job.return_value = {
            "ingestionJob": {"ingestionJobId": "JOB1", "status": "STARTING"}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, performed_by="u-1"))
        # The frozen row was repaired from Bedrock's truth...
        bedrock.get_ingestion_job.assert_called_once()
        # ...and then the sync that was actually requested started, rather than folding
        # into a job that finished hours ago.
        bedrock.start_ingestion_job.assert_called_once()
        row = store.get_provider("t-1", "prov-1")
        assert row.resources.last_ingestion_job_id == "JOB1"
        assert row.status is ProviderStatus.SYNCING

    def test_poll_in_progress_copies_statistics_and_polls_again(self, env):
        mod, store, bedrock, published = env
        self._ready(store, status=ProviderStatus.SYNCING, last_ingestion_status="IN_PROGRESS")
        bedrock.get_ingestion_job.return_value = {
            "ingestionJob": {
                "ingestionJobId": "JOB0",
                "status": "IN_PROGRESS",
                "statistics": {"numberOfNewDocumentsIndexed": 7},
            }
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, poll_job_id="JOB0"))
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.SYNCING
        assert row.resources.documents_indexed == 7
        assert row.resources.last_ingestion_completed_at is None
        assert published[-1].poll_job_id == "JOB0"

    def test_first_sync_completing_makes_ready_and_announces_it(self, env):
        mod, store, bedrock, published = env
        self._ready(store, status=ProviderStatus.INITIAL_SYNC, last_ingestion_status="IN_PROGRESS")
        bedrock.get_ingestion_job.return_value = {
            "ingestionJob": {
                "ingestionJobId": "JOB0",
                "status": "COMPLETE",
                "statistics": {"numberOfNewDocumentsIndexed": 42, "numberOfDocumentsFailed": 1},
            }
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, poll_job_id="JOB0"))
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.READY
        assert row.resources.documents_indexed == 42
        assert row.resources.documents_failed == 1
        assert row.last_error is None
        ready = [e for e in published if e.detail_type == EventTypes.SEARCH_PROVIDER_READY]
        assert ready and ready[0].documents_indexed == 42
        # No further poll once finished.
        assert EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED not in _published_types(published)

    def test_first_sync_failing_fails_the_provider(self, env):
        mod, store, bedrock, published = env
        self._ready(store, status=ProviderStatus.INITIAL_SYNC, last_ingestion_status="IN_PROGRESS")
        bedrock.get_ingestion_job.return_value = {
            "ingestionJob": {
                "ingestionJobId": "JOB0",
                "status": "FAILED",
                "failureReasons": ["access denied to s3://ml2-dev-derived/tenant/t-1/"],
            }
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, poll_job_id="JOB0"))
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.FAILED
        assert "access denied" in row.last_error
        assert EventTypes.SEARCH_PROVIDER_FAILED in _published_types(published)

    def test_a_later_sync_failing_keeps_the_provider_ready(self, env):
        mod, store, bedrock, _ = env
        self._ready(store, status=ProviderStatus.SYNCING, last_ingestion_status="IN_PROGRESS")
        bedrock.get_ingestion_job.return_value = {
            "ingestionJob": {"ingestionJobId": "JOB0", "status": "FAILED", "failureReasons": ["x"]}
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, poll_job_id="JOB0"))
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.READY
        assert row.last_error.startswith("ingestion:")
        assert row.is_queryable

    def test_a_poll_for_a_superseded_job_is_ignored(self, env):
        mod, store, bedrock, _ = env
        self._ready(store)
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED, poll_job_id="OLD"))
        bedrock.get_ingestion_job.assert_not_called()


class TestDelete:
    def test_tears_down_in_order_purges_deregisters_and_releases_the_slot(self, env):
        mod, store, bedrock, published = env
        _seed(
            store,
            status=ProviderStatus.DELETING,
            resources=ProviderResources(
                knowledge_base_id="KB1", knowledge_base_arn=_KB_ARN, data_source_id="DS1"
            ),
        )
        # Pre-register as provisioning would have, and drop some supplemental content.
        from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

        reg = RuntimeResourceRegistry(table_name=TABLE)
        reg.register(
            tenant_id="t-1",
            service="search",
            resource_type=ResourceType.BEDROCK_KNOWLEDGE_BASE,
            physical_id="KB1",
            arn=_KB_ARN,
            parent_entity_id="prov-1",
        )
        reg.register(
            tenant_id="t-1",
            service="search",
            resource_type=ResourceType.BEDROCK_DATA_SOURCE,
            physical_id="DS1",
            parent_entity_id="prov-1",
            extra={"knowledge_base_id": "KB1"},
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.put_object(
            Bucket="ml2-dev-search-kb-supplemental",
            Key="aws/bedrock/knowledge_bases/KB1/DS1/x",
            Body=b"1",
        )
        s3.put_object(
            Bucket="ml2-dev-search-kb-supplemental",
            Key="aws/bedrock/knowledge_bases/KB9/DS9/y",
            Body=b"1",
        )

        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED))

        calls = [c[0] for c in bedrock.method_calls]
        assert calls.index("delete_data_source") < calls.index("delete_knowledge_base")
        bedrock.delete_data_source.assert_called_once_with(
            knowledgeBaseId="KB1", dataSourceId="DS1"
        )
        bedrock.delete_knowledge_base.assert_called_once_with(knowledgeBaseId="KB1")
        keys = {
            o["Key"]
            for o in s3.list_objects_v2(Bucket="ml2-dev-search-kb-supplemental").get("Contents", [])
        }
        assert keys == {"aws/bedrock/knowledge_bases/KB9/DS9/y"}  # only THIS KB's content
        assert _registry_rows() == []
        assert store.get_provider("t-1", "prov-1") is None
        assert store.get_active_provider_id("t-1") is None
        assert EventTypes.SEARCH_PROVIDER_DELETED in _published_types(published)

    def test_a_half_provisioned_provider_deletes_only_what_exists(self, env):
        mod, store, bedrock, _ = env
        _seed(
            store,
            status=ProviderStatus.DELETING,
            resources=ProviderResources(knowledge_base_id="KB1"),
        )
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED))
        bedrock.delete_data_source.assert_not_called()
        bedrock.delete_knowledge_base.assert_called_once()
        assert store.get_provider("t-1", "prov-1") is None

    def test_deleting_a_row_with_no_resources_just_removes_it(self, env):
        mod, store, bedrock, _ = env
        _seed(store, status=ProviderStatus.DELETING)
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED))
        bedrock.delete_knowledge_base.assert_not_called()
        assert store.get_provider("t-1", "prov-1") is None


class TestDispatch:
    def test_event_for_a_missing_row_is_dropped_not_retried(self, env):
        mod, _, bedrock, _ = env
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_REQUESTED))  # no row seeded
        bedrock.create_knowledge_base.assert_not_called()

    def test_record_handler_reads_the_eventbridge_envelope(self, env):
        mod, store, bedrock, _ = env
        _seed(store, status=ProviderStatus.DELETING)
        record = MagicMock()
        record.body = json.dumps(
            {
                "detail-type": EventTypes.SEARCH_PROVIDER_DELETION_REQUESTED,
                "detail": {"tenant_id": "t-1", "provider_id": "prov-1"},
            }
        )
        mod.record_handler(record)
        assert store.get_provider("t-1", "prov-1") is None

    def test_polls_go_to_the_queue_delayed_when_configured(self, env, monkeypatch):
        """EventBridge has no delivery delay; a KB spends minutes in CREATING."""
        mod, store, bedrock, published = env
        monkeypatch.setenv("SEARCH_KB_PROVISIONER_QUEUE_URL", "https://sqs/q")
        sqs = MagicMock()
        mod._sqs = sqs
        _seed(store)
        bedrock.create_knowledge_base.return_value = {
            "knowledgeBase": {
                "knowledgeBaseId": "KB1",
                "knowledgeBaseArn": _KB_ARN,
                "status": "CREATING",
            }
        }
        mod.process_event(*_event(EventTypes.SEARCH_PROVIDER_REQUESTED))
        assert published == []  # not via the bus
        kwargs = sqs.send_message.call_args.kwargs
        assert kwargs["QueueUrl"] == "https://sqs/q"
        assert kwargs["DelaySeconds"] == mod._POLL_DELAY_SECONDS
        # Sent through shared_utilities.sqs_send, so the tenant stamp the DLQ inbox
        # attributes messages by is present.
        from shared_utilities.sqs_send import TENANT_ATTRIBUTE

        assert kwargs["MessageAttributes"][TENANT_ATTRIBUTE]["StringValue"] == "t-1"
        body = json.loads(kwargs["MessageBody"])
        assert body["detail-type"] == EventTypes.SEARCH_PROVIDER_SYNC_REQUESTED
        assert body["detail"] == {"tenant_id": "t-1", "provider_id": "prov-1", "poll_job_id": ""}


class TestTenantDeletion:
    """A deleted tenant's knowledge base goes with the tenant."""

    def test_tears_down_the_tenants_provider(self, env):
        mod, store, bedrock, published = env
        _seed(
            store,
            status=ProviderStatus.READY,
            resources=ProviderResources(knowledge_base_id="KB1", data_source_id="DS1"),
        )
        mod.process_event("TenantDeletionRequested", {"tenant_id": "t-1"})
        bedrock.delete_data_source.assert_called_once()
        bedrock.delete_knowledge_base.assert_called_once_with(knowledgeBaseId="KB1")
        assert store.get_provider("t-1", "prov-1") is None
        assert store.get_active_provider_id("t-1") is None
        assert EventTypes.SEARCH_PROVIDER_DELETED in _published_types(published)

    def test_a_tenant_without_a_provider_is_a_noop(self, env):
        mod, _, bedrock, _ = env
        mod.process_event("TenantDeletionRequested", {"tenant_id": "t-nobody"})
        bedrock.delete_knowledge_base.assert_not_called()

    def test_redelivery_after_teardown_is_a_noop(self, env):
        mod, store, bedrock, _ = env
        _seed(
            store, status=ProviderStatus.READY, resources=ProviderResources(knowledge_base_id="KB1")
        )
        mod.process_event("TenantDeletionRequested", {"tenant_id": "t-1"})
        mod.process_event("TenantDeletionRequested", {"tenant_id": "t-1"})
        bedrock.delete_knowledge_base.assert_called_once()


class TestAutomaticSyncAfterNewProxies:
    """A connector added after the knowledge base exists must reach it without "Sync now".

    The knowledge base reads a mirror of the tenant's PROXIES, so the fact worth reacting
    to is a proxy appearing, not a connector being created (at creation there is nothing
    to index yet). And because an ingestion job covers the whole corpus with a paid model
    call per new document, many proxies arriving together must become ONE job.
    """

    def _ready(self, store, **overrides):
        resources = {
            "knowledge_base_id": "KB1",
            "knowledge_base_arn": _KB_ARN,
            "data_source_id": "DS1",
            "knowledge_base_status": "ACTIVE",
            "last_ingestion_job_id": "JOB0",
            "last_ingestion_status": "COMPLETE",
        }
        status = overrides.pop("status", ProviderStatus.READY)
        resources.update(overrides)
        return _seed(store, status=status, resources=ProviderResources(**resources))

    @staticmethod
    def _proxy_registered(tenant="t-1", asset="a9", purposes=("proxy/viewing",)):
        return mod_event(
            "RepresentationRegistered",
            tenant_id=tenant,
            asset_id=asset,
            representation_id="r9",
            purposes=list(purposes),
        )

    def test_a_new_proxy_stamps_the_provider_and_arms_one_delayed_sync(self, env, monkeypatch):
        mod, store, bedrock, published = env
        monkeypatch.setenv("SEARCH_KB_PROVISIONER_QUEUE_URL", "https://sqs/q")
        sqs = MagicMock()
        mod._sqs = sqs
        self._ready(store)
        mod.process_event(*self._proxy_registered())
        row = store.get_provider("t-1", "prov-1")
        assert row.resources.pending_sync_stamp, "the row must record that a sync is pending"
        # Exactly one delayed message, to this worker's own queue, carrying the stamp.
        assert sqs.send_message.call_count == 1
        kwargs = sqs.send_message.call_args.kwargs
        assert kwargs["DelaySeconds"] == mod._AUTO_SYNC_QUIET_SECONDS
        body = json.loads(kwargs["MessageBody"])
        assert body["detail-type"] == EventTypes.SEARCH_PROVIDER_AUTO_SYNC_DUE
        assert body["detail"]["stamp"] == row.resources.pending_sync_stamp
        # Nothing has been asked of Bedrock yet: the sync waits for the quiet period.
        bedrock.start_ingestion_job.assert_not_called()

    def test_the_due_message_runs_the_sync_when_its_stamp_is_current(self, env):
        mod, store, bedrock, published = env
        self._ready(store, pending_sync_stamp="2026-09-24T00:00:00+00:00")
        bedrock.start_ingestion_job.return_value = {
            "ingestionJob": {"ingestionJobId": "JOB1", "status": "STARTING"}
        }
        mod.process_event(
            *_event(EventTypes.SEARCH_PROVIDER_AUTO_SYNC_DUE, stamp="2026-09-24T00:00:00+00:00")
        )
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.SYNCING
        assert row.resources.last_ingestion_job_id == "JOB1"
        assert row.resources.pending_sync_stamp is None, "the pending mark is consumed"

    def test_a_superseded_due_message_does_nothing(self, env):
        """Three hundred proxies → three hundred arms → ONE sync: only the last stamp runs."""
        mod, store, bedrock, published = env
        self._ready(
            store, pending_sync_stamp="2026-09-24T00:05:00+00:00"
        )  # a later proxy re-stamped
        mod.process_event(
            *_event(EventTypes.SEARCH_PROVIDER_AUTO_SYNC_DUE, stamp="2026-09-24T00:00:00+00:00")
        )  # the earlier arm arrives
        bedrock.start_ingestion_job.assert_not_called()
        row = store.get_provider("t-1", "prov-1")
        assert row.status is ProviderStatus.READY
        assert row.resources.pending_sync_stamp == "2026-09-24T00:05:00+00:00", (
            "the later arm still owns it"
        )

    def test_many_proxies_collapse_into_one_pending_sync(self, env, monkeypatch):
        mod, store, bedrock, published = env
        monkeypatch.setenv("SEARCH_KB_PROVISIONER_QUEUE_URL", "https://sqs/q")
        sqs = MagicMock()
        mod._sqs = sqs
        self._ready(store)
        stamps = []
        for i in range(5):
            mod.process_event(*self._proxy_registered(asset=f"a{i}"))
            stamps.append(store.get_provider("t-1", "prov-1").resources.pending_sync_stamp)
        # Each arrival re-armed (5 delayed messages) but only the LAST stamp is current, so
        # only the last due message will run — the first four will find themselves superseded.
        assert sqs.send_message.call_count == 5
        assert stamps[-1] == store.get_provider("t-1", "prov-1").resources.pending_sync_stamp
        bedrock.start_ingestion_job.assert_not_called()

    def test_a_non_proxy_representation_does_not_arm(self, env, monkeypatch):
        mod, store, bedrock, published = env
        monkeypatch.setenv("SEARCH_KB_PROVISIONER_QUEUE_URL", "https://sqs/q")
        sqs = MagicMock()
        mod._sqs = sqs
        self._ready(store)
        for purposes in (("source/original",), ("derivative/thumbnail",), ()):
            mod.process_event(*self._proxy_registered(purposes=purposes))
        sqs.send_message.assert_not_called()
        assert store.get_provider("t-1", "prov-1").resources.pending_sync_stamp is None

    def test_a_tenant_without_a_provider_is_ignored(self, env, monkeypatch):
        mod, store, bedrock, published = env
        monkeypatch.setenv("SEARCH_KB_PROVISIONER_QUEUE_URL", "https://sqs/q")
        sqs = MagicMock()
        mod._sqs = sqs
        mod.process_event(*self._proxy_registered(tenant="t-nobody"))
        sqs.send_message.assert_not_called()

    def test_a_provider_that_is_not_ready_is_left_to_its_own_step(self, env, monkeypatch):
        """Mid-provision or mid-initial-sync the first sync will mirror this proxy anyway;
        failed or deleting, the operator owns the next move."""
        mod, store, bedrock, published = env
        monkeypatch.setenv("SEARCH_KB_PROVISIONER_QUEUE_URL", "https://sqs/q")
        sqs = MagicMock()
        mod._sqs = sqs
        for status in (
            ProviderStatus.PROVISIONING,
            ProviderStatus.INITIAL_SYNC,
            ProviderStatus.FAILED,
            ProviderStatus.DELETING,
        ):
            self._ready(store, status=status)
            mod.process_event(*self._proxy_registered())
            assert store.get_provider("t-1", "prov-1").resources.pending_sync_stamp is None, status
            store.delete_provider("t-1", "prov-1")
        sqs.send_message.assert_not_called()
