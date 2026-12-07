"""Ordered pipeline triggers: forwarding and gate mode (live-source).

A pipeline with an ``ordered`` trigger gets a FIFO queue beside its standard one. The
trigger Lambda forwards an ordered trigger's records to it (grouped by
``event_group_id``) and handles the FIFO mapping's batches in gate mode: one execution
at a time per group, named after the group's first record, held with a progressive
visibility keyed by the running execution's age, never re-queued.

The gate's Step Functions and SQS calls run against small in-memory fakes so each case
controls exactly what ``DescribeExecution`` and ``StartExecution`` answer; one test runs
the real start path (moto) to pin the name and the ``superseded_ids`` input.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from pipelines.workers.trigger import handler as h

REGION = "us-east-1"
ACCOUNT = "123456789012"
SM_ARN = f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:mlake-test-pipeline-sm:test"
FIFO_ARN = f"arn:aws:sqs:{REGION}:{ACCOUNT}:mlake-test-pipe-x-trigger.fifo"
STD_ARN = f"arn:aws:sqs:{REGION}:{ACCOUNT}:mlake-test-pipe-x-trigger"
FIFO_URL = f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/mlake-test-pipe-x-trigger.fifo"
GROUP = "conn-1:33333333-3333-4333-8333-333333333333"
ORDERED = {
    "TamsFlowSegmentsAdded": True,
    "TamsFlowSegmentsDeleted": True,
    "TamsSourceIdle": False,
}

_serial = iter(range(1, 10_000))


def _event(detail_type: str, *, dedup: str | None = None, group: str = GROUP, **detail) -> dict:
    body_detail: dict[str, Any] = {
        "tenant_id": "tenant-a",
        "connector_id": "conn-1",
        "asset_id": "asset-1",
        "event_group_id": group,
        **detail,
    }
    if dedup is not None:
        body_detail["deduplication_id"] = dedup
    return {"source": "media-lake.connectors", "detail-type": detail_type, "detail": body_detail}


def _fifo(detail_type: str, dedup: str, *, group: str = GROUP, receive_count: int = 1, **detail):
    n = next(_serial)
    return {
        "messageId": f"m-{n}",
        "receiptHandle": f"rh-{n}",
        "eventSourceARN": FIFO_ARN,
        "body": json.dumps(_event(detail_type, dedup=dedup, group=group, **detail)),
        "attributes": {
            "MessageGroupId": group,
            "MessageDeduplicationId": dedup,
            "ApproximateReceiveCount": str(receive_count),
        },
    }


class FakeSfn:
    """``DescribeExecution`` over a dict of executions; scripted answers per name."""

    def __init__(self) -> None:
        self.executions: dict[str, dict[str, Any]] = {}
        #: name -> answers to return for describes before falling back to the dict
        self.describe_script: dict[str, list[dict[str, Any] | None]] = {}
        self.described: list[str] = []

    def describe_execution(self, executionArn: str) -> dict[str, Any]:  # noqa: N803
        name = executionArn.rsplit(":", 1)[-1]
        self.described.append(name)
        script = self.describe_script.get(name)
        found = script.pop(0) if script else self.executions.get(name)
        if found is None:
            raise ClientError(
                {"Error": {"Code": "ExecutionDoesNotExist", "Message": "no"}}, "DescribeExecution"
            )
        return found


class FakeSqs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.visibility: list[dict[str, Any]] = []

    def send_message(self, **kwargs) -> dict[str, str]:
        self.sent.append(kwargs)
        return {"MessageId": "x"}

    def change_message_visibility_batch(self, **kwargs) -> dict[str, list]:
        self.visibility.append(kwargs)
        return {"Successful": [], "Failed": []}

    def held_for(self) -> dict[str, int]:
        return {
            entry["ReceiptHandle"]: entry["VisibilityTimeout"]
            for call in self.visibility
            for entry in call["Entries"]
        }


class Harness:
    """Patches the gate's clients and its start path (a fake ``_process_record``)."""

    def __init__(self, *, existing: str | None = None, throttle: bool = False) -> None:
        self.sfn = FakeSfn()
        self.sqs = FakeSqs()
        self.starts: list[dict[str, Any]] = []
        self.always_exists: set[str] = set()
        self.throttle = throttle

    def _start(self, record: dict[str, Any], *, gate: dict[str, Any] | None = None):
        assert gate is not None, "gate mode always pins a name"
        name = gate["execution_name"]
        self.starts.append({"name": name, "record": record, **gate})
        if self.throttle:
            raise h.ExecutionThrottled("pipe-x", 40)
        if name in self.sfn.executions or name in self.always_exists:
            raise h.GateNameTaken(name)
        self.sfn.executions[name] = {
            "status": "RUNNING",
            "startDate": datetime.now(UTC),
            "input": json.dumps({"superseded_ids": gate["superseded_ids"]}),
        }
        return True

    def run(self, records: list[dict[str, Any]]) -> list[str]:
        with (
            patch.object(h, "_get_sfn_client", return_value=self.sfn),
            patch.object(h, "_get_sqs_client", return_value=self.sqs),
            patch.object(h, "_process_record", side_effect=self._start),
            patch.object(h, "STATE_MACHINE_ARN", SM_ARN),
            patch.object(h, "ORDERED_TYPES_RAW", json.dumps(ORDERED)),
        ):
            failures = h._gate_batch(records)
        return [f["itemIdentifier"] for f in failures]

    def finished(self, dedup: str, *, superseded: list[str] | None = None) -> None:
        self.sfn.executions[h.gate_execution_name(dedup)] = {
            "status": "SUCCEEDED",
            "startDate": datetime.now(UTC) - timedelta(seconds=30),
            "input": json.dumps({"superseded_ids": superseded or []}),
        }

    def running(self, dedup: str, *, age: float = 0.0) -> None:
        self.sfn.executions[h.gate_execution_name(dedup)] = {
            "status": "RUNNING",
            "startDate": datetime.now(UTC) - timedelta(seconds=age),
            "input": "{}",
        }


