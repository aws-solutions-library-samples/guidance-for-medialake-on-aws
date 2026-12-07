"""Platform-side pipeline state reads, sweeps and erasure."""

from __future__ import annotations

import time

import boto3
from domain import state_keys as k
from infra.pipeline_state_repository import PipelineStateRepository
from moto import mock_aws

REGION = "us-east-1"
TABLE = "mlake-dev-pipeline-trigger-state"
BUCKET = "mlake-dev-pipeline-data"
T, P = "t-1", "pipe-1"


def _setup():
    ddb = boto3.resource("dynamodb", region_name=REGION)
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
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket=BUCKET)
    repo = PipelineStateRepository(TABLE, bucket=BUCKET, dynamodb_resource=ddb, s3_client=s3)
    return ddb.Table(TABLE), s3, repo


def _put(table, *, partitions: int, group: str, name: str, ns: str = "e1", ttl: int | None = None):
    gk = k.encode_group(group)
    key = k.state_key(
        tenant_id=T, pipeline_id=P, partitions=partitions, scope="pipeline", ns=ns, gk=gk, name=name
    )
    table.put_item(
        Item={
            **key,
            "type": "PIPELINE_STATE",
            "tenant_id": T,
            "pipeline_id": P,
            "gk": gk,
            "group": group,
            "name": name,
            "revision": 1,
            "updated_at": "2026-11-19T10:00:00Z",
            "ttl": ttl if ttl is not None else int(time.time()) + 3600,
            "doc": "{}",
        }
    )


@mock_aws
def test_group_listing_counts_groups_and_never_splits_one():
    table, _s3, repo = _setup()
    groups = [f"g{i:02d}" for i in range(7)]
    for g in groups:
        for name in ("a", "b", "c"):
            _put(table, partitions=4, group=g, name=name)
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        page, cursor = repo.list_groups(
            T, P, partitions=4, scope="pipeline", ns="e1", limit=2, cursor=cursor
        )
        pages += 1
        assert len(page) <= 2
        for summary in page:
            assert summary.documents == 3  # a group is never split across pages
        seen.extend(s.gk for s in page)
        if cursor is None:
            break
    assert sorted(seen) == groups
    assert len(seen) == len(set(seen))
    assert pages >= 4


@mock_aws
def test_expired_rows_read_as_absent():
    table, _s3, repo = _setup()
    _put(table, partitions=1, group="g", name="old", ttl=1)
    assert (
        repo.get_document(T, P, partitions=1, scope="pipeline", ns="e1", gk="g", name="old") is None
    )
    page, _ = repo.list_groups(T, P, partitions=1, scope="pipeline", ns="e1")
    assert page == []


@mock_aws
def test_erase_pipeline_deletes_every_shard_trigger_rows_and_the_prefix():
    table, s3, repo = _setup()
    for shard_count in (1, 16):  # an earlier epoch used a different shard count
        _put(table, partitions=shard_count, group="01a1d51f5cab_9b7c045a44bd", name="hour")
    table.put_item(Item={"PK": k.trigger_pk(T, P), "SK": "TS#n#a", "tenant_id": T})
    table.put_item(Item={"PK": k.trigger_pk(T, "other"), "SK": "TS#n#a", "tenant_id": T})
    s3.put_object(Bucket=BUCKET, Key=f"{k.overflow_prefix(T, P)}pipeline/ab/1-n.json", Body=b"{}")
    s3.put_object(Bucket=BUCKET, Key=f"{k.overflow_prefix(T, 'other')}x.json", Body=b"{}")

    result = repo.erase_pipeline(T, P)

    assert result.complete
    remaining = table.scan()["Items"]
    assert [i["PK"] for i in remaining] == [k.trigger_pk(T, "other")]
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    assert keys == [f"{k.overflow_prefix(T, 'other')}x.json"]


@mock_aws
def test_namespace_sweep_keeps_the_current_epoch():
    table, _s3, repo = _setup()
    _put(table, partitions=8, group="g", name="hour", ns="e1")
    _put(table, partitions=8, group="g", name="hour", ns="e2")
    result = repo.sweep_namespace(T, P, "e1", deadline=time.monotonic() + 60)
    assert result.complete and result.rows == 1
    assert [i["SK"] for i in table.scan()["Items"]] == [k.pipeline_sk("e2", "g", "hour")]


@mock_aws
def test_sweep_stops_at_its_deadline():
    table, _s3, repo = _setup()
    _put(table, partitions=1, group="g", name="hour", ns="e1")
    result = repo.sweep_namespace(T, P, "e1", deadline=time.monotonic() - 1)
    assert not result.complete


@mock_aws
def test_erase_tenant_includes_deleted_pipelines_and_a_leftover_pass():
    table, _s3, repo = _setup()
    _put(table, partitions=1, group="g", name="hour")
    # A row of a pipeline id the caller does not know about: the leftover scan finds it.
    table.put_item(Item={"PK": k.state_pk(T, "ghost", 0), "SK": "PS#e1#G#g#N#x", "tenant_id": T})
    table.put_item(Item={"PK": k.state_pk("t-2", P, 0), "SK": "PS#e1#G#g#N#x", "tenant_id": "t-2"})
    result = repo.erase_tenant(T, {P})
    assert result.complete
    assert [i["tenant_id"] for i in table.scan()["Items"]] == ["t-2"]
