"""Integration tests for the Trigger Worker Lambda.

Tests the full trigger worker flow using moto-mocked AWS services (SQS,
Step Functions, S3) to verify that:
- SQS messages containing EventBridge events are processed correctly
- Step Functions executions are started with the right input shape
- Concurrency limits are enforced
- Errors are handled gracefully

"""

from __future__ import annotations

import json
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
from shared_utilities.trigger_envelope import OriginKind, build_envelope  # noqa: E402

REGION = "us-east-1"
ACCOUNT_ID = "123456789012"
DATA_BUCKET = "test-runtime-data"
PIPELINE_ID = "pipe-integration-001"
TENANT_ID = "tenant-abc"
ENTRY_INSTANCE_IDS = ["n_00001"]
SFN_NAME = f"mlake-test-sfn-{PIPELINE_ID}"
MAX_CONCURRENT = 40

#: A well-formed subject-bearing envelope, reused by the event builders.
ENVELOPE = build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=["a-123"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_state_machine(sfn_client, name: str) -> str:
    """Create a minimal SFN state machine and return its ARN."""
    iam = boto3.client("iam", region_name=REGION)
    trust_policy = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "states.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                }
            ],
        }
    )
    try:
        role_resp = iam.create_role(
            RoleName="sfn-test-role",
            AssumeRolePolicyDocument=trust_policy,
        )
    except iam.exceptions.EntityAlreadyExistsException:
        role_resp = iam.get_role(RoleName="sfn-test-role")
        role_arn = role_resp["Role"]["Arn"]
    else:
        role_arn = role_resp["Role"]["Arn"]

    asl = {
        "Comment": "Test state machine",
        "StartAt": "Pass",
        "States": {"Pass": {"Type": "Pass", "End": True}},
    }
    resp = sfn_client.create_state_machine(
        name=name,
        definition=json.dumps(asl),
        roleArn=role_arn,
        type="STANDARD",
    )
    return resp["stateMachineArn"]


def _create_data_bucket() -> None:
    """Create the S3 data bucket in moto."""
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket=DATA_BUCKET)


def _make_sqs_record(event_payload: dict) -> dict:
    """Build an SQS record dict wrapping an EventBridge event."""
    return {
        "body": json.dumps(event_payload),
        "messageId": "msg-integration-001",
    }


def _make_eventbridge_event(
    source: str = "media-lake.pipelines",
    detail_type: str = "PipelineTriggerRequested",
    detail: dict | None = None,
) -> dict:
    """Build a minimal EventBridge event payload.

    Every producer emits ``detail.envelope`` in the ``trigger-output/2`` shape and the
    worker refuses anything else at the door, so a default event carries one.
    """
    return {
        "source": source,
        "detail-type": detail_type,
        "detail": detail
        or {
            "tenant_id": TENANT_ID,
            "pipeline_id": PIPELINE_ID,
            "envelope": build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=["a-123"]),
        },
    }


# ---------------------------------------------------------------------------
# Tenant resolution (unit)
# ---------------------------------------------------------------------------


class TestResolveTenantId:
    """The execution tenant comes from the event, env var is the fallback."""

    def test_prefers_detail_camelcase_tenant_id(self):
        """Connector ``ObjectIngested`` carries ``detail.tenantId``."""
        from pipelines.workers.trigger.handler import _resolve_tenant_id

        with patch("pipelines.workers.trigger.handler.TENANT_ID", "env-tenant"):
            event = {"detail": {"tenantId": "connector-tenant"}}
            assert _resolve_tenant_id(event) == "connector-tenant"

    def test_prefers_detail_snake_case_tenant_id(self):
        """Asset / pipeline events carry ``detail.tenant_id``."""
        from pipelines.workers.trigger.handler import _resolve_tenant_id

        with patch("pipelines.workers.trigger.handler.TENANT_ID", "env-tenant"):
            event = {"detail": {"tenant_id": "asset-tenant"}}
            assert _resolve_tenant_id(event) == "asset-tenant"

    def test_falls_back_to_top_level_then_env(self):
        from pipelines.workers.trigger.handler import _resolve_tenant_id

        with patch("pipelines.workers.trigger.handler.TENANT_ID", "env-tenant"):
            assert _resolve_tenant_id({"tenant_id": "top-tenant"}) == "top-tenant"
            assert _resolve_tenant_id({"detail": {}}) == "env-tenant"
            assert _resolve_tenant_id({}) == "env-tenant"


# ---------------------------------------------------------------------------
# Correlation + cause resolution (unit)
# ---------------------------------------------------------------------------


class TestResolveCorrelation:
    """Precedence: explicit → producer event_id → EventBridge id → minted."""

    def test_top_level_correlation_is_explicit(self):
        from pipelines.workers.trigger.handler import _resolve_correlation

        cid, quality = _resolve_correlation({"correlation_id": "top", "id": "eb-1"})
        assert (cid, quality) == ("top", "explicit")

    def test_detail_correlation_is_explicit_and_beats_event_id(self):
        from pipelines.workers.trigger.handler import _resolve_correlation

        event = {"id": "eb-1", "detail": {"correlation_id": "nested", "event_id": "ev-9"}}
        assert _resolve_correlation(event) == ("nested", "explicit")

    def test_producer_event_id_stands_in_for_a_lost_correlation(self):
        """A domain event published without a request context still has ``event_id``."""
        from pipelines.workers.trigger.handler import _resolve_correlation

        event = {"id": "eb-1", "detail": {"event_id": "ev-9", "asset_id": "a-1"}}
        assert _resolve_correlation(event) == ("ev-9", "event")

    def test_eventbridge_id_joins_sibling_pipelines_from_one_ingest(self):
        """Connector ``ObjectIngested`` carries neither correlation nor event_id.

        Before this fallback each subscribed pipeline minted its own root, so one upload
        produced N unrelated correlation trees. Every rule delivery of one event shares
        the EventBridge ``id``.
        """
        from pipelines.workers.trigger.handler import _resolve_correlation

        event = {
            "id": "7c1e8b2a-eb",
            "source": "media-lake.connectors",
            "detail": {"asset_id": "a-1", "tenant_id": TENANT_ID},
        }
        assert _resolve_correlation(event) == ("7c1e8b2a-eb", "transport")

    def test_mints_when_nothing_usable_is_present(self):
        from pipelines.workers.trigger.handler import _resolve_correlation

        cid, quality = _resolve_correlation({"detail": {}})
        assert quality == "minted"
        assert len(cid) == 32

    def test_legacy_wrapper_returns_only_the_id(self):
        from pipelines.workers.trigger.handler import _resolve_correlation_id

        assert _resolve_correlation_id({"correlation_id": "top"}) == "top"