def _ids(records: list[dict[str, Any]]) -> list[str]:
    return [r["messageId"] for r in records]


# ---------------------------------------------------------------------------
# Names and the hold schedule
# ---------------------------------------------------------------------------


def test_the_execution_name_is_g_and_40_hex_of_the_deduplication_id():
    name = h.gate_execution_name("a" * 64)
    assert name.startswith("g-") and len(name) == 42
    assert set(name[2:]) <= set("0123456789abcdef")
    assert name == h.gate_execution_name("a" * 64)
    assert name != h.gate_execution_name("b" * 64)


def test_the_execution_arn_is_built_on_the_state_machine_behind_an_alias():
    arn = h._gate_execution_arn(SM_ARN, "g-abc")
    assert arn == f"arn:aws:states:{REGION}:{ACCOUNT}:execution:mlake-test-pipeline-sm:g-abc"


@pytest.mark.parametrize(
    ("age", "hold"),
    [(0, 2), (1.5, 1), (2, 5), (6.9, 1), (7, 10), (16, 1), (17, 20), (36, 1), (37, 20), (50, 7)],
)
def test_the_hold_runs_to_the_next_boundary_after_the_execution_started(age, hold):
    assert h.gate_hold_seconds(age) == hold


def test_the_hold_is_keyed_by_the_execution_age_not_the_receive_count():
    harness = Harness()
    harness.running("d-1", age=0.0)
    record = _fifo("TamsFlowSegmentsAdded", "d-1", receive_count=40, head="10")
    assert harness.run([record]) == _ids([record])
    assert harness.sqs.held_for() == {record["receiptHandle"]: 2}


# ---------------------------------------------------------------------------
# Order of checks
# ---------------------------------------------------------------------------


def test_a_new_group_starts_one_execution_named_after_its_first_record_and_holds():
    harness = Harness()
    record = _fifo("TamsSourceIdle", "d-1", idle_kind="quiet")
    assert harness.run([record]) == _ids([record])
    (start,) = harness.starts
    assert start["name"] == h.gate_execution_name("d-1")
    assert start["superseded_ids"] == []
    assert harness.sqs.held_for() == {record["receiptHandle"]: 2}


def test_a_held_record_whose_execution_runs_holds_two_newer_records_and_starts_nothing():
    harness = Harness()
    harness.running("d-1", age=8.0)
    records = [
        _fifo("TamsFlowSegmentsAdded", "d-1", head="10"),
        _fifo("TamsFlowSegmentsAdded", "d-2", head="20"),
        _fifo("TamsFlowSegmentsAdded", "d-3", head="30"),
    ]
    assert harness.run(records) == _ids(records)
    assert harness.starts == []
    # The same visibility on the head and on the group's later records (17 - 8 s).
    assert set(harness.sqs.held_for().values()) == {9}
    assert harness.sfn.described == [h.gate_execution_name("d-1")]


