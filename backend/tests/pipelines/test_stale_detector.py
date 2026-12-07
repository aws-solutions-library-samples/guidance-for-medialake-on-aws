"""Unit tests for the stale provisioning detector worker.

Covers the three paths that matter:

1. Records older than the threshold are marked ``FAILED`` with a
   ``PIPE_TIMEOUT`` ``deployment_error``.
2. Records younger than the threshold are left alone.
3. Records missing ``updated_at`` are skipped (we never mark them stale
   without a timestamp to prove staleness).

Uses moto's DynamoDB mock so we exercise the real boto3 call path.

"""

from __future__ import annotations

import importlib
import json
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

TABLE_NAME = "mlake-dev-pipelines"


def _lambda_context() -> SimpleNamespace:
    """Minimal Lambda context for Powertools' logger decorator.

    Powertools reads ``function_name``, ``memory_limit_in_mb``,
    ``invoked_function_arn``, and ``aws_request_id`` from the context.
    """
    return SimpleNamespace(
        function_name="stale-detector-test",
        memory_limit_in_mb=256,
        invoked_function_arn=("arn:aws:lambda:us-east-1:123456789012:function:stale-detector-test"),
        aws_request_id="test-request-id",
        get_remaining_time_in_millis=lambda: 30000,
    )


@pytest.fixture
def pipelines_table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName=TABLE_NAME,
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
        table.wait_until_exists()
        yield table


@pytest.fixture
def handler_module(pipelines_table):
    # Ensure the env var the handler reads is set before (re)loading.
    os.environ["PIPELINES_TABLE"] = TABLE_NAME
    os.environ["STALE_THRESHOLD_MINUTES"] = "20"
    import pipelines.workers.stale_detector.handler as handler_module

    importlib.reload(handler_module)
    return handler_module


def _put_pipeline(
    table,
    *,
    tenant_id: str,
    pipeline_id: str,
    status: str,
    updated_at_offset_seconds: int,
    epoch_timestamp: bool = False,
) -> None:
    """Seed a pipeline row with ``updated_at`` in the shape production writes.

    ISO-8601 by default, because that is what ``PipelineRepository`` writes
    (``utc_iso()``). These tests used to seed a stringified epoch instead —
    matching the detector's parser rather than the producer — so they passed
    against a detector that skipped every real record.
    """
    when = datetime.now(UTC) + timedelta(seconds=updated_at_offset_seconds)
    stamp = (
        str(int(when.timestamp())) if epoch_timestamp else when.isoformat().replace("+00:00", "Z")
    )
    table.put_item(
        Item={
            "PK": f"TENANT#{tenant_id}",
            "SK": f"PIPELINE#{pipeline_id}",
            "status": status,
            "updated_at": stamp,
            "pipeline_id": pipeline_id,
            "tenant_id": tenant_id,
        }
    )


def test_marks_stale_provisioning_record_failed(pipelines_table, handler_module):
    # updated 21 minutes ago → past 20-minute threshold
    _put_pipeline(
        pipelines_table,
        tenant_id="t1",
        pipeline_id="p-stale",
        status="provisioning",
        updated_at_offset_seconds=-21 * 60,
    )

    result = handler_module.handler({}, _lambda_context())
    assert result["scanned"] == 1
    assert result["marked_failed"] == 1

    item = pipelines_table.get_item(Key={"PK": "TENANT#t1", "SK": "PIPELINE#p-stale"})["Item"]
    assert item["status"] == "failed"
    error = json.loads(item["deployment_error"])
    assert error["code"] == "PIPE_TIMEOUT"
    assert error["stage"] == "provisioning"
    assert "20" in error["message"]


def test_leaves_recent_provisioning_record_alone(pipelines_table, handler_module):
    _put_pipeline(
        pipelines_table,
        tenant_id="t1",
        pipeline_id="p-fresh",
        status="provisioning",
        updated_at_offset_seconds=-5 * 60,
    )

    result = handler_module.handler({}, _lambda_context())
    assert result["scanned"] == 0
    assert result["marked_failed"] == 0

    item = pipelines_table.get_item(Key={"PK": "TENANT#t1", "SK": "PIPELINE#p-fresh"})["Item"]
    assert item["status"] == "provisioning"


def test_marks_stale_substage_record_failed(pipelines_table, handler_module):
    # A sub-stage of provisioning should also be caught.
    _put_pipeline(
        pipelines_table,
        tenant_id="t1",
        pipeline_id="p-asl",
        status="building_asl",
        updated_at_offset_seconds=-30 * 60,
    )

    result = handler_module.handler({}, _lambda_context())
    assert result["scanned"] == 1
    assert result["marked_failed"] == 1

    item = pipelines_table.get_item(Key={"PK": "TENANT#t1", "SK": "PIPELINE#p-asl"})["Item"]
    assert item["status"] == "failed"
    error = json.loads(item["deployment_error"])
    assert error["stage"] == "building_asl"