class TestResolveCause:
    """The causal edge is lifted from the event, never from ``triggered_by``."""

    def test_metadata_write_names_node_run_and_execution(self):
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "AssetMetadataUpdated",
            "detail": {
                "event_id": "ev-1",
                "created_by_run_id": "nr-42",
                "execution_id": "exec-7",
                # Must NOT be read as a cause: it is the initiating USER field.
                "triggered_by": "user-1",
            },
        }
        assert _resolve_cause(event) == {
            "trigger_event_id": "ev-1",
            "trigger_detail_type": "AssetMetadataUpdated",
            "cause_node_run_id": "nr-42",
            "cause_execution_id": "exec-7",
        }

    def test_representation_registered_reads_produced_by(self):
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "RepresentationRegistered",
            "detail": {
                "event_id": "ev-2",
                "produced_by": {"node_run_id": "nr-9", "execution_id": "exec-3"},
            },
        }
        cause = _resolve_cause(event)
        assert cause["cause_node_run_id"] == "nr-9"
        assert cause["cause_execution_id"] == "exec-3"

    def test_produced_by_pipeline_run_id_is_the_execution(self):
        """What the node middleware ACTUALLY stamps (``AssetAccessor`` →
        ``producedBy.pipeline_run_id = ctx.execution_id``, ``nodeRunId``). Found
        live: every proxy registration named its execution this way and every
        cause still read "unresolved"."""
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "RepresentationRegistered",
            "detail": {
                "event_id": "ev-2",
                "produced_by": {
                    "kind": "node_run",
                    "nodeRunId": "nr-9",
                    "pipeline_run_id": "exec-3",
                },
            },
        }
        cause = _resolve_cause(event)
        assert cause["cause_node_run_id"] == "nr-9"
        assert cause["cause_execution_id"] == "exec-3"

    def test_alias_moved_reads_the_workflow_actor_run_id(self):
        """One versioned write emits ``AssetMetadataUpdated`` AND then
        ``MetadataAliasUpdated``; a compound trigger subscribes to both, so which
        one satisfies its last condition is a race. Measured live on two real
        broadcast programmes: the run satisfied by the alias event reported
        ``causeResolution: unresolved`` with zero edges while its twin resolved to
        depth 1. The alias event spells the producer ``actor.run_id``."""
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "MetadataAliasUpdated",
            "detail": {
                "event_id": "ev-4",
                "namespace": "speech.diarization",
                "alias": "production",
                "action": "promoted",
                "actor": {"type": "workflow", "id": "nr-42", "run_id": "nr-42"},
            },
        }
        cause = _resolve_cause(event)
        assert cause["cause_node_run_id"] == "nr-42"
        assert cause["trigger_detail_type"] == "MetadataAliasUpdated"

    def test_alias_moved_by_a_human_names_no_cause(self):
        """A human promote is a person, not a producing run. Reading its actor as
        a cause would draw an edge from whatever execution that person last ran."""
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "MetadataAliasUpdated",
            "detail": {
                "event_id": "ev-5",
                "actor": {"type": "human", "id": "user-1", "principal_type": "user"},
            },
        }
        cause = _resolve_cause(event)
        assert "cause_node_run_id" not in cause
        assert "cause_execution_id" not in cause

    def test_manual_start_names_no_cause(self):
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "PipelineTriggerRequested",
            "detail": {"triggered_by": "user-1", "pipeline_id": PIPELINE_ID},
        }
        assert _resolve_cause(event) == {"trigger_detail_type": "PipelineTriggerRequested"}

    def test_entity_created_reads_the_verified_writer_run(self):
        """An entity a workflow created names its producer only inside the
        ``provenance`` stamp. Found live: every run an entity event started read
        ``causeResolution: unresolved`` with no edge back to the creating run."""
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "EntityCreated",
            "detail": {
                "event_id": "ev-6",
                "entity_id": "ent-1",
                "created_by": "service:pipelines",
                "provenance": {
                    "origin": "pipeline",
                    "actor": {"kind": "pipeline", "id": "pipe-up"},
                    "writerRun": {
                        "executionId": "exec-up",
                        "nodeRunId": "nr-11",
                        "pipeline": {"kind": "pipeline", "id": "pipe-up", "nameAtWrite": "Up"},
                        "node": {"kind": "node", "id": "n1", "nameAtWrite": "Create"},
                    },
                },
            },
        }
        assert _resolve_cause(event) == {
            "trigger_event_id": "ev-6",
            "trigger_detail_type": "EntityCreated",
            "cause_node_run_id": "nr-11",
            "cause_execution_id": "exec-up",
        }

    def test_relationship_created_with_unverified_run_names_only_the_node_run(self):
        """An unverified run id is a node-run claim, not an execution: it goes to
        the NODERUN pointer resolution, never straight onto the edge."""
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "RelationshipCreated",
            "detail": {
                "event_id": "ev-7",
                "provenance": {"origin": "user", "unverifiedNodeRunId": "nr-12"},
            },
        }
        cause = _resolve_cause(event)
        assert cause["cause_node_run_id"] == "nr-12"
        assert "cause_execution_id" not in cause

    def test_human_entity_provenance_names_no_cause(self):
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "AssetRelationshipCreated",
            "detail": {
                "event_id": "ev-8",
                "provenance": {"origin": "user", "actor": {"kind": "user", "id": "u-1"}},
            },
        }
        cause = _resolve_cause(event)
        assert "cause_node_run_id" not in cause
        assert "cause_execution_id" not in cause

    def test_entity_created_with_the_real_owner_stamp(self):
        """The stamp the entity service actually records (``stamp_for_write`` with a
        verified run), not a hand-built dict — pins the contract shape end to end."""
        from pipelines.workers.trigger.handler import _resolve_cause
        from shared_utilities.provenance import stamp_for_write

        provenance = stamp_for_write(
            principal_type="service",
            principal_id="pipelines",
            user_id="",
            run_id="nr-real",
            verified_writer_run={
                "executionId": "exec-real",
                "pipeline": {"kind": "pipeline", "id": "pipe-up", "nameAtWrite": "Up"},
                "node": {"kind": "node", "id": "n1", "nameAtWrite": "Create person"},
            },
            written_at="2026-11-11T00:00:00Z",
        )
        event = {
            "detail-type": "EntityCreated",
            "detail": {"event_id": "ev-real", "entity_type": "person", "provenance": provenance},
        }
        cause = _resolve_cause(event)
        assert cause["cause_execution_id"] == "exec-real"
        assert cause["cause_node_run_id"] == "nr-real"

    def test_flat_run_keys_win_over_provenance(self):
        from pipelines.workers.trigger.handler import _resolve_cause

        event = {
            "detail-type": "EntityMetadataUpdated",
            "detail": {
                "event_id": "ev-9",
                "created_by_run_id": "nr-flat",
                "execution_id": "exec-flat",
                "provenance": {"writerRun": {"executionId": "exec-p", "nodeRunId": "nr-p"}},
            },
        }
        cause = _resolve_cause(event)
        assert cause["cause_node_run_id"] == "nr-flat"
        assert cause["cause_execution_id"] == "exec-flat"


class TestCompletionEventSynthesisesSubject:
    """The producer side of the pipeline-event-trigger fix (story A1-2)."""

    def test_execution_completed_with_asset_ids_yields_an_asset_subject(self):
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        event = {
            "source": "media-lake.pipelines",
            "detail-type": "ExecutionCompleted",
            "detail": {
                "tenant_id": TENANT_ID,
                "execution_id": "exec-up",
                "pipeline_id": "pipe-up",
                "asset_ids": ["a-1", "a-2"],
                "correlation_id": "corr-1",
            },
        }
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        assert [s["assetId"] for s in envelope["subjects"]] == ["a-1", "a-2"]

    def test_execution_completed_without_assets_is_still_refused(self):
        """A subjectless completion (schedule-triggered upstream) must not start a run."""
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        event = {
            "source": "media-lake.pipelines",
            "detail-type": "ExecutionCompleted",
            "detail": {"tenant_id": TENANT_ID, "execution_id": "exec-up", "asset_ids": []},
        }
        assert _synthesize_service_event_envelope(event) is None


class TestCollectionSubjectEvents:
    """CollectionCreated / Updated / RuleStateChanged carry only ``collection_id``."""

    @staticmethod
    def _event(detail_type="CollectionCreated", source="media-lake.collections", **detail):
        return {
            "source": source,
            "detail-type": detail_type,
            "detail": {"tenant_id": TENANT_ID, "collection_id": "col-1", **detail},
        }

    @pytest.mark.parametrize(
        "detail_type", ["CollectionCreated", "CollectionUpdated", "CollectionRuleStateChanged"]
    )
    def test_a_collection_event_yields_a_run_input_with_the_collection_id(self, detail_type):
        from pipelines.workers.trigger.handler import (
            _normalize_trigger_output,
            _synthesize_service_event_envelope,
        )
        from shared_utilities.trigger_envelope import parse_envelope

        event = self._event(detail_type)
        envelope = _synthesize_service_event_envelope(event)
        assert envelope is not None
        assert envelope["subjects"] == [] and envelope["params"] == {"collectionId": "col-1"}
        parse_envelope(envelope)
        output = _normalize_trigger_output({"detail": {"envelope": envelope}})
        assert output["collectionId"] == "col-1" and output["subject"] is None

    def test_an_item_event_keeps_its_asset_subject(self):
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        envelope = _synthesize_service_event_envelope(
            self._event("CollectionItemAdded", asset_id="a-1")
        )
        assert [s["assetId"] for s in envelope["subjects"]] == ["a-1"]
        assert "collectionId" not in envelope["params"]

    def test_another_domain_naming_a_collection_is_still_refused(self):
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        assert _synthesize_service_event_envelope(self._event(source="media-lake.assets")) is None

    def test_an_event_without_a_collection_id_is_refused(self):
        from pipelines.workers.trigger.handler import _synthesize_service_event_envelope

        event = self._event()
        del event["detail"]["collection_id"]
        assert _synthesize_service_event_envelope(event) is None


