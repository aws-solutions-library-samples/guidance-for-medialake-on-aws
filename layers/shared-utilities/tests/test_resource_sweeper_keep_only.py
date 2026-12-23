"""Keep-only runtime resource types: recorded and listed, never deleted by any sweep.

The first one is ``s3_bucket``: a connector's landing bucket, kept when the connector is
deleted because its objects are the customer's assets' bytes.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws
from shared_utilities.resource_sweeper import (
    ResourceDeleter,
    ResourceProbe,
    sweep_items,
    sweep_tables,
)
from shared_utilities.runtime_registry import (
    KEEP_ONLY_TYPES,
    ResourceType,
    RuntimeResourceRegistry,
    is_keep_only,
)

BUCKET = "ml-dev-connector-abc12345-x1234567"


def _create_table(name: str = "svc-table"):
    return boto3.resource("dynamodb", region_name="us-east-1").create_table(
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


def test_the_bucket_type_exists_and_is_the_only_keep_only_type():
    assert ResourceType.S3_BUCKET.value == "s3_bucket"
    assert {ResourceType.S3_BUCKET} == KEEP_ONLY_TYPES


def test_keep_only_is_a_question_about_the_type_not_the_name():
    assert is_keep_only("s3_bucket") is True
    assert is_keep_only(ResourceType.S3_BUCKET) is True
    assert is_keep_only("lambda") is False
    assert is_keep_only("no_such_type") is False


def test_the_deleter_refuses_a_keep_only_row_and_calls_no_client():
    s3 = MagicMock()
    deleter = ResourceDeleter(region="us-east-1", clients={"s3": s3})
    with pytest.raises(ValueError, match="keep-only"):
        deleter.delete({"resource_type": "s3_bucket", "physical_id": BUCKET})
    assert s3.method_calls == []


def test_a_sweep_lists_the_bucket_as_kept_and_never_calls_the_deleter():
    deleter = MagicMock()
    item = {
        "PK": "TENANT#t-1",
        "SK": f"RESOURCE#connectors#s3_bucket#{BUCKET}",
        "resource_type": "s3_bucket",
        "physical_id": BUCKET,
    }
    result = sweep_items([item], deleter=deleter)
    deleter.delete.assert_not_called()
    assert result.kept == [{"resource_type": "s3_bucket", "physical_id": BUCKET}]
    assert result.deleted_count == 0
    assert result.failed_count == 0
    assert result.status == "success"
    assert result.to_dict()["kept"] == result.kept


def test_a_sweep_of_the_table_keeps_the_bucket_and_its_row_and_deletes_the_rest():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        s3.put_object(Bucket=BUCKET, Key="copy.mxf", Body=b"customer bytes")
        sqs = boto3.client("sqs", region_name="us-east-1")
        sqs.create_queue(QueueName="ml-dev-connector-abc12345-ingestion")
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table)
        registry.register(
            tenant_id="t-1",
            service="connectors",
            resource_type=ResourceType.S3_BUCKET,
            physical_id=BUCKET,
            parent_entity_id="abc12345",
        )
        registry.register(
            tenant_id="t-1",
            service="connectors",
            resource_type=ResourceType.SQS_QUEUE,
            physical_id="ml-dev-connector-abc12345-ingestion",
        )
        result = sweep_tables(["svc-table"], region="us-east-1", dynamodb_resource=None)
        assert [k["physical_id"] for k in result.kept] == [BUCKET]
        assert [d["physical_id"] for d in result.deleted] == ["ml-dev-connector-abc12345-ingestion"]
        # The bucket and its object are still there, and so is the row that lists it.
        assert s3.list_objects_v2(Bucket=BUCKET)["KeyCount"] == 1
        rows = {i["physical_id"] for i in table.scan()["Items"]}
        assert rows == {BUCKET}


def test_the_bucket_is_never_deleted_whatever_the_state_of_the_row():
    """Even a row flagged absent before, or carrying extra, is only ever listed."""
    s3 = MagicMock()
    deleter = ResourceDeleter(region="us-east-1", clients={"s3": s3})
    item = {
        "resource_type": "s3_bucket",
        "physical_id": BUCKET,
        "sweep_status": "absent_unverified",
        "extra": {"force": True},
    }
    result = sweep_items([item], deleter=deleter)
    assert result.kept and not result.deleted and not result.already_absent
    assert s3.method_calls == []


def test_the_probe_only_reads_a_kept_bucket():
    s3 = MagicMock()
    probe = ResourceProbe(region="us-east-1", clients={"s3": s3})
    assert probe.probe({"resource_type": "s3_bucket", "physical_id": BUCKET}) == "exists"
    s3.head_bucket.assert_called_once_with(Bucket=BUCKET)
    assert [c[0] for c in s3.method_calls] == ["head_bucket"]