def test_skips_records_missing_updated_at(pipelines_table, handler_module):
    # Missing updated_at — cannot prove staleness, must be skipped.
    pipelines_table.put_item(
        Item={
            "PK": "TENANT#t1",
            "SK": "PIPELINE#p-no-ts",
            "status": "provisioning",
            "pipeline_id": "p-no-ts",
            "tenant_id": "t1",
        }
    )

    result = handler_module.handler({}, _lambda_context())
    assert result["scanned"] == 0
    assert result["marked_failed"] == 0

    item = pipelines_table.get_item(Key={"PK": "TENANT#t1", "SK": "PIPELINE#p-no-ts"})["Item"]
    assert item["status"] == "provisioning"


def test_ignores_non_provisioning_statuses(pipelines_table, handler_module):
    # A deployed pipeline older than 20 minutes must NOT be marked failed.
    _put_pipeline(
        pipelines_table,
        tenant_id="t1",
        pipeline_id="p-deployed",
        status="deployed",
        updated_at_offset_seconds=-60 * 60,
    )
    _put_pipeline(
        pipelines_table,
        tenant_id="t1",
        pipeline_id="p-draft",
        status="draft",
        updated_at_offset_seconds=-60 * 60,
    )

    result = handler_module.handler({}, _lambda_context())
    assert result["scanned"] == 0
    assert result["marked_failed"] == 0


def test_reaps_a_record_stamped_the_way_the_repository_stamps_it(pipelines_table, handler_module):
    """The detector's whole purpose, against the REAL timestamp format.

    ``PipelineRepository.update_status`` writes ``utc_iso()``. The detector
    parsed only ``int(raw)``, so every real record raised ValueError and was
    skipped as "no timestamp to prove staleness" — the scan reported
    ``candidates: 0`` on every run and the safety net had never once fired. It
    was found the only way that can be found: a redeploy crashed mid-lock and the
    pipeline sat in ``provisioning`` indefinitely.
    """
    pipelines_table.put_item(
        Item={
            "PK": "TENANT#t1",
            "SK": "PIPELINE#p-iso",
            "status": "provisioning",
            # Byte-for-byte the shape a deployed environment produces.
            "updated_at": "2020-01-01T00:00:00.548753Z",
            "pipeline_id": "p-iso",
            "tenant_id": "t1",
        }
    )

    result = handler_module.handler({}, _lambda_context())

    assert result["marked_failed"] == 1
    item = pipelines_table.get_item(Key={"PK": "TENANT#t1", "SK": "PIPELINE#p-iso"})["Item"]
    assert item["status"] == "failed"
    assert json.loads(item["deployment_error"])["code"] == "PIPE_TIMEOUT"


def test_a_fresh_iso_record_is_still_left_alone(pipelines_table, handler_module):
    """Parsing the real format must not turn the detector into a hair trigger."""
    _put_pipeline(
        pipelines_table,
        tenant_id="t1",
        pipeline_id="p-iso-fresh",
        status="provisioning",
        updated_at_offset_seconds=-60,
    )

    assert handler_module.handler({}, _lambda_context())["marked_failed"] == 0


def test_a_legacy_epoch_timestamp_is_still_understood(pipelines_table, handler_module):
    """The numeric form the old parser expected keeps working, so a record
    written by anything that does store an epoch is not stranded."""
    _put_pipeline(
        pipelines_table,
        tenant_id="t1",
        pipeline_id="p-epoch",
        status="provisioning",
        updated_at_offset_seconds=-21 * 60,
        epoch_timestamp=True,
    )

    assert handler_module.handler({}, _lambda_context())["marked_failed"] == 1


def test_an_unparseable_timestamp_is_skipped_not_reaped(pipelines_table, handler_module):
    """Skipping is the safe default: marking a pipeline FAILED on the strength of
    a timestamp we could not read would abort a deploy that is progressing."""
    pipelines_table.put_item(
        Item={
            "PK": "TENANT#t1",
            "SK": "PIPELINE#p-junk",
            "status": "provisioning",
            "updated_at": "not-a-timestamp",
            "pipeline_id": "p-junk",
            "tenant_id": "t1",
        }
    )

    assert handler_module.handler({}, _lambda_context())["marked_failed"] == 0


def test_the_reaped_record_keeps_the_repositorys_timestamp_format(pipelines_table, handler_module):
    """A reaped row is still read by the API and indexed as a `date`; stamping an
    epoch here left it in a format nothing else in the table uses."""
    _put_pipeline(
        pipelines_table,
        tenant_id="t1",
        pipeline_id="p-fmt",
        status="provisioning",
        updated_at_offset_seconds=-21 * 60,
    )

    handler_module.handler({}, _lambda_context())

    stamped = pipelines_table.get_item(Key={"PK": "TENANT#t1", "SK": "PIPELINE#p-fmt"})["Item"][
        "updated_at"
    ]
    assert stamped.endswith("Z")
    assert datetime.fromisoformat(stamped.replace("Z", "+00:00")).tzinfo is not None