class TestStampCarriesCorrelationQualityAndCause:
    @mock_aws
    def test_stamp_writes_quality_and_cause_once(self):
        """The row carries quality + cause; a second stamp cannot rewrite them."""
        from pipelines.workers.trigger import handler as h

        ddb = boto3.resource("dynamodb", region_name=REGION)
        table = ddb.create_table(
            TableName="exec-table",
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
        with (
            patch.object(h, "EXECUTIONS_TABLE", "exec-table"),
            patch.dict("os.environ", {"AWS_DEFAULT_REGION": REGION}),
        ):
            h._stamp_execution_attributes(
                TENANT_ID,
                "exec-1",
                PIPELINE_ID,
                correlation_id="c-1",
                correlation_quality="transport",
                cause={"trigger_event_id": "ev-1", "cause_execution_id": "exec-0"},
            )
            # Re-delivery with different values: if_not_exists keeps the first.
            h._stamp_execution_attributes(
                TENANT_ID,
                "exec-1",
                PIPELINE_ID,
                correlation_id="c-2",
                correlation_quality="minted",
                cause={"trigger_event_id": "ev-2", "cause_execution_id": "exec-9"},
            )
        item = table.get_item(Key={"PK": f"TENANT#{TENANT_ID}", "SK": "EXEC#exec-1"})["Item"]
        assert item["correlation_id"] == "c-1"
        assert item["correlation_quality"] == "transport"
        assert item["trigger_event_id"] == "ev-1"
        assert item["cause_execution_id"] == "exec-0"


class TestHopGuard:
    """Runtime hop guard: depth = cause depth + 1, refused past 8."""

    def _exec_table(self):
        ddb = boto3.resource("dynamodb", region_name=REGION)
        return ddb.create_table(
            TableName="exec-table",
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

    def test_no_cause_is_depth_zero_without_a_read(self):
        from pipelines.workers.trigger import handler as h

        with patch.object(h, "_get_dynamodb_resource", side_effect=AssertionError("no read")):
            assert h._resolve_trigger_depth(TENANT_ID, {}) == 0

    @mock_aws
    def test_depth_is_cause_depth_plus_one_and_is_stamped(self):
        from pipelines.workers.trigger import handler as h

        table = self._exec_table()
        with (
            patch.object(h, "EXECUTIONS_TABLE", "exec-table"),
            patch.dict("os.environ", {"AWS_DEFAULT_REGION": REGION}),
        ):
            # Root run: no cause → depth 0, stamped.
            h._stamp_execution_attributes(TENANT_ID, "exec-root", PIPELINE_ID, trigger_depth=0)
            # Chained run caused by the root.
            depth = h._resolve_trigger_depth(TENANT_ID, {"cause_execution_id": "exec-root"})
            assert depth == 1
            h._stamp_execution_attributes(TENANT_ID, "exec-1", PIPELINE_ID, trigger_depth=depth)
            # Next hop reads the stamped value.
            assert h._resolve_trigger_depth(TENANT_ID, {"cause_execution_id": "exec-1"}) == 2
        assert (
            table.get_item(Key={"PK": f"TENANT#{TENANT_ID}", "SK": "EXEC#exec-1"})["Item"][
                "trigger_depth"
            ]
            == 1
        )

    @mock_aws
    def test_unknown_cause_row_counts_as_depth_zero_cause(self):
        """A cause started before the stamp existed must not refuse the start."""
        from pipelines.workers.trigger import handler as h

        self._exec_table()
        with (
            patch.object(h, "EXECUTIONS_TABLE", "exec-table"),
            patch.dict("os.environ", {"AWS_DEFAULT_REGION": REGION}),
        ):
            assert h._resolve_trigger_depth(TENANT_ID, {"cause_execution_id": "exec-old"}) == 1

    @mock_aws
    def test_a_bare_node_run_resolves_to_its_execution_through_the_pointer(self):
        """A metadata write names only ``created_by_run_id``; the NODERUN# pointer
        row the step-I/O ingest writes is what turns that into a drawable edge."""
        from pipelines.workers.trigger import handler as h

        table = self._exec_table()
        table.put_item(
            Item={
                "PK": f"TENANT#{TENANT_ID}",
                "SK": "NODERUN#nr-42",
                "type": "NODE_RUN_POINTER",
                "execution_id": "exec-7",
            }
        )
        with (
            patch.object(h, "EXECUTIONS_TABLE", "exec-table"),
            patch.dict("os.environ", {"AWS_DEFAULT_REGION": REGION}),
        ):
            cause = {"trigger_event_id": "ev-1", "cause_node_run_id": "nr-42"}
            h._resolve_cause_execution_from_node_run(TENANT_ID, cause)
            assert cause["cause_execution_id"] == "exec-7"

            # No pointer (ingest lag, an old row): stays unresolved — never guessed.
            unknown = {"trigger_event_id": "ev-1", "cause_node_run_id": "nr-none"}
            h._resolve_cause_execution_from_node_run(TENANT_ID, unknown)
            assert "cause_execution_id" not in unknown

            # An explicit execution id is never overwritten by the pointer.
            explicit = {"cause_node_run_id": "nr-42", "cause_execution_id": "exec-explicit"}
            h._resolve_cause_execution_from_node_run(TENANT_ID, explicit)
            assert explicit["cause_execution_id"] == "exec-explicit"

    def test_pointer_lookup_failure_leaves_the_cause_unresolved(self):
        from pipelines.workers.trigger import handler as h

        with (
            patch.object(h, "EXECUTIONS_TABLE", "exec-table"),
            patch.object(h, "_get_dynamodb_resource", side_effect=RuntimeError("down")),
        ):
            cause = {"cause_node_run_id": "nr-42"}
            h._resolve_cause_execution_from_node_run(TENANT_ID, cause)
            assert "cause_execution_id" not in cause

    def test_read_failure_fails_open(self):
        from pipelines.workers.trigger import handler as h

        with (
            patch.object(h, "EXECUTIONS_TABLE", "exec-table"),
            patch.object(h, "_get_dynamodb_resource", side_effect=RuntimeError("ddb down")),
        ):
            assert h._resolve_trigger_depth(TENANT_ID, {"cause_execution_id": "x"}) == 1

    @mock_aws
    def test_start_past_the_limit_is_refused_and_acked(self):
        """The record is dropped (no raise, no requeue) and nothing starts."""
        from pipelines.workers.trigger import handler as h

        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)
        _create_data_bucket()
        self._exec_table()

        event = {
            "source": "media-lake.assets",
            "detail-type": "AssetMetadataUpdated",
            "detail": {
                "tenant_id": TENANT_ID,
                "asset_id": "a-123",
                "namespace": "speech.diarization",
                "execution_id": "exec-deep",
                "created_by_run_id": "nr-1",
            },
        }
        with (
            patch.object(h, "_get_sfn_client", return_value=sfn_client),
            patch.object(h, "_get_s3_client", return_value=boto3.client("s3", region_name=REGION)),
            patch.object(h, "STATE_MACHINE_ARN", sfn_arn),
            patch.object(h, "PIPELINE_ID", PIPELINE_ID),
            patch.object(h, "TENANT_ID", TENANT_ID),
            patch.object(h, "DATA_BUCKET", DATA_BUCKET),
            patch.object(h, "ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch.object(h, "MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
            patch.object(h, "EXECUTIONS_TABLE", "exec-table"),
            patch.dict("os.environ", {"AWS_DEFAULT_REGION": REGION}),
        ):
            # The causing execution sits AT the limit, so this one would be limit+1.
            h._stamp_execution_attributes(
                TENANT_ID, "exec-deep", PIPELINE_ID, trigger_depth=h.TRIGGER_MAX_HOP_DEPTH
            )
            h._process_record(_make_sqs_record(event))

        assert sfn_client.list_executions(stateMachineArn=sfn_arn)["executions"] == []

    @mock_aws
    def test_start_within_the_limit_carries_depth_in_context(self):
        from pipelines.workers.trigger import handler as h

        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)
        _create_data_bucket()
        self._exec_table()

        event = {
            "source": "media-lake.assets",
            "detail-type": "AssetMetadataUpdated",
            "detail": {
                "tenant_id": TENANT_ID,
                "asset_id": "a-123",
                "namespace": "speech.diarization",
                "execution_id": "exec-parent",
            },
        }
        with (
            patch.object(h, "_get_sfn_client", return_value=sfn_client),
            patch.object(h, "_get_s3_client", return_value=boto3.client("s3", region_name=REGION)),
            patch.object(h, "STATE_MACHINE_ARN", sfn_arn),
            patch.object(h, "PIPELINE_ID", PIPELINE_ID),
            patch.object(h, "TENANT_ID", TENANT_ID),
            patch.object(h, "DATA_BUCKET", DATA_BUCKET),
            patch.object(h, "ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch.object(h, "MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
            patch.object(h, "EXECUTIONS_TABLE", "exec-table"),
            patch.dict("os.environ", {"AWS_DEFAULT_REGION": REGION}),
        ):
            h._stamp_execution_attributes(TENANT_ID, "exec-parent", PIPELINE_ID, trigger_depth=2)
            h._process_record(_make_sqs_record(event))

        [execution] = sfn_client.list_executions(stateMachineArn=sfn_arn)["executions"]
        sfn_input = json.loads(
            sfn_client.describe_execution(executionArn=execution["executionArn"])["input"]
        )
        assert sfn_input["context"]["trigger_depth"] == 3
        assert sfn_input["context"]["cause_execution_id"] == "exec-parent"


# ---------------------------------------------------------------------------
# Integration tests
# ---------------------------------------------------------------------------


class TestTriggerWorkerIntegration:
    """Integration tests for the trigger worker using moto-mocked AWS services."""

    @mock_aws
    def test_processes_sqs_message_and_starts_sfn_execution(self):
        """Full flow: SQS message → S3 writes → SFN execution started.

        : trigger worker receives an EventBridge
        event via SQS and starts a Step Functions execution.
        """
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)
        _create_data_bucket()

        event = _make_eventbridge_event()
        record = _make_sqs_record(event)

        with (
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn_client),
            patch(
                "pipelines.workers.trigger.handler._get_s3_client",
                return_value=boto3.client("s3", region_name=REGION),
            ),
            patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", sfn_arn),
            patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE_ID),
            patch("pipelines.workers.trigger.handler.TENANT_ID", TENANT_ID),
            patch("pipelines.workers.trigger.handler.DATA_BUCKET", DATA_BUCKET),
            patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
        ):
            from pipelines.workers.trigger.handler import _process_record

            _process_record(record)

        # Verify SFN execution was started
        executions = sfn_client.list_executions(
            stateMachineArn=sfn_arn,
            statusFilter="RUNNING",
        )
        assert len(executions["executions"]) == 1

        # Verify execution input contains expected structure
        exec_arn = executions["executions"][0]["executionArn"]
        desc = sfn_client.describe_execution(executionArn=exec_arn)
        sfn_input = json.loads(desc["input"])

        # Node data is not threaded through SFN state — only context metadata.
        assert "payload_uri" not in sfn_input
        assert "nodes" not in sfn_input
        assert sfn_input["context"]["tenant_id"] == TENANT_ID
        assert sfn_input["context"]["pipeline_id"] == PIPELINE_ID
        assert sfn_input["context"]["data_bucket"] == DATA_BUCKET

    @mock_aws
    def test_execution_tenant_comes_from_event_not_env(self):
        """The execution is stamped with the event's tenant, not the env var.

        Regression: the trigger used to stamp every execution with its own
        ``TENANT_ID`` env var, so a connector-ingested object whose event
        carried a different tenant ran the whole pipeline — and every
        node→service call — under the wrong tenant (404s on the asset). The
        tenant on the triggering event must win and scope the S3 prefix.
        """
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)
        _create_data_bucket()

        event_tenant = "tenant-from-connector"
        event = _make_eventbridge_event(
            source="media-lake.connectors",
            detail_type="ObjectIngested",
            # asset_id present: a legitimate ingest announcement (3.0.1 contract —
            # the trigger drops asset-less connector ObjectIngested events).
            detail={
                "tenantId": event_tenant,
                "connectorId": "c-1",
                "envelope": build_envelope(
                    origin=OriginKind.CONNECTOR, subject_asset_ids=["ast-1"]
                ),
            },
        )
        record = _make_sqs_record(event)

        with (
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn_client),
            patch(
                "pipelines.workers.trigger.handler._get_s3_client",
                return_value=boto3.client("s3", region_name=REGION),
            ),
            patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", sfn_arn),
            patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE_ID),
            patch("pipelines.workers.trigger.handler.TENANT_ID", "tenant-pipeline-default"),
            patch("pipelines.workers.trigger.handler.DATA_BUCKET", DATA_BUCKET),
            patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
        ):
            from pipelines.workers.trigger.handler import _process_record

            _process_record(record)

        executions = sfn_client.list_executions(
            stateMachineArn=sfn_arn,
            statusFilter="RUNNING",
        )
        assert len(executions["executions"]) == 1
        exec_arn = executions["executions"][0]["executionArn"]
        sfn_input = json.loads(sfn_client.describe_execution(executionArn=exec_arn)["input"])

        assert sfn_input["context"]["tenant_id"] == event_tenant
        assert f"executions/{event_tenant}/" in sfn_input["context"]["execution_prefix"]
        assert "payload_uri" not in sfn_input

    @mock_aws
    def test_writes_trigger_payload_and_node_input_to_s3(self):
        """Verifies S3 objects are written for trigger payload and first node input."""
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        s3_client = boto3.client("s3", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)
        _create_data_bucket()

        event = _make_eventbridge_event(
            detail={
                "tenant_id": TENANT_ID,
                "pipeline_id": PIPELINE_ID,
                "envelope": ENVELOPE,
            },
        )
        record = _make_sqs_record(event)

        with (
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn_client),
            patch("pipelines.workers.trigger.handler._get_s3_client", return_value=s3_client),
            patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", sfn_arn),
            patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE_ID),
            patch("pipelines.workers.trigger.handler.TENANT_ID", TENANT_ID),
            patch("pipelines.workers.trigger.handler.DATA_BUCKET", DATA_BUCKET),
            patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
        ):
            from pipelines.workers.trigger.handler import _process_record

            _process_record(record)

        # List objects in the data bucket to verify S3 writes
        objects = s3_client.list_objects_v2(Bucket=DATA_BUCKET, Prefix="executions/")
        keys = [obj["Key"] for obj in objects.get("Contents", [])]

        # Should have trigger payload and first node input
        trigger_keys = [k for k in keys if "trigger/payload.json" in k]
        node_keys = [k for k in keys if f"nodes/{ENTRY_INSTANCE_IDS[0]}/input.json" in k]
        assert len(trigger_keys) == 1, f"Expected 1 trigger payload, got {trigger_keys}"
        assert len(node_keys) == 1, f"Expected 1 node input, got {node_keys}"

        # Verify trigger payload content — now the CANONICAL normalized output
        # The canonical envelope-shaped output, plus the raw event — which lives HERE
        # and only here, because Re-run replays the byte-faithful original.
        trigger_obj = s3_client.get_object(Bucket=DATA_BUCKET, Key=trigger_keys[0])
        trigger_body = json.loads(trigger_obj["Body"].read())
        assert trigger_body["schema"] == "trigger-output/3"
        assert trigger_body["subject"] == {"kind": "asset", "assetId": "a-123"}
        assert trigger_body["assetId"] == "a-123"
        assert trigger_body["_raw"]["source"] == "media-lake.pipelines"
        assert trigger_body["_raw"]["detail-type"] == "PipelineTriggerRequested"

        # Verify entry-node input shape — ``data`` is the same normalized output, minus
        # ``_raw``: that belongs to Re-run and stays in trigger/payload.json.
        node_obj = s3_client.get_object(Bucket=DATA_BUCKET, Key=node_keys[0])
        node_body = json.loads(node_obj["Body"].read())
        assert node_body["source_instance_id"] == "trigger"
        assert node_body["source_handle"] == "trigger"
        assert node_body["data"]["subject"] == {"kind": "asset", "assetId": "a-123"}
        assert node_body["data"]["assetId"] == "a-123"
        assert "_raw" not in node_body["data"]

    @mock_aws
    def test_enforces_concurrency_limit(self):
        """At the ceiling, processing raises ExecutionThrottled so the caller re-queues."""
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)
        _create_data_bucket()

        # Start executions up to the limit (use limit=2 for speed)
        low_limit = 2
        for i in range(low_limit):
            unique_event = _make_eventbridge_event(
                detail={"index": i, "tenant_id": TENANT_ID, "envelope": ENVELOPE},
            )
            sfn_client.start_execution(
                stateMachineArn=sfn_arn,
                name=f"pre-existing-exec-{i}",
                input=json.dumps(unique_event),
            )

        # Now try to process another record — should raise
        event = _make_eventbridge_event(
            detail={
                "tenant_id": TENANT_ID,
                "pipeline_id": PIPELINE_ID,
                "new": True,
                "envelope": ENVELOPE,
            },
        )
        record = _make_sqs_record(event)

        with (
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn_client),
            patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", sfn_arn),
            patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE_ID),
            patch("pipelines.workers.trigger.handler.TENANT_ID", TENANT_ID),
            patch("pipelines.workers.trigger.handler.DATA_BUCKET", DATA_BUCKET),
            patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", low_limit),
        ):
            from pipelines.workers.trigger.handler import ExecutionThrottled, _process_record

            with pytest.raises(ExecutionThrottled, match="Max concurrent executions"):
                _process_record(record)

    @mock_aws
    def test_handles_duplicate_execution_idempotently(self):
        """Duplicate execution names are handled gracefully (idempotent)."""
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        s3_client = boto3.client("s3", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)
        _create_data_bucket()

        event = _make_eventbridge_event()
        record = _make_sqs_record(event)

        with (
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn_client),
            patch("pipelines.workers.trigger.handler._get_s3_client", return_value=s3_client),
            patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", sfn_arn),
            patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE_ID),
            patch("pipelines.workers.trigger.handler.TENANT_ID", TENANT_ID),
            patch("pipelines.workers.trigger.handler.DATA_BUCKET", DATA_BUCKET),
            patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
        ):
            from pipelines.workers.trigger.handler import _process_record

            # First call succeeds
            _process_record(record)

            # Second call with same event (same execution name) should not raise
            _process_record(record)

        # Only one execution should exist (duplicate was skipped)
        executions = sfn_client.list_executions(stateMachineArn=sfn_arn)
        assert len(executions["executions"]) == 1

    @mock_aws
    def test_handler_processes_sqs_batch(self):
        """The top-level handler processes a batch of SQS records by calling
        _process_record for each record in the batch."""
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        s3_client = boto3.client("s3", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)
        _create_data_bucket()

        events = [
            _make_eventbridge_event(
                detail={"index": 0, "tenant_id": TENANT_ID, "envelope": ENVELOPE}
            ),
            _make_eventbridge_event(
                detail={"index": 1, "tenant_id": TENANT_ID, "envelope": ENVELOPE}
            ),
        ]

        with (
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn_client),
            patch("pipelines.workers.trigger.handler._get_s3_client", return_value=s3_client),
            patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", sfn_arn),
            patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE_ID),
            patch("pipelines.workers.trigger.handler.TENANT_ID", TENANT_ID),
            patch("pipelines.workers.trigger.handler.DATA_BUCKET", DATA_BUCKET),
            patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
        ):
            from pipelines.workers.trigger.handler import _process_record

            # Process each record individually (simulating what handler() does)
            for event in events:
                record = _make_sqs_record(event)
                _process_record(record)

        # Both events should have started executions
        executions = sfn_client.list_executions(
            stateMachineArn=sfn_arn,
            statusFilter="RUNNING",
        )
        assert len(executions["executions"]) == 2

    @mock_aws
    def test_invalid_json_body_handled_gracefully(self):
        """Invalid JSON in SQS message body does not crash the worker."""
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)

        record = {"body": "not-valid-json{{{", "messageId": "msg-bad"}

        with (
            patch("pipelines.workers.trigger.handler._get_sfn_client", return_value=sfn_client),
            patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", sfn_arn),
            patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE_ID),
            patch("pipelines.workers.trigger.handler.TENANT_ID", TENANT_ID),
            patch("pipelines.workers.trigger.handler.DATA_BUCKET", DATA_BUCKET),
            patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
        ):
            from pipelines.workers.trigger.handler import _process_record

            # Should not raise — logs error and returns
            _process_record(record)

        # No executions should have been started
        executions = sfn_client.list_executions(stateMachineArn=sfn_arn)
        assert len(executions["executions"]) == 0

    @mock_aws
    def test_missing_env_vars_returns_early(self):
        """When required env vars are missing, processing returns without error."""
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn_client, SFN_NAME)

        event = _make_eventbridge_event()
        record = _make_sqs_record(event)

        # Missing STATE_MACHINE_ARN
        with (
            patch("pipelines.workers.trigger.handler.STATE_MACHINE_ARN", ""),
            patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE_ID),
            patch("pipelines.workers.trigger.handler.TENANT_ID", TENANT_ID),
            patch("pipelines.workers.trigger.handler.DATA_BUCKET", DATA_BUCKET),
            patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
        ):
            from pipelines.workers.trigger.handler import _process_record

            _process_record(record)

        # No executions started
        executions = sfn_client.list_executions(stateMachineArn=sfn_arn)
        assert len(executions["executions"]) == 0


