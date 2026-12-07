"""Job groups: one invoke-pipeline step waiting for N child pipelines (wait_all).

Runs against moto DynamoDB, because the whole point is the conditional updates: each
member is counted once, and the step is resumed exactly once.
"""

from __future__ import annotations

import json
import time
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TABLE = "test-pending-jobs"
TENANT = "t-1"
PREFIX = "executions/t-1/p-1/e-1/nodes/n_inv/"


def _group(size: int, policy: str = "fail_fast") -> dict[str, Any]:
    return {
        "PK": f"TENANT#{TENANT}",
        "SK": "GROUP#g-1",
        "group_id": "g-1",
        "task_token": "tok-group",
        "size": size,
        "done_count": 0,
        "failed_count": 0,
        "members": {},
        "failure_policy": policy,
        "status": "pending",
        "output_prefix": PREFIX,
        "data_bucket": "data",
        "timeout_at": int(time.time()) + 3600,
    }


def _member(index: int) -> dict[str, Any]:
    timeout_at = int(time.time()) + 3600
    return {
        "PK": f"TENANT#{TENANT}",
        "SK": f"JOB#media-lake.nodes#child-{index}",
        "tenant_id": TENANT,
        "event_source": "media-lake.nodes",
        "job_id": f"child-{index}",
        "status": "pending",
        "timeout_at": timeout_at,
        "task_token": "tok-group",
        "output_prefix": PREFIX,
        "data_bucket": "data",
        "metadata": json.dumps({"group_id": "g-1", "group_index": index}),
        "GSI1PK": "STATUS#pending",
        "GSI1SK": timeout_at,
    }


def _completion(index: int, status: str = "completed") -> dict[str, Any]:
    detail = {"job_id": f"child-{index}", "status": status, "tenant_id": TENANT}
    if status != "completed":
        detail.update(error_class="NodePermanentError", error=f"child {index} broke")
    body = {
        "source": "media-lake.nodes",
        "detail-type": "NodeExternalJobCompleted",
        "detail": detail,
    }
    return {"messageId": f"m-{index}", "body": json.dumps(body)}


@pytest.fixture()
def router(monkeypatch):
    with mock_aws():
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
        from pipelines.workers.async_job_router import handler as h

        sfn = MagicMock()
        sfn.exceptions.TaskTimedOut = type("TaskTimedOut", (Exception,), {})
        sfn.exceptions.TaskDoesNotExist = type("TaskDoesNotExist", (Exception,), {})
        s3 = MagicMock()
        with (
            patch.object(h, "_dynamodb", ddb),
            patch.object(h, "_sfn_client", sfn),
            patch.object(h, "_s3_client", s3),
            patch.object(h, "_PENDING_JOBS_TABLE", TABLE),
            patch.object(h, "_DATA_BUCKET", "data"),
            patch.object(h.time, "sleep"),
        ):
            yield h, ddb.Table(TABLE), sfn, s3


def _seed(table, size: int, policy: str = "fail_fast") -> None:
    table.put_item(Item=_group(size, policy))
    for i in range(size):
        table.put_item(Item=_member(i))


def _written(s3) -> dict[str, Any]:
    return {c.kwargs["Key"]: json.loads(c.kwargs["Body"]) for c in s3.put_object.call_args_list}


def test_the_step_resumes_once_after_the_last_child(router) -> None:
    h, table, sfn, s3 = router
    _seed(table, 3)
    for i in (2, 0, 1):
        h._process_record(_completion(i))
    sfn.send_task_success.assert_called_once()
    assert sfn.send_task_success.call_args.kwargs["taskToken"] == "tok-group"
    output = _written(s3)[f"{PREFIX}output.json"]["data"]
    assert [c["index"] for c in output["children"]] == [0, 1, 2]
    assert output["succeeded"] == 3 and output["failed"] == 0 and output["status"] == "completed"
    # Each child's own documents went under its own prefix, not the step's.
    assert f"{PREFIX}children/1/output.json" in _written(s3)
    assert table.get_item(Key={"PK": f"TENANT#{TENANT}", "SK": "GROUP#g-1"})["Item"]["status"] == (
        "completed"
    )


def test_a_redelivered_completion_is_counted_once(router) -> None:
    h, table, sfn, _ = router
    _seed(table, 2)
    h._process_record(_completion(0))
    table.put_item(Item=_member(0))  # the same member redelivered while still pending
    h._process_record(_completion(0))
    sfn.send_task_success.assert_not_called()
    h._process_record(_completion(1))
    sfn.send_task_success.assert_called_once()


def test_fail_fast_fails_the_step_on_the_first_failure_and_only_once(router) -> None:
    h, table, sfn, _ = router
    _seed(table, 3, "fail_fast")
    h._process_record(_completion(0))
    h._process_record(_completion(1, "failed"))
    h._process_record(_completion(2))
    sfn.send_task_failure.assert_called_once()
    assert sfn.send_task_failure.call_args.kwargs["error"] == "NodePermanentError"
    assert "Child 1" in sfn.send_task_failure.call_args.kwargs["cause"]
    sfn.send_task_success.assert_not_called()


def test_wait_for_all_succeeds_and_lists_the_failures(router) -> None:
    h, table, sfn, s3 = router
    _seed(table, 2, "wait_for_all")
    h._process_record(_completion(0, "failed"))
    sfn.send_task_failure.assert_not_called()
    h._process_record(_completion(1))
    sfn.send_task_success.assert_called_once()
    output = _written(s3)[f"{PREFIX}output.json"]["data"]
    assert output["failed"] == 1 and output["succeeded"] == 1
    assert output["status"] == "completed_with_failures"
    assert output["children"][0]["error"] == "NodePermanentError"


def test_an_ungrouped_job_still_resumes_alone(router) -> None:
    h, table, sfn, _ = router
    item = _member(9)
    item["metadata"] = json.dumps({"node": "invoke-pipeline"})
    item["task_token"] = "tok-single"
    table.put_item(Item=item)
    h._process_record(_completion(9))
    assert sfn.send_task_success.call_args.kwargs["taskToken"] == "tok-single"