def test_a_redelivery_after_a_failure_that_followed_the_start_starts_nothing():
    # The gate started d-1's execution and then failed before returning: the whole
    # batch is redelivered, now with more records of the group behind it.
    harness = Harness()
    harness.running("d-1", age=0.5)
    records = [
        _fifo("TamsSourceIdle", "d-1", idle_kind="quiet"),
        _fifo("TamsSourceIdle", "d-4", idle_kind="complete"),
    ]
    assert harness.run(records) == _ids(records)
    assert harness.starts == []


def test_a_finished_execution_releases_its_group_in_the_same_invocation():
    harness = Harness()
    harness.finished("d-1")
    records = [
        _fifo("TamsSourceIdle", "d-1", idle_kind="quiet"),
        _fifo("TamsSourceIdle", "d-2", idle_kind="complete"),
    ]
    failures = harness.run(records)
    # d-1 is deleted (not a failure); d-2 started at once and is now the held head.
    assert failures == _ids(records[1:])
    assert [s["name"] for s in harness.starts] == [h.gate_execution_name("d-2")]


def test_groups_are_independent():
    harness = Harness()
    harness.running("a-1")
    records = [
        _fifo("TamsSourceIdle", "a-1", group="conn-1:a", idle_kind="quiet"),
        _fifo("TamsSourceIdle", "b-1", group="conn-1:b", idle_kind="quiet"),
    ]
    failures = harness.run(records)
    assert failures == _ids(records)
    assert [s["name"] for s in harness.starts] == [h.gate_execution_name("b-1")]


# ---------------------------------------------------------------------------
# ExecutionAlreadyExists
# ---------------------------------------------------------------------------


def test_execution_already_exists_for_a_closed_execution_is_handled_as_finished():
    harness = Harness()
    closed = {"status": "SUCCEEDED", "startDate": datetime.now(UTC), "input": "{}"}
    name = h.gate_execution_name("d-1")
    # First describe races the closed execution (nothing), the start is refused,
    # the second describe finds it closed.
    harness.sfn.describe_script[name] = [None, closed]
    harness.always_exists.add(name)
    records = [
        _fifo("TamsSourceIdle", "d-1", idle_kind="quiet"),
        _fifo("TamsSourceIdle", "d-2", idle_kind="quiet"),
    ]
    failures = harness.run(records)
    assert failures == _ids(records[1:])
    assert [s["name"] for s in harness.starts] == [name, h.gate_execution_name("d-2")]


def test_execution_already_exists_for_a_running_execution_holds_the_group():
    harness = Harness()
    running = {"status": "RUNNING", "startDate": datetime.now(UTC), "input": "{}"}
    name = h.gate_execution_name("d-1")
    harness.sfn.describe_script[name] = [None, running]
    harness.always_exists.add(name)
    record = _fifo("TamsSourceIdle", "d-1", idle_kind="quiet")
    assert harness.run([record]) == _ids([record])
    assert len(harness.starts) == 1


def test_already_exists_with_a_describe_that_still_finds_nothing_holds_2s_and_retries_no_start():
    harness = Harness()
    name = h.gate_execution_name("d-1")
    harness.always_exists.add(name)  # never describable, always "exists"
    records = [
        _fifo("TamsSourceIdle", "d-1", idle_kind="quiet"),
        _fifo("TamsSourceIdle", "d-2", idle_kind="quiet"),
    ]
    assert harness.run(records) == _ids(records)
    assert len(harness.starts) == 1, "no second StartExecution"
    assert harness.sfn.described == [name, name]
    assert set(harness.sqs.held_for().values()) == {2}


def test_back_pressure_is_a_held_batch_item_failure_never_a_requeue():
    harness = Harness(throttle=True)
    records = [_fifo("TamsSourceIdle", "d-1", idle_kind="quiet")]
    assert harness.run(records) == _ids(records)
    assert harness.sqs.sent == [], "nothing re-queued"
    assert set(harness.sqs.held_for().values()) == {h.GATE_THROTTLE_HOLD_SECONDS}