class TestTriggerProvisioningStoresRuleArns:
    """Integration tests verifying that trigger provisioning stores EventBridge
    rule ARNs on the Pipeline model."""

    @mock_aws
    def test_provisioner_stores_eventbridge_rule_arns(self):
        """When a pipeline with triggers is provisioned, rule ARNs are stored
        in the ProvisionedResources.eventbridge_rule_arns dict.

        """
        from pipelines.workers.trigger.handler import generate_execution_name  # noqa: F401

        # Set up AWS resources
        events_client = boto3.client("events", region_name=REGION)
        events_client.create_event_bus(Name="test-events")

        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        iam_client = boto3.client("iam", region_name=REGION)
        sqs_client = boto3.client("sqs", region_name=REGION)
        s3_client = boto3.client("s3", region_name=REGION)
        lambda_client = boto3.client("lambda", region_name=REGION)

        # Create S3 bucket for artifacts
        s3_client.create_bucket(Bucket="test-content")

        # Create permissions boundary
        iam_client.create_policy(
            PolicyName="test-boundary",
            PolicyDocument=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}],
                }
            ),
        )

        from domain.models import TriggerConfig
        from infra.provisioner import PipelineProvisioner

        provisioner = PipelineProvisioner(
            region=REGION,
            account_id=ACCOUNT_ID,
            sfn_client=sfn_client,
            lambda_client=lambda_client,
            iam_client=iam_client,
            sqs_client=sqs_client,
            events_client=events_client,
            s3_client=s3_client,
            permissions_boundary_arn=f"arn:aws:iam::{ACCOUNT_ID}:policy/test-boundary",
            resource_prefix="mlake",
            environment="test",
        )

        # Patch IAM attach for AWS-managed policies
        original_attach = iam_client.attach_role_policy

        def _attach(RoleName, PolicyArn):  # noqa: N803
            if PolicyArn.startswith("arn:aws:iam::aws:policy/"):
                return {"ResponseMetadata": {"HTTPStatusCode": 200}}
            return original_attach(RoleName=RoleName, PolicyArn=PolicyArn)

        iam_client.attach_role_policy = _attach

        triggers = [
            TriggerConfig(
                trigger_type="eventbridge",
                event_pattern={
                    "source": ["media-lake.pipelines"],
                    "detail-type": ["PipelineTriggerRequested"],
                    "detail": {"tenant_id": [TENANT_ID], "pipeline_id": [PIPELINE_ID]},
                },
            ),
            TriggerConfig(
                trigger_type="eventbridge",
                event_pattern={
                    "source": ["media-lake.connectors"],
                    "detail-type": ["ObjectIngested"],
                    "detail": {"tenant_id": [TENANT_ID]},
                },
            ),
        ]

        # Create SFN for the target
        sfn_arn = _create_state_machine(sfn_client, f"mlake-test-sfn-{PIPELINE_ID}")

        result = provisioner.create_trigger_resources(
            pipeline_id=PIPELINE_ID,
            triggers=triggers,
            event_bus_name="test-events",
            sfn_arn=sfn_arn,
        )

        # Verify rule ARNs were created
        assert len(result.rule_arns) == 2
        for arn in result.rule_arns:
            assert arn.startswith("arn:aws:events:")

        # Verify queue was created
        assert result.queue_arn
        assert "sqs" in result.queue_arn

        # Verify DLQ was created
        assert result.dlq_arn
        assert "sqs" in result.dlq_arn

    @mock_aws
    def test_provisioned_resources_map_rule_arns_by_name(self):
        """ProvisionedResources.eventbridge_rule_arns maps rule names to ARNs.

        : rule ARNs are stored on the Pipeline model.
        """
        events_client = boto3.client("events", region_name=REGION)
        events_client.create_event_bus(Name="test-events")
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        iam_client = boto3.client("iam", region_name=REGION)
        sqs_client = boto3.client("sqs", region_name=REGION)
        s3_client = boto3.client("s3", region_name=REGION)
        lambda_client = boto3.client("lambda", region_name=REGION)

        s3_client.create_bucket(Bucket="test-content")
        iam_client.create_policy(
            PolicyName="test-boundary",
            PolicyDocument=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}],
                }
            ),
        )

        from domain.models import (
            ExecutionPattern,
            NodeCategory,
            NodeConfig,
            PipelineConfiguration,
            PipelineSettings,
        )
        from infra.provisioner import PipelineProvisioner

        provisioner = PipelineProvisioner(
            region=REGION,
            account_id=ACCOUNT_ID,
            sfn_client=sfn_client,
            lambda_client=lambda_client,
            iam_client=iam_client,
            sqs_client=sqs_client,
            events_client=events_client,
            s3_client=s3_client,
            permissions_boundary_arn=f"arn:aws:iam::{ACCOUNT_ID}:policy/test-boundary",
            resource_prefix="mlake",
            environment="test",
        )

        # Patch IAM attach
        original_attach = iam_client.attach_role_policy

        def _attach(RoleName, PolicyArn):  # noqa: N803
            if PolicyArn.startswith("arn:aws:iam::aws:policy/"):
                return {"ResponseMetadata": {"HTTPStatusCode": 200}}
            return original_attach(RoleName=RoleName, PolicyArn=PolicyArn)

        iam_client.attach_role_policy = _attach

        # Build a pipeline configuration with a trigger node
        trigger_node = NodeConfig(
            instance_id="n_trigger_01",
            node_type="manual-trigger",
            alias="trigger",
            category=NodeCategory.TRIGGER,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={
                "trigger_type": "eventbridge",
                "event_pattern": {
                    "source": ["media-lake.pipelines"],
                    "detail-type": ["PipelineTriggerRequested"],
                    "detail": {"tenant_id": [TENANT_ID], "pipeline_id": [PIPELINE_ID]},
                },
            },
        )

        config = PipelineConfiguration(
            nodes=[trigger_node],
            edges=[],
            settings=PipelineSettings(),
        )

        # Seed an artifact for the trigger node type (even though triggers
        # don't get Lambdas, the provisioner validates all node_packages)
        resources = provisioner.provision_pipeline(
            pipeline_id=PIPELINE_ID,
            tenant_id=TENANT_ID,
            caller_tenant_id=TENANT_ID,
            configuration=config,
            event_bus_name="test-events",
            node_packages={},
        )

        # Verify eventbridge_rule_arns is populated
        assert len(resources.eventbridge_rule_arns) == 1
        from shared_utilities.resource_naming import _pipeline_uid

        uid = _pipeline_uid(PIPELINE_ID)
        for rule_name, rule_arn in resources.eventbridge_rule_arns.items():
            # Rule names now embed a stable uid (derived from the pipeline id)
            # rather than the raw id, plus the pipeline's friendly name.
            assert uid in rule_name
            assert rule_arn.startswith("arn:aws:events:")

    @mock_aws
    def test_eventbridge_target_id_within_64_char_limit(self):
        """Regression: PutTargets rejects target IDs over 64 chars.

        With a long resource prefix and a full 36-char pipeline UUID the rule
        name (58) fits, but the naive ``{rule_name}-target`` id (65) exceeded
        EventBridge's 64-char ``targets.N.member.id`` limit and failed
        deployment. The provisioner must emit a target id <= 64 chars.

        Reproduces the reported failure (prefix ``mlv25``, env ``dev``,
        pipeline id ``954357de-a9cf-48e0-a8b4-39c92523f4a9``).
        """
        events_client = boto3.client("events", region_name=REGION)
        events_client.create_event_bus(Name="test-events")
        sfn_client = boto3.client("stepfunctions", region_name=REGION)
        iam_client = boto3.client("iam", region_name=REGION)
        sqs_client = boto3.client("sqs", region_name=REGION)
        s3_client = boto3.client("s3", region_name=REGION)
        lambda_client = boto3.client("lambda", region_name=REGION)

        s3_client.create_bucket(Bucket="test-content")

        from domain.models import TriggerConfig
        from infra.provisioner import PipelineProvisioner

        long_pipeline_id = "954357de-a9cf-48e0-a8b4-39c92523f4a9"

        provisioner = PipelineProvisioner(
            region=REGION,
            account_id=ACCOUNT_ID,
            sfn_client=sfn_client,
            lambda_client=lambda_client,
            iam_client=iam_client,
            sqs_client=sqs_client,
            events_client=events_client,
            s3_client=s3_client,
            resource_prefix="mlv25",
            environment="dev",
        )

        triggers = [
            TriggerConfig(
                trigger_type="eventbridge",
                event_pattern={
                    "source": ["media-lake.pipelines"],
                    "detail-type": ["PipelineTriggerRequested"],
                    "detail": {"pipeline_id": [long_pipeline_id]},
                },
            ),
        ]

        sfn_arn = _create_state_machine(sfn_client, f"mlake-dev-pipeline-{long_pipeline_id}")

        result = provisioner.create_trigger_resources(
            pipeline_id=long_pipeline_id,
            triggers=triggers,
            event_bus_name="test-events",
            sfn_arn=sfn_arn,
        )

        assert len(result.rule_arns) == 1
        rule_name = result.rule_arns[0].rsplit("/", 1)[-1]
        # Rule name itself must be within the 64-char limit.
        assert len(rule_name) <= 64, f"rule name too long ({len(rule_name)}): {rule_name}"

        # The actual target IDs registered with EventBridge must be <= 64 chars.
        targets_resp = events_client.list_targets_by_rule(
            Rule=rule_name, EventBusName="test-events"
        )
        target_ids = [t["Id"] for t in targets_resp.get("Targets", [])]
        assert target_ids, "expected at least one target on the rule"
        for target_id in target_ids:
            assert len(target_id) <= 64, (
                f"EventBridge target id exceeds 64 chars ({len(target_id)}): {target_id}"
            )


