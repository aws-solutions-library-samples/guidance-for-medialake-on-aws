"""Tenant erasure of the pipeline state store (spec pipeline-state-live-entities).

The worker reads every pipeline id the tenant ever had from the pipelines table
(live rows and the tombstone a deleted pipeline leaves), erases their trigger and
state rows and overflow objects, runs the tenant-filtered leftover pass, and only
then acks ``TenantDataErased`` with domain ``pipeline-state``.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from boto3.dynamodb.conditions import Attr
from domain import state_keys as k
from infra.pipeline_state_repository import PipelineStateRepository, SweepResult
from moto import mock_aws

from pipelines.workers.pipeline_state_erasure import handler as worker

REGION = "us-east-1"
STATE_TABLE = "ml-dev-pipeline-trigger-state"
PIPELINES_TABLE = "ml-dev-pipelines"
BUCKET = "ml-dev-runtime-data"
TENANT, OTHER = "tnt_gone", "tnt_stays"


def _table(ddb, name):
    ddb.create_table(
        TableName=name,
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
    return ddb.Table(name)


def _state_row(table, tenant, pipeline, *, group="01a1d51f5cab_9b7c045a44bd", partitions=8):
    gk = k.encode_group(group)
    key = k.state_key(
        tenant_id=tenant,
        pipeline_id=pipeline,
        partitions=partitions,
        scope="pipeline",
        ns="e1",
        gk=gk,
        name="hour",
    )
    table.put_item(
        Item={
            **key,
            "type": "PIPELINE_STATE",
            "tenant_id": tenant,
            "pipeline_id": pipeline,
            "revision": 1,
            "ttl": int(time.time()) + 3600,
            "doc": "{}",
        }
    )


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        state = _table(ddb, STATE_TABLE)
        pipelines = _table(ddb, PIPELINES_TABLE)
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET)
        repo = PipelineStateRepository(
            STATE_TABLE, bucket=BUCKET, dynamodb_resource=ddb, s3_client=s3
        )
        published: list = []
        monkeypatch.setattr(worker, "_pipelines_table", pipelines)
        monkeypatch.setattr(worker, "_state_repo", repo)
        monkeypatch.setattr(worker, "publish_event", lambda e: published.append(e) or "evt-1")
        yield SimpleNamespace(state=state, pipelines=pipelines, s3=s3, published=published)


def _ctx():
    ctx = MagicMock()
    ctx.function_name = "ml-dev-pipeline-state-erasure"
    ctx.memory_limit_in_mb = 512
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:x"
    ctx.aws_request_id = "req-1"
    ctx.get_remaining_time_in_millis.return_value = 300_000
    return ctx


def _event(tenant):
    return {
        "source": "media-lake.tenants",
        "detail-type": "TenantDeletionRequested",
        "detail": {"tenant_id": tenant, "erasure_contract_version": "1"},
    }


def test_erases_a_tenant_with_a_deleted_pipeline_and_leaves_nothing(env):
    # One live pipeline, one deleted pipeline known only by its tombstone.
    env.pipelines.put_item(
        Item={"PK": f"TENANT#{TENANT}", "SK": "PIPELINE#live-1", "type": "PIPELINE"}
    )
    env.pipelines.put_item(Item={"PK": f"TENANT#{TENANT}", "SK": "PIPELINE#live-1#VERSION#1"})
    env.pipelines.put_item(
        Item={"PK": f"TENANT#{TENANT}", "SK": "TOMBSTONE#pipeline#gone-1", "type": "TOMBSTONE"}
    )
    for pipeline in ("live-1", "gone-1"):
        _state_row(env.state, TENANT, pipeline)
        env.state.put_item(
            Item={"PK": k.trigger_pk(TENANT, pipeline), "SK": "TS#n#a", "tenant_id": TENANT}
        )
        env.s3.put_object(
            Bucket=BUCKET, Key=f"{k.overflow_prefix(TENANT, pipeline)}pipeline/x.json", Body=b"{}"
        )
    # Another tenant's rows and objects are untouched.
    _state_row(env.state, OTHER, "live-1")
    env.s3.put_object(Bucket=BUCKET, Key=f"{k.overflow_prefix(OTHER, 'live-1')}x.json", Body=b"{}")

    out = worker.handler(_event(TENANT), _ctx())

    assert out["erased"] is True
    # The completeness check of a tenant-filtered scan returns nothing.
    left = env.state.scan(FilterExpression=Attr("tenant_id").eq(TENANT))["Items"]
    assert left == []
    assert [i["tenant_id"] for i in env.state.scan()["Items"]] == [OTHER]
    keys = [o["Key"] for o in env.s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    assert keys == [f"{k.overflow_prefix(OTHER, 'live-1')}x.json"]
    # The pipelines table is read, never erased, on this path.
    assert len(env.pipelines.scan()["Items"]) == 3

    assert len(env.published) == 1
    ack = env.published[0]
    assert ack.detail_type == "TenantDataErased"
    assert ack.domain == "pipeline-state"
    assert ack.tenant_id == TENANT
    assert ack.pipelines_erased == 2


def test_pipeline_ids_include_tombstones_and_name_history():
    table = MagicMock()
    table.query.side_effect = [
        {
            "Items": [
                {"SK": "PIPELINE#a"},
                {"SK": "PIPELINE#a#DRAFT#d1"},
                {"SK": "DLQ#m-1"},
            ],
            "LastEvaluatedKey": {"PK": "x", "SK": "y"},
        },
        {"Items": [{"SK": "TOMBSTONE#pipeline#b"}, {"SK": "NAMEREV#pipeline#c#000001"}]},
    ]
    assert worker.tenant_pipeline_ids(table, TENANT) == {"a", "b", "c"}
    assert table.query.call_count == 2


def test_incomplete_erasure_raises_and_does_not_ack(env, monkeypatch):
    repo = MagicMock()
    repo.erase_tenant.return_value = SweepResult(complete=False, errors=["throttled"])
    monkeypatch.setattr(worker, "_state_repo", repo)
    with pytest.raises(worker.PipelineStateErasureIncomplete):
        worker.handler(_event(TENANT), _ctx())
    assert env.published == []


@pytest.mark.parametrize("tenant", ["", "default"])
def test_missing_or_default_tenant_is_never_erased(env, monkeypatch, tenant):
    repo = MagicMock()
    monkeypatch.setattr(worker, "_state_repo", repo)
    out = worker.handler(_event(tenant), _ctx())
    assert out["erased"] is False
    repo.erase_tenant.assert_not_called()
    assert env.published == []