# ---------------------------------------------------------------------------
# Superseding waiting records
# ---------------------------------------------------------------------------


def test_superseding_keeps_the_greatest_head_even_when_it_is_not_queue_newest():
    harness = Harness()
    records = [
        _fifo("TamsFlowSegmentsAdded", "d-1", head="100"),
        _fifo("TamsFlowSegmentsAdded", "d-2", head="300"),  # E2, queued first
        _fifo("TamsFlowSegmentsAdded", "d-3", head="200"),  # E1, queue-newest
    ]
    assert harness.run(records) == _ids(records)
    (start,) = harness.starts
    assert start["name"] == h.gate_execution_name("d-1")
    assert start["record"] is records[1]
    assert start["superseded_ids"] == ["d-2", "d-3"]


def test_superseding_segments_deleted_keeps_the_greatest_available_from():
    harness = Harness()
    records = [
        _fifo("TamsFlowSegmentsDeleted", "d-1", available_from="50"),
        _fifo("TamsFlowSegmentsDeleted", "d-2", available_from="40"),
    ]
    harness.run(records)
    assert harness.starts[0]["record"] is records[0]


def test_the_superseded_records_are_deleted_with_the_head_when_its_run_is_found_finished():
    harness = Harness()
    harness.finished("d-1", superseded=["d-2", "d-3"])
    records = [
        _fifo("TamsFlowSegmentsAdded", "d-1", head="100"),
        _fifo("TamsFlowSegmentsAdded", "d-2", head="300"),
        _fifo("TamsFlowSegmentsAdded", "d-3", head="200"),
        _fifo("TamsSourceIdle", "d-4", idle_kind="quiet"),
    ]
    failures = harness.run(records)
    assert failures == _ids(records[3:])
    assert [s["name"] for s in harness.starts] == [h.gate_execution_name("d-4")]


def test_a_trigger_without_supersede_waiting_starts_one_execution_per_record():
    harness = Harness()
    records = [
        _fifo("TamsSourceIdle", "d-1", idle_kind="quiet"),
        _fifo("TamsSourceIdle", "d-2", idle_kind="complete"),
    ]
    harness.run(records)
    (start,) = harness.starts
    assert start["superseded_ids"] == []
    assert start["record"] is records[0]


def test_a_mixed_run_supersedes_only_the_leading_same_type_records():
    harness = Harness()
    records = [
        _fifo("TamsFlowSegmentsAdded", "d-1", head="10"),
        _fifo("TamsFlowSegmentsAdded", "d-2", head="20"),
        _fifo("TamsFlowSegmentsDeleted", "d-3", available_from="5"),
        _fifo("TamsFlowSegmentsAdded", "d-4", head="40"),
    ]
    harness.run(records)
    (start,) = harness.starts
    assert start["superseded_ids"] == ["d-2"]
    assert start["record"] is records[1]


def test_a_refused_start_acks_its_set_and_moves_on():
    harness = Harness()

    def refuse_first(record, *, gate=None):
        if gate["execution_name"] == h.gate_execution_name("d-1"):
            return None
        return Harness._start(harness, record, gate=gate)

    records = [
        _fifo("TamsSourceIdle", "d-1", idle_kind="quiet"),
        _fifo("TamsSourceIdle", "d-2", idle_kind="quiet"),
    ]
    with (
        patch.object(h, "_get_sfn_client", return_value=harness.sfn),
        patch.object(h, "_get_sqs_client", return_value=harness.sqs),
        patch.object(h, "_process_record", side_effect=refuse_first),
        patch.object(h, "STATE_MACHINE_ARN", SM_ARN),
        patch.object(h, "ORDERED_TYPES_RAW", json.dumps(ORDERED)),
    ):
        failures = h._gate_batch(records)
    assert [f["itemIdentifier"] for f in failures] == _ids(records[1:])


# ---------------------------------------------------------------------------
# Forwarding from the standard queue (per-record routing)
# ---------------------------------------------------------------------------


def _standard(event: dict) -> dict:
    n = next(_serial)
    return {
        "messageId": f"s-{n}",
        "receiptHandle": f"srh-{n}",
        "eventSourceARN": STD_ARN,
        "body": json.dumps(event),
        "attributes": {"ApproximateReceiveCount": "1"},
    }