# ---------------------------------------------------------------------------
# Compound trigger (asset-conditions-trigger) — story A1-5
# ---------------------------------------------------------------------------

COMPOUND_CONDITIONS = json.dumps(
    {
        "conditions": [
            {
                "id": "proxy",
                "kind": "representation",
                "purposes": ["proxy/viewing"],
                "componentKinds": ["video"],
            },
            {
                "id": "diarization",
                "kind": "metadata",
                "namespace": "speech.diarization",
                "grain": "whole",
                "alias": "production",
            },
        ],
        "pairing": {"requireSharedSource": True},
    }
)
TRIGGER_STATE_TABLE = "mlake-test-trigger-state"
COMPOUND_ASSET = "asset-compound-0001"


def _proxy_registered_event(
    *,
    version_id: str = "ver-1",
    previous_version_id: str = "",
    detail_type: str = "RepresentationRegistered",
) -> dict:
    return {
        "id": f"eb-proxy-{version_id}",
        "source": "media-lake.assets",
        "detail-type": detail_type,
        "detail": {
            "tenant_id": TENANT_ID,
            "asset_id": COMPOUND_ASSET,
            "representation_id": "rep-proxy",
            "version_id": version_id,
            "previous_version_id": previous_version_id,
            "purposes": ["proxy/viewing"],
            "components": [{"component_id": "c1", "kind": "video", "format": "mp4"}],
            "content_hash": f"h-{version_id}",
            "derived_from": {"representationId": "rep-src"},
            "event_id": f"ev-proxy-{version_id}",
            "correlation_id": "corr-compound",
        },
    }


def _diarization_written_event(*, version: int = 1) -> dict:
    return {
        "id": f"eb-meta-{version}",
        "source": "media-lake.assets",
        "detail-type": "AssetMetadataUpdated",
        "detail": {
            "tenant_id": TENANT_ID,
            "asset_id": COMPOUND_ASSET,
            "namespace": "speech.diarization",
            "grain": "whole",
            "alias": "production",
            "meta_version": version,
            "event_id": f"ev-meta-{version}",
            "correlation_id": "corr-compound",
        },
    }


