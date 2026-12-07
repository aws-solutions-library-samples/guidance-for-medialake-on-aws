"""The trigger worker resolves the pipeline-state group of every start."""

from __future__ import annotations

import json
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from shared_utilities.trigger_envelope import OriginKind, build_envelope

REGION = "us-east-1"
DATA_BUCKET = "test-pipeline-data"
PIPELINE_ID = "pipe-state-001"
TENANT_ID = "tenant-abc"
HOUR_ASSET = "01a1d51f5cab_9b7c045a44bd"

GROUPED = {
    "group_key": "{{trigger.subject.assetId}}",
    "group_key_by_origin": {"schedule": None},
    "single_flight": False,
    "hold_budget_seconds": 3900,
}


def _state_machine(sfn) -> str:
    iam = boto3.client("iam", region_name=REGION)
    role = iam.create_role(
        RoleName="sfn-state-role",
        AssumeRolePolicyDocument=json.dumps(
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
        ),
    )["Role"]["Arn"]
    return sfn.create_state_machine(
        name=f"mlake-test-pipeline-{PIPELINE_ID}",
        definition=json.dumps({"StartAt": "P", "States": {"P": {"Type": "Pass", "End": True}}}),
        roleArn=role,
    )["stateMachineArn"]


def _record(envelope: dict, detail_type: str = "PipelineTriggerRequested") -> dict:
    event = {
        "source": "media-lake.pipelines",
        "detail-type": detail_type,
        "detail": {"tenant_id": TENANT_ID, "pipeline_id": PIPELINE_ID, "envelope": envelope},
    }
    return {"body": json.dumps(event), "messageId": "m-1"}


def _run(record: dict, state: dict | None):
    import pipelines.workers.trigger.handler as h

    sfn = boto3.client("stepfunctions", region_name=REGION)
    arn = _state_machine(sfn)
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket=DATA_BUCKET)
    with (
        patch.object(h, "_get_sfn_client", return_value=sfn),
        patch.object(h, "_get_s3_client", return_value=s3),
        patch.object(h, "STATE_MACHINE_ARN", arn),
        patch.object(h, "PIPELINE_ID", PIPELINE_ID),
        patch.object(h, "TENANT_ID", TENANT_ID),
        patch.object(h, "DATA_BUCKET", DATA_BUCKET),
        patch.object(h, "ENTRY_INSTANCE_IDS", ["n_00001"]),
        patch.object(h, "PIPELINE_STATE_RAW", json.dumps(state) if state else ""),
        patch.object(h, "_pipeline_state_cache", None),
        patch.object(h, "_publish_trigger_rejected") as rejected,
    ):
        started = h._process_record(record)
    executions = sfn.list_executions(stateMachineArn=arn)["executions"]
    inputs = [
        json.loads(sfn.describe_execution(executionArn=e["executionArn"])["input"])
        for e in executions
    ]
    return started, inputs, rejected


@mock_aws
def test_grouped_start_carries_its_group():
    envelope = build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=[HOUR_ASSET])
    started, inputs, rejected = _run(_record(envelope), GROUPED)
    assert started is True
    assert inputs[0]["context"]["state_group"] == HOUR_ASSET
    rejected.assert_not_called()


@mock_aws
def test_schedule_start_with_a_null_override_runs_groupless():
    envelope = build_envelope(origin=OriginKind.SCHEDULE, params={}, triggered_by="")
    started, inputs, rejected = _run(_record(envelope, "Scheduled Event"), GROUPED)
    assert started is True
    assert inputs[0]["context"]["state_group"] == ""
    rejected.assert_not_called()


@mock_aws
def test_schedule_start_without_the_override_is_rejected():
    envelope = build_envelope(origin=OriginKind.SCHEDULE, params={}, triggered_by="")
    state = {**GROUPED, "group_key_by_origin": {}}
    started, inputs, rejected = _run(_record(envelope, "Scheduled Event"), state)
    assert started is None
    assert inputs == []
    rejected.assert_called_once()
    assert rejected.call_args.args[1] == "state_group_unresolved"


@mock_aws
def test_pipeline_without_state_still_writes_an_empty_group():
    """A state node's Parameters read $.context.state_group; the path must always exist."""
    envelope = build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=[HOUR_ASSET])
    started, inputs, _ = _run(_record(envelope), None)
    assert started is True
    assert inputs[0]["context"]["state_group"] == ""


@pytest.mark.parametrize("raw", ["{not json"])
def test_malformed_settings_fail_loudly(raw):
    import pipelines.workers.trigger.handler as h

    with (
        patch.object(h, "PIPELINE_STATE_RAW", raw),
        patch.object(h, "_pipeline_state_cache", None),
        pytest.raises(RuntimeError),
    ):
        h._pipeline_state()