def _run_standard(records, *, process=None):
    sqs = FakeSqs()
    started: list[dict] = []
    with (
        patch.object(h, "_get_sqs_client", return_value=sqs),
        patch.object(h, "_process_record", side_effect=process or started.append),
        patch.object(h, "ORDERED_QUEUE_URL", FIFO_URL),
        patch.object(h, "ORDERED_TYPES_RAW", json.dumps(ORDERED)),
    ):
        result = h.handler({"Records": records}, _Ctx())
    return result, sqs, started


class _Ctx:
    function_name = "trigger"
    memory_limit_in_mb = 256
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:trigger"
    aws_request_id = "req-1"

    def get_remaining_time_in_millis(self) -> int:
        return 60_000


def test_an_ordered_record_is_forwarded_and_an_unordered_one_of_the_same_pipeline_starts():
    ordered = _standard(_event("TamsFlowSegmentsAdded", dedup="d-1", head="10"))
    purge = _standard(
        {
            "source": "media-lake.assets",
            "detail-type": "AssetPermanentlyDeleted",
            "detail": {"tenant_id": "tenant-a", "asset_id": "asset-9", "connector_type": "tams"},
        }
    )
    result, sqs, started = _run_standard([ordered, purge])
    assert result == {"batchItemFailures": []}
    (sent,) = sqs.sent
    assert sent["QueueUrl"] == FIFO_URL
    assert sent["MessageGroupId"] == GROUP
    assert sent["MessageDeduplicationId"] == "d-1"
    assert sent["MessageBody"] == ordered["body"]
    assert started == [purge]


def test_an_ordered_record_without_its_keys_is_refused_to_the_dlq():
    no_keys = _standard(_event("TamsFlowSegmentsAdded", head="10"))
    result, sqs, started = _run_standard([no_keys])
    assert result == {"batchItemFailures": [{"itemIdentifier": no_keys["messageId"]}]}
    assert sqs.sent == [] and started == []


def test_a_pipeline_without_an_ordered_trigger_forwards_nothing():
    record = _standard(_event("TamsFlowSegmentsAdded", dedup="d-1", head="10"))
    sqs = FakeSqs()
    started: list[dict] = []
    with (
        patch.object(h, "_get_sqs_client", return_value=sqs),
        patch.object(h, "_process_record", side_effect=started.append),
        patch.object(h, "ORDERED_QUEUE_URL", ""),
        patch.object(h, "ORDERED_TYPES_RAW", ""),
    ):
        h.handler({"Records": [record]}, _Ctx())
    assert sqs.sent == [] and started == [record]


def test_on_eventsv2_an_ordered_record_on_the_standard_queue_is_acked_not_started():
    """No forward URL (EventsV2: the FIFO subscriber delivers to the gate). A stray
    copy on the standard queue (a classic rule still live mid-migration) is acked and
    counted; starting it would bypass the gate. An unordered record still starts."""
    ordered = _standard(_event("TamsFlowSegmentsAdded", dedup="d-1", head="10"))
    purge = _standard(
        {
            "source": "media-lake.assets",
            "detail-type": "AssetPermanentlyDeleted",
            "detail": {"tenant_id": "tenant-a", "asset_id": "asset-9", "connector_type": "tams"},
        }
    )
    sqs = FakeSqs()
    started: list[dict] = []
    with (
        patch.object(h, "_get_sqs_client", return_value=sqs),
        patch.object(h, "_process_record", side_effect=started.append),
        patch.object(h, "ORDERED_QUEUE_URL", ""),
        patch.object(h, "ORDERED_TYPES_RAW", json.dumps(ORDERED)),
    ):
        result = h.handler({"Records": [ordered, purge]}, _Ctx())
    assert result == {"batchItemFailures": []}
    assert sqs.sent == [] and started == [purge]