def _create_trigger_state_table() -> None:
    boto3.resource("dynamodb", region_name=REGION).create_table(
        TableName=TRIGGER_STATE_TABLE,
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


class _CompoundEnv:
    """Context manager patching the worker into compound mode against moto."""

    def __init__(self, sfn_arn: str):
        import pipelines.workers.trigger.handler as h

        self._h = h
        self._patches = [
            patch.object(
                h, "_get_sfn_client", return_value=boto3.client("stepfunctions", region_name=REGION)
            ),
            patch.object(h, "_get_s3_client", return_value=boto3.client("s3", region_name=REGION)),
            patch.object(h, "STATE_MACHINE_ARN", sfn_arn),
            patch.object(h, "PIPELINE_ID", PIPELINE_ID),
            patch.object(h, "TENANT_ID", TENANT_ID),
            patch.object(h, "DATA_BUCKET", DATA_BUCKET),
            patch.object(h, "ENTRY_INSTANCE_IDS", ENTRY_INSTANCE_IDS),
            patch.object(h, "TRIGGER_INSTANCE_ID", "n_conditions"),
            patch.object(h, "MAX_CONCURRENT_EXECUTIONS", MAX_CONCURRENT),
            patch.object(h, "TRIGGER_CONDITIONS_RAW", COMPOUND_CONDITIONS),
            patch.object(h, "TRIGGER_STATE_TABLE", TRIGGER_STATE_TABLE),
            patch.object(h, "_compound_spec_cache", None),
            patch.object(h, "_trigger_state_repo", None),
            patch.dict("os.environ", {"AWS_DEFAULT_REGION": REGION, "AWS_REGION": REGION}),
        ]

    def __enter__(self):
        for p in self._patches:
            p.start()
        return self._h

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()
        return False


def _running(sfn_client, sfn_arn) -> list[dict]:
    return sfn_client.list_executions(stateMachineArn=sfn_arn, statusFilter="RUNNING")["executions"]


class TestCompoundTrigger:
    @mock_aws
    def test_proxy_then_diarization_starts_exactly_once(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        with _CompoundEnv(sfn_arn) as h:
            h._process_record(_make_sqs_record(_proxy_registered_event()))
            assert _running(sfn, sfn_arn) == []  # one condition: recorded, not started
            h._process_record(_make_sqs_record(_diarization_written_event()))
            runs = _running(sfn, sfn_arn)
            assert len(runs) == 1
            name = runs[0]["name"]
            assert name.startswith(f"{PIPELINE_ID}-{COMPOUND_ASSET[:12]}-")

            # Duplicate delivery of either fact: no second start.
            h._process_record(_make_sqs_record(_proxy_registered_event()))
            h._process_record(_make_sqs_record(_diarization_written_event()))
            assert len(_running(sfn, sfn_arn)) == 1

    @mock_aws
    def test_diarization_then_proxy_starts_the_same_execution_name(self):
        """Order independence: the generation, hence the name, is order-invariant."""
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        with _CompoundEnv(sfn_arn) as h:
            h._process_record(_make_sqs_record(_diarization_written_event()))
            h._process_record(_make_sqs_record(_proxy_registered_event()))
        runs = _running(sfn, sfn_arn)
        assert len(runs) == 1
        from domain.trigger_conditions import TriggerSpec, execution_name_for

        # Recompute the expected name from the pure state machine.
        spec = TriggerSpec.from_config("n_conditions", json.loads(COMPOUND_CONDITIONS))
        table = boto3.resource("dynamodb", region_name=REGION).Table(TRIGGER_STATE_TABLE)
        row = table.get_item(
            Key={
                "PK": f"TENANT#{TENANT_ID}#PIPE#{PIPELINE_ID}#TRIG",
                "SK": f"TS#n_conditions#{COMPOUND_ASSET}",
            }
        )["Item"]
        assert row["status"] == "started"
        assert runs[0]["name"] == execution_name_for(PIPELINE_ID, COMPOUND_ASSET, row["generation"])
        assert row["fingerprint"] == spec.fingerprint()

    @mock_aws
    def test_trigger_output_carries_the_pinned_snapshot(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        with _CompoundEnv(sfn_arn) as h:
            h._process_record(_make_sqs_record(_proxy_registered_event(version_id="ver-3")))
            h._process_record(_make_sqs_record(_diarization_written_event(version=7)))

        run = _running(sfn, sfn_arn)[0]
        s3 = boto3.client("s3", region_name=REGION)
        key = f"executions/{TENANT_ID}/{PIPELINE_ID}/{run['name']}/nodes/n_conditions/output.json"
        out = json.loads(s3.get_object(Bucket=DATA_BUCKET, Key=key)["Body"].read())
        assert out["data"]["assetId"] == COMPOUND_ASSET
        assert out["data"]["conditions"]["proxy"] == {
            "representationId": "rep-proxy",
            "versionId": "ver-3",
            "contentHash": "h-ver-3",
            "derivedFrom": "rep-src",
        }
        assert out["data"]["conditions"]["diarization"]["metaVersion"] == 7
        assert out["data"]["generation"]
        # Correlation from the domain event rides through to the SFN input.
        desc = sfn.describe_execution(executionArn=run["executionArn"])
        assert json.loads(desc["input"])["context"]["correlation_id"] == "corr-compound"

    @mock_aws
    def test_failure_after_lease_resumes_the_same_start_on_retry(self):
        """The window the immutable-claim design lost: crash after claim, before start."""
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        with _CompoundEnv(sfn_arn) as h:
            h._process_record(_make_sqs_record(_proxy_registered_event()))
            # Second delivery: becomes eligible, takes the lease, then S3 fails.
            with (
                patch.object(h, "_write_first_node_input", side_effect=RuntimeError("s3 down")),
                pytest.raises(RuntimeError),
            ):
                h._process_record(_make_sqs_record(_diarization_written_event()))
            assert _running(sfn, sfn_arn) == []

            table = boto3.resource("dynamodb", region_name=REGION).Table(TRIGGER_STATE_TABLE)
            key = {
                "PK": f"TENANT#{TENANT_ID}#PIPE#{PIPELINE_ID}#TRIG",
                "SK": f"TS#n_conditions#{COMPOUND_ASSET}",
            }
            row = table.get_item(Key=key)["Item"]
            assert row["status"] == "pending_start"  # NOT dropped, NOT started
            expected_name = row["execution_name"]

            # Redelivery while the lease is live is back-pressure, not failure...
            with pytest.raises(h.ExecutionThrottled):
                h._process_record(_make_sqs_record(_diarization_written_event()))
            # ...and once the lease expires the retry resumes the SAME start.
            table.update_item(
                Key=key,
                UpdateExpression="SET lease_expires_at = :past",
                ExpressionAttributeValues={":past": "2000-01-01T00:00:00Z"},
            )
            h._process_record(_make_sqs_record(_diarization_written_event()))

        runs = _running(sfn, sfn_arn)
        assert len(runs) == 1
        assert runs[0]["name"] == expected_name
        assert table.get_item(Key=key)["Item"]["status"] == "started"

    @mock_aws
    def test_superseded_proxy_reruns_under_a_new_generation(self):
        """Decision 4: a condition advancing re-runs the downstream pipeline."""
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        with _CompoundEnv(sfn_arn) as h:
            h._process_record(_make_sqs_record(_proxy_registered_event()))
            h._process_record(_make_sqs_record(_diarization_written_event()))
            assert len(_running(sfn, sfn_arn)) == 1
            h._process_record(
                _make_sqs_record(
                    _proxy_registered_event(
                        version_id="ver-2",
                        previous_version_id="ver-1",
                        detail_type="RepresentationSuperseded",
                    )
                )
            )
        runs = _running(sfn, sfn_arn)
        assert len(runs) == 2
        assert len({r["name"] for r in runs}) == 2

    @mock_aws
    def test_candidate_metadata_write_does_not_count(self):
        """A governed namespace writes a candidate first; only production satisfies."""
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        candidate = _diarization_written_event()
        candidate["detail"]["alias"] = "candidate"
        with _CompoundEnv(sfn_arn) as h:
            h._process_record(_make_sqs_record(_proxy_registered_event()))
            h._process_record(_make_sqs_record(candidate))
            assert _running(sfn, sfn_arn) == []
            promoted = {
                **_diarization_written_event(version=2),
                "detail-type": "MetadataAliasUpdated",
            }
            promoted["detail"] = {**promoted["detail"], "to_version": 2, "action": "promoted"}
            del promoted["detail"]["meta_version"]
            h._process_record(_make_sqs_record(promoted))
        assert len(_running(sfn, sfn_arn)) == 1


ROUTED_CONDITIONS = json.dumps(
    {
        "conditions": [
            {
                "id": "proxy",
                "kind": "representation",
                "purposes": ["proxy/viewing"],
                "componentKinds": ["video"],
            },
            {
                "id": "routing",
                "kind": "metadata",
                "namespace": "blk-content-routing",
                "where": [{"field": "editorialDomain", "op": "in", "values": ["news"]}],
            },
        ],
        "pairing": {},
    }
)


def _routing_moved_event(*, version: int) -> dict:
    return {
        "id": f"eb-routing-{version}",
        "source": "media-lake.assets",
        "detail-type": "MetadataAliasUpdated",
        "detail": {
            "tenant_id": TENANT_ID,
            "asset_id": COMPOUND_ASSET,
            "namespace": "blk-content-routing",
            "grain": "whole",
            "alias": "production",
            "to_version": version,
            "action": "promoted",
            "event_id": f"ev-routing-{version}",
            "correlation_id": "corr-compound",
        },
    }


class TestCompoundTriggerWhere:
    """``where`` on an asset-conditions metadata condition gates the start."""

    @mock_aws
    def test_scripted_routing_records_but_does_not_start_and_news_does(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        reads = {1: {"editorialDomain": "scripted"}, 2: {"editorialDomain": "news"}}
        current = {"version": 1}

        def read(tenant_id, asset_id, namespace):
            assert namespace == "blk-content-routing"
            return current["version"], reads[current["version"]]

        with _CompoundEnv(sfn_arn) as h:
            with (
                patch.object(h, "TRIGGER_CONDITIONS_RAW", ROUTED_CONDITIONS),
                patch.object(h, "_compound_spec_cache", None),
                patch.object(h, "_read_namespace_value", side_effect=read) as read_mock,
            ):
                h._process_record(_make_sqs_record(_proxy_registered_event()))
                # A representation condition never reads metadata values.
                assert read_mock.call_count == 0
                h._process_record(_make_sqs_record(_routing_moved_event(version=1)))
                assert _running(sfn, sfn_arn) == []
                table = boto3.resource("dynamodb", region_name=REGION).Table(TRIGGER_STATE_TABLE)
                row = table.get_item(
                    Key={
                        "PK": f"TENANT#{TENANT_ID}#PIPE#{PIPELINE_ID}#TRIG",
                        "SK": f"TS#n_conditions#{COMPOUND_ASSET}",
                    }
                )["Item"]
                assert row["status"] == "pending"
                assert set(row["observed"]) == {"proxy", "routing"}

                # Content Routing re-routes the asset to news: the newer, matched
                # observation re-qualifies it.
                current["version"] = 2
                h._process_record(_make_sqs_record(_routing_moved_event(version=2)))
        assert len(_running(sfn, sfn_arn)) == 1

    @mock_aws
    def test_news_routing_starts(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        with _CompoundEnv(sfn_arn) as h:
            with (
                patch.object(h, "TRIGGER_CONDITIONS_RAW", ROUTED_CONDITIONS),
                patch.object(h, "_compound_spec_cache", None),
                patch.object(
                    h, "_read_namespace_value", return_value=(1, {"editorialDomain": "news"})
                ),
            ):
                h._process_record(_make_sqs_record(_routing_moved_event(version=1)))
                h._process_record(_make_sqs_record(_proxy_registered_event()))
        assert len(_running(sfn, sfn_arn)) == 1


class TestCompoundTriggerReconcile:
    """The reconciler's re-drive lands on the worker as TriggerReconcileRequested."""

    @mock_aws
    def test_redrive_starts_an_eligible_row_under_its_own_name(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        with _CompoundEnv(sfn_arn) as h:
            # Both facts recorded, but pretend the start never happened: leave the
            # row ELIGIBLE by making StartExecution fail on the second delivery.
            h._process_record(_make_sqs_record(_proxy_registered_event()))
            with (
                patch.object(h, "_start_execution", side_effect=RuntimeError("sfn down")),
                pytest.raises(RuntimeError),
            ):
                h._process_record(_make_sqs_record(_diarization_written_event()))
            table = boto3.resource("dynamodb", region_name=REGION).Table(TRIGGER_STATE_TABLE)
            key = {
                "PK": f"TENANT#{TENANT_ID}#PIPE#{PIPELINE_ID}#TRIG",
                "SK": f"TS#n_conditions#{COMPOUND_ASSET}",
            }
            row = table.get_item(Key=key)["Item"]
            assert row["status"] == "pending_start"
            table.update_item(
                Key=key,
                UpdateExpression="SET lease_expires_at = :past",
                ExpressionAttributeValues={":past": "2000-01-01T00:00:00Z"},
            )

            redrive = {
                "source": "media-lake.pipelines",
                "detail-type": "TriggerReconcileRequested",
                "detail": {
                    "tenant_id": TENANT_ID,
                    "pipeline_id": PIPELINE_ID,
                    "asset_id": COMPOUND_ASSET,
                    "execution_name": row["execution_name"],
                    "envelope": build_envelope(
                        origin=OriginKind.SERVICE_EVENT,
                        subject_asset_ids=[COMPOUND_ASSET],
                        triggered_by="trigger-reconciler",
                    ),
                },
            }
            h._process_record(_make_sqs_record(redrive))

        runs = _running(sfn, sfn_arn)
        assert len(runs) == 1
        assert runs[0]["name"] == row["execution_name"]
        assert table.get_item(Key=key)["Item"]["status"] == "started"

    @mock_aws
    def test_redrive_on_a_started_row_is_a_no_op(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()

        with _CompoundEnv(sfn_arn) as h:
            h._process_record(_make_sqs_record(_proxy_registered_event()))
            h._process_record(_make_sqs_record(_diarization_written_event()))
            redrive = {
                "source": "media-lake.pipelines",
                "detail-type": "TriggerReconcileRequested",
                "detail": {
                    "tenant_id": TENANT_ID,
                    "pipeline_id": PIPELINE_ID,
                    "asset_id": COMPOUND_ASSET,
                    "envelope": build_envelope(
                        origin=OriginKind.SERVICE_EVENT, subject_asset_ids=[COMPOUND_ASSET]
                    ),
                },
            }
            h._process_record(_make_sqs_record(redrive))
        assert len(_running(sfn, sfn_arn)) == 1


# ---------------------------------------------------------------------------
# Compound trigger: explicit starts (Re-run, run group, manual trigger)
# ---------------------------------------------------------------------------

RUN_GROUPS_TABLE = "mlake-test-pipelines-rg"
RUN_GROUP_ID = "rg-compound-01"
#: The canonical ref key of the whole-asset subject the group runs on.
COMPOUND_SUBJECT_KEY = f"ASSET#{COMPOUND_ASSET}"
RUN_GROUP_EXECUTION = f"rg-{RUN_GROUP_ID[:12]}-{COMPOUND_ASSET[:20]}-0"
STATE_KEY = {
    "PK": f"TENANT#{TENANT_ID}",
    "SK": f"TS#{PIPELINE_ID}#n_conditions#{COMPOUND_ASSET}",
}


def _create_run_group(asset_status: str = "pending") -> None:
    ddb = boto3.resource("dynamodb", region_name=REGION)
    ddb.create_table(
        TableName=RUN_GROUPS_TABLE,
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
    # Row-partitioned manifest: a ``ready`` header plus one row per
    # subject, keyed by the subject's canonical ref key — the worker transitions the row.
    table = ddb.Table(RUN_GROUPS_TABLE)
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"RUNGROUP#{RUN_GROUP_ID}",
            "manifest_state": "ready",
        }
    )
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"RUNGROUP#{RUN_GROUP_ID}#SUBJECT#{COMPOUND_SUBJECT_KEY}",
            "subject_key": COMPOUND_SUBJECT_KEY,
            "status": asset_status,
        }
    )


def _run_group_asset() -> dict:
    item = (
        boto3.resource("dynamodb", region_name=REGION)
        .Table(RUN_GROUPS_TABLE)
        .get_item(
            Key={
                "PK": f"TENANT#{TENANT_ID}",
                "SK": f"RUNGROUP#{RUN_GROUP_ID}#SUBJECT#{COMPOUND_SUBJECT_KEY}",
            }
        )["Item"]
    )
    # The start state only — the row's identity attributes are not what is asserted.
    return {k: v for k, v in item.items() if k in ("status", "execution_id", "error_class")}


def _requested_start(*, execution_name: str, run_group_id: str = "") -> dict:
    """A ``PipelineTriggerRequested`` start, as the run-group and trigger routes enqueue it."""
    detail = {
        "tenant_id": TENANT_ID,
        "pipeline_id": PIPELINE_ID,
        "asset_id": COMPOUND_ASSET,
        "execution_name": execution_name,
        "envelope": build_envelope(
            origin=OriginKind.RUN_GROUP if run_group_id else OriginKind.MANUAL,
            subject_asset_ids=[COMPOUND_ASSET],
            triggered_by="user-1",
        ),
    }
    if run_group_id:
        # As ``build_trigger_envelope`` sends it: the group and the subject's ref key.
        detail["run_group_id"] = run_group_id
        detail["subject_key"] = COMPOUND_SUBJECT_KEY
    return {
        "source": "media-lake.pipelines",
        "detail-type": "PipelineTriggerRequested",
        "detail": detail,
    }


class _AssetApi:
    """The platform API reads an explicit start makes, faked by URL."""

    def __init__(
        self,
        *,
        active_version: int | None = 5,
        fail: Exception | None = None,
        rep_id: str = "rep-proxy-now",
    ):
        self.active_version = active_version
        self.fail = fail
        self.rep_id = rep_id
        self.calls: list[str] = []

    def __call__(self, url: str, *, tenant_id: str) -> dict:
        assert tenant_id == TENANT_ID
        self.calls.append(url)
        if self.fail is not None:
            raise self.fail
        if url.endswith(f"/assets/{COMPOUND_ASSET}/metadata"):
            return {
                "data": {
                    "namespaces": [
                        {"namespace": "speech.diarization", "activeVersion": self.active_version}
                    ],
                    "metadata": {},
                }
            }
        assert url.endswith(f"/assets/{COMPOUND_ASSET}?include=representations"), url
        return {
            "data": {
                "assetId": COMPOUND_ASSET,
                "representations": [
                    {
                        "representationId": self.rep_id,
                        "versionId": "ver-2",
                        "purposes": ["proxy/viewing"],
                        "components": [{"componentId": "c1", "kind": "video"}],
                        "derivedFrom": {"representationId": "rep-src"},
                    }
                ],
            }
        }


class _ExplicitEnv(_CompoundEnv):
    """Compound mode plus a run-group table and a faked platform API."""

    def __init__(self, sfn_arn: str, api: _AssetApi):
        from shared_utilities import service_urls

        super().__init__(sfn_arn)
        #: ``(execution id, user id)`` of every start a person asked for, in order. This
        #: environment has no executions table, and the worker refuses to start such a
        #: run without recording its starter first, so the write is captured here.
        self.starters: list[tuple[str, str]] = []
        self._patches += [
            patch.object(
                self._h,
                "_record_run_starter",
                side_effect=lambda _t, execution_id, _p, user_id: self.starters.append(
                    (execution_id, user_id)
                ),
            ),
            patch.object(self._h, "RUN_GROUPS_TABLE", RUN_GROUPS_TABLE),
            patch.object(self._h, "_signed_get_json", side_effect=api),
            patch.dict("os.environ", {"PLATFORM_API_BASE_URL": "https://api.example/v1"}),
            patch.object(service_urls, "_resolved_base_url", ""),
        ]


def _trigger_output(execution_name: str) -> dict:
    key = f"executions/{TENANT_ID}/{PIPELINE_ID}/{execution_name}/nodes/n_conditions/output.json"
    body = boto3.client("s3", region_name=REGION).get_object(Bucket=DATA_BUCKET, Key=key)
    return json.loads(body["Body"].read())["data"]


def _state_row() -> dict | None:
    table = boto3.resource("dynamodb", region_name=REGION).Table(TRIGGER_STATE_TABLE)
    return table.get_item(Key=STATE_KEY).get("Item")


class TestCompoundTriggerUnpinnedRecordedVersion:
    """A row recorded before representations had version ids holds ``versionId: ""``.
    An event start from it used to hand the pipeline a representation id with no
    version, which the pinning node refuses; it now reads the version once."""

    @mock_aws
    def test_event_start_pins_the_version_the_asset_reads_and_records_it(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        api = _AssetApi(rep_id="rep-proxy")

        with _ExplicitEnv(sfn_arn, api) as h:
            h._process_record(_make_sqs_record(_proxy_registered_event(version_id="")))
            assert api.calls == []  # recording one fact reads nothing
            h._process_record(_make_sqs_record(_diarization_written_event(version=3)))

        runs = _running(sfn, sfn_arn)
        assert len(runs) == 1
        out = _trigger_output(runs[0]["name"])
        assert out["conditions"]["proxy"]["representationId"] == "rep-proxy"
        assert out["conditions"]["proxy"]["versionId"] == "ver-2"
        assert out["conditions"]["diarization"]["metaVersion"] == 3
        assert [c for c in api.calls if c.endswith("?include=representations")] == [
            f"https://api.example/v1/assets/{COMPOUND_ASSET}?include=representations"
        ]

    @mock_aws
    def test_pinned_rows_read_nothing(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        api = _AssetApi(rep_id="rep-proxy")

        with _ExplicitEnv(sfn_arn, api) as h:
            h._process_record(_make_sqs_record(_proxy_registered_event(version_id="ver-1")))
            h._process_record(_make_sqs_record(_diarization_written_event()))

        runs = _running(sfn, sfn_arn)
        assert len(runs) == 1
        assert _trigger_output(runs[0]["name"])["conditions"]["proxy"]["versionId"] == "ver-1"
        assert not [c for c in api.calls if c.endswith("?include=representations")]


class TestCompoundTriggerExplicitStarts:
    """A start a person or the API asked for used to start nothing on a compound
    pipeline: a run-group or manual start matched none of the conditions and was
    recorded as "pending", and a Re-run's replayed event was a duplicate of an
    already-started fact. They are now decided from the asset's state."""

    @mock_aws
    def test_run_group_start_is_decided_on_the_assets_current_state(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        _create_run_group()
        api = _AssetApi()

        with _ExplicitEnv(sfn_arn, api) as h:
            h._process_record(
                _make_sqs_record(
                    _requested_start(execution_name=RUN_GROUP_EXECUTION, run_group_id=RUN_GROUP_ID)
                )
            )

        runs = _running(sfn, sfn_arn)
        assert [r["name"] for r in runs] == [RUN_GROUP_EXECUTION]
        assert _run_group_asset() == {"status": "started", "execution_id": RUN_GROUP_EXECUTION}
        out = _trigger_output(RUN_GROUP_EXECUTION)
        assert out["assetId"] == COMPOUND_ASSET
        assert out["conditions"]["proxy"]["representationId"] == "rep-proxy-now"
        assert out["conditions"]["proxy"]["versionId"] == "ver-2"
        assert out["conditions"]["proxy"]["versionId"] == "ver-2"
        assert out["conditions"]["diarization"]["metaVersion"] == 5
        assert out["generation"]
        # The automatic path's row is not touched: no lease, no started generation.
        assert _state_row() is None

    @mock_aws
    def test_unmet_conditions_record_failed_start_instead_of_pending_forever(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        _create_run_group()

        with _ExplicitEnv(sfn_arn, _AssetApi(active_version=None)) as h:
            h._process_record(
                _make_sqs_record(
                    _requested_start(execution_name=RUN_GROUP_EXECUTION, run_group_id=RUN_GROUP_ID)
                )
            )

        assert _running(sfn, sfn_arn) == []
        assert _run_group_asset() == {
            "status": "failed_start",
            "error_class": "ConditionsNotSatisfied",
        }

    @mock_aws
    def test_an_unreadable_asset_is_retried_and_the_asset_stays_pending(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        _create_run_group()

        import pipelines.workers.trigger.handler as worker

        api = _AssetApi(fail=worker.SignedGetError("https://api.example/v1/assets/x", 503))
        with _ExplicitEnv(sfn_arn, api) as h, pytest.raises(h.ConditionsReadPending) as raised:
            h._process_record(
                _make_sqs_record(
                    _requested_start(execution_name=RUN_GROUP_EXECUTION, run_group_id=RUN_GROUP_ID)
                )
            )
        # Back-pressure, not failure: the handler re-queues it with backoff.
        assert isinstance(raised.value, worker.ExecutionThrottled)
        assert _running(sfn, sfn_arn) == []
        assert _run_group_asset() == {"status": "pending"}

    @mock_aws
    def test_a_gone_asset_is_refused_rather_than_retried(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        _create_run_group()

        import pipelines.workers.trigger.handler as worker

        api = _AssetApi(fail=worker.SignedGetError("https://api.example/v1/assets/x", 404))
        with _ExplicitEnv(sfn_arn, api) as h:
            h._process_record(
                _make_sqs_record(
                    _requested_start(execution_name=RUN_GROUP_EXECUTION, run_group_id=RUN_GROUP_ID)
                )
            )
        assert _running(sfn, sfn_arn) == []
        assert _run_group_asset()["status"] == "failed_start"

    @mock_aws
    def test_a_duplicate_run_group_delivery_is_dropped_before_any_read(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        _create_run_group(asset_status="started")
        api = _AssetApi()

        with _ExplicitEnv(sfn_arn, api) as h:
            h._process_record(
                _make_sqs_record(
                    _requested_start(execution_name=RUN_GROUP_EXECUTION, run_group_id=RUN_GROUP_ID)
                )
            )
        assert api.calls == []
        assert _running(sfn, sfn_arn) == []

    @mock_aws
    def test_manual_trigger_starts_under_its_pre_minted_name(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        _create_run_group()  # the table exists; a manual start has no group

        with _ExplicitEnv(sfn_arn, _AssetApi()) as h:
            h._process_record(_make_sqs_record(_requested_start(execution_name="manual-0001")))
        assert [r["name"] for r in _running(sfn, sfn_arn)] == ["manual-0001"]

    @mock_aws
    def test_rerun_replays_the_snapshot_the_original_started_on(self):
        from types import SimpleNamespace

        import infra.trigger_enqueue as trigger_enqueue

        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        _create_run_group()
        # A Re-run must not re-decide the facts: the asset reads would fail it.
        api = _AssetApi(fail=AssertionError("a Re-run with a snapshot reads no asset state"))

        env = _ExplicitEnv(sfn_arn, api)
        with (
            env as h,
            patch.object(trigger_enqueue, "_s3_client", None),
        ):
            h._process_record(_make_sqs_record(_proxy_registered_event(version_id="ver-3")))
            h._process_record(_make_sqs_record(_diarization_written_event(version=7)))
            original = _running(sfn, sfn_arn)[0]["name"]
            # Asset events started that run: nobody is named as its starter.
            assert env.starters == []
            started_row = _state_row()

            # Exactly what POST .../retry enqueues: the original event replayed from
            # trigger/payload.json with the Re-run directives overlaid.
            execution = SimpleNamespace(
                trigger_input_uri=f"s3://{DATA_BUCKET}/executions/{TENANT_ID}/{PIPELINE_ID}/"
                f"{original}/trigger/payload.json",
                input_assets=[{"assetId": COMPOUND_ASSET}],
                trigger_input=None,
            )
            event, unresolved = trigger_enqueue.build_rerun_trigger_event(
                tenant_id=TENANT_ID,
                pipeline_id=PIPELINE_ID,
                execution=execution,
                directives={
                    "execution_name": "rerun-0001",
                    "re_driven_from": original,
                    "triggered_by": "user-1",
                },
            )
            assert unresolved is False
            assert event["source"] == "media-lake.assets"  # the replayed constituent event
            # The automatic starts above pin lane versions: one
            # alias-map read each, and nothing else.
            before_rerun = list(api.calls)
            assert before_rerun and all(url.endswith("/segments") for url in before_rerun)
            h._process_record(_make_sqs_record(event))

        assert sorted(r["name"] for r in _running(sfn, sfn_arn)) == sorted([original, "rerun-0001"])
        replayed, first = _trigger_output("rerun-0001"), _trigger_output(original)
        assert replayed["conditions"] == first["conditions"]
        assert replayed["generation"] == first["generation"]
        assert replayed["conditions"]["proxy"]["versionId"] == "ver-3"
        # The Re-run itself reads nothing: not the conditions, not the lane alias map.
        assert api.calls == before_rerun
        # The row still records the original start, unchanged.
        assert _state_row() == started_row
        # The person who asked for the Re-run is its starter, though the replayed event
        # is an assets event: its collections nodes act as them.
        assert env.starters == [("rerun-0001", "user-1")]

    @mock_aws
    def test_rerun_of_a_run_with_no_snapshot_is_decided_on_current_state(self):
        sfn = boto3.client("stepfunctions", region_name=REGION)
        sfn_arn = _create_state_machine(sfn, SFN_NAME)
        _create_data_bucket()
        _create_trigger_state_table()
        _create_run_group()
        api = _AssetApi()

        event = _requested_start(execution_name="rerun-0002")
        event["detail"]["re_driven_from"] = "an-execution-that-wrote-no-snapshot"
        with _ExplicitEnv(sfn_arn, api) as h:
            h._process_record(_make_sqs_record(event))

        assert [r["name"] for r in _running(sfn, sfn_arn)] == ["rerun-0002"]
        assert _trigger_output("rerun-0002")["conditions"]["proxy"]["representationId"] == (
            "rep-proxy-now"
        )
        assert len(api.calls) == 2