def test_on_eventsv2_an_acked_ordered_record_is_logged_with_what_a_republish_needs():
    """The ack drops the record if it reached the classic bus only, so the WARNING
    names its deduplication id, group and connector, and the metric is counted."""
    ordered = _standard(_event("TamsFlowSegmentsAdded", dedup="d-7", head="10", source_ref="src-1"))
    with (
        patch.object(h, "_get_sqs_client", return_value=FakeSqs()),
        patch.object(h, "_process_record"),
        patch.object(h, "ORDERED_QUEUE_URL", ""),
        patch.object(h, "ORDERED_TYPES_RAW", json.dumps(ORDERED)),
        patch.object(h.logger, "warning") as warning,
        patch.object(h.metrics, "add_metric") as add_metric,
    ):
        h.handler({"Records": [ordered]}, _Ctx())
    (call,) = [c for c in warning.call_args_list if "acked without a run" in c.args[0]]
    extra = call.kwargs["extra"]
    assert extra["deduplication_id"] == "d-7"
    assert extra["event_group_id"] == GROUP
    assert extra["connector_id"] == "conn-1"
    assert extra["source_ref"] == "src-1"
    assert extra["detail_type"] == "TamsFlowSegmentsAdded"
    add_metric.assert_any_call(name="TriggerOrderedRecordIgnored", unit="Count", value=1)


def test_a_fifo_batch_is_handled_in_gate_mode():
    harness = Harness()
    record = _fifo("TamsSourceIdle", "d-1", idle_kind="quiet")
    with (
        patch.object(h, "_get_sfn_client", return_value=harness.sfn),
        patch.object(h, "_get_sqs_client", return_value=harness.sqs),
        patch.object(h, "_process_record", side_effect=harness._start),
        patch.object(h, "STATE_MACHINE_ARN", SM_ARN),
        patch.object(h, "ORDERED_TYPES_RAW", json.dumps(ORDERED)),
    ):
        result = h.handler({"Records": [record]}, _Ctx())
    assert result == {"batchItemFailures": [{"itemIdentifier": record["messageId"]}]}
    assert len(harness.starts) == 1


# ---------------------------------------------------------------------------
# Several triggers on one pipeline route by origin.triggeredBy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "detail_type"),
    [
        ("media-lake.connectors", "TamsFlowSegmentsAdded"),
        ("media-lake.connectors", "TamsSourceIdle"),
        ("media-lake.assets", "AssetPermanentlyDeleted"),
    ],
)
def test_each_run_names_its_trigger_in_origin_triggered_by_with_its_event_params(
    source, detail_type
):
    event = {
        "source": source,
        "detail-type": detail_type,
        "detail": {"tenant_id": "tenant-a", "asset_id": "asset-1", "connector_id": "conn-1"},
    }
    envelope = h._synthesize_service_event_envelope(
        event, event_params={"connector_id": "connector_id"}
    )
    assert envelope["origin"]["triggeredBy"] == f"{source}/{detail_type}"
    assert envelope["params"] == {"connector_id": "conn-1"}


# ---------------------------------------------------------------------------
# The real start path in gate mode (moto)
# ---------------------------------------------------------------------------


@mock_aws
def test_the_gate_start_names_the_run_and_records_the_superseded_ids_in_its_input():
    sfn = boto3.client("stepfunctions", region_name=REGION)
    iam = boto3.client("iam", region_name=REGION)
    role = iam.create_role(
        RoleName="sfn-gate-role",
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
    sm_arn = sfn.create_state_machine(
        name="mlake-test-pipeline-gate",
        definition=json.dumps({"StartAt": "P", "States": {"P": {"Type": "Pass", "End": True}}}),
        roleArn=role,
    )["stateMachineArn"]
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket="gate-data")
    record = _fifo("TamsSourceIdle", "d-9", idle_kind="quiet")
    with (
        patch.object(h, "_get_sfn_client", return_value=sfn),
        patch.object(h, "_get_s3_client", return_value=s3),
        patch.object(h, "STATE_MACHINE_ARN", sm_arn),
        patch.object(h, "PIPELINE_ID", "pipe-gate"),
        patch.object(h, "TENANT_ID", "tenant-a"),
        patch.object(h, "DATA_BUCKET", "gate-data"),
        patch.object(h, "ENTRY_INSTANCE_IDS", ["n_00001"]),
    ):
        name = h.gate_execution_name("d-9")
        assert h._process_record(record, gate={"execution_name": name, "superseded_ids": ["x"]})
        with pytest.raises(h.GateNameTaken):
            h._process_record(record, gate={"execution_name": name, "superseded_ids": ["x"]})
    (execution,) = sfn.list_executions(stateMachineArn=sm_arn)["executions"]
    assert execution["name"] == name
    described = sfn.describe_execution(executionArn=execution["executionArn"])
    assert json.loads(described["input"])["superseded_ids"] == ["x"]
