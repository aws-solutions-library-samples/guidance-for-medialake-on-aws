"""register_async_job_group: the GROUP record one waiting step parks on for N jobs."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from medialake_node_core.async_jobs import MissingTaskTokenError, register_async_job_group


def _ctx(token: str = "tok") -> SimpleNamespace:
    return SimpleNamespace(
        task_token=token,
        tenant_id="t-1",
        pipeline_id="p-1",
        execution_id="e-1",
        instance_id="n_inv",
        data_bucket="data",
        execution_prefix="executions/t-1/p-1/e-1/",
    )


def test_writes_one_conditional_group_record() -> None:
    client = MagicMock()
    assert register_async_job_group(
        _ctx(),
        group_id="g-1",
        size=3,
        failure_policy="fail_fast",
        timeout_s=600,
        dynamodb_client=client,
        table_name="pj",
    )
    kwargs = client.put_item.call_args.kwargs
    item = kwargs["Item"]
    assert kwargs["ConditionExpression"] == "attribute_not_exists(PK)"
    assert item["SK"] == {"S": "GROUP#g-1"} and item["size"] == {"N": "3"}
    assert item["task_token"] == {"S": "tok"} and item["members"] == {"M": {}}
    assert item["output_prefix"] == {"S": "executions/t-1/p-1/e-1/nodes/n_inv/"}
    assert "GSI1PK" not in item  # the sweeper times out members, not the group


def test_a_duplicate_invocation_is_not_an_error() -> None:
    client = MagicMock()
    error = Exception("dup")
    error.response = {"Error": {"Code": "ConditionalCheckFailedException"}}
    client.put_item.side_effect = error
    assert not register_async_job_group(
        _ctx(),
        group_id="g-1",
        size=1,
        failure_policy="fail_fast",
        timeout_s=60,
        dynamodb_client=client,
        table_name="pj",
    )


@pytest.mark.parametrize(
    ("ctx", "size", "policy", "error"),
    [
        (_ctx(""), 1, "fail_fast", MissingTaskTokenError),
        (_ctx(), 0, "fail_fast", ValueError),
        (_ctx(), 1, "sometimes", ValueError),
    ],
)
def test_refuses_what_could_never_resume(ctx, size, policy, error) -> None:
    with pytest.raises(error):
        register_async_job_group(
            ctx,
            group_id="g",
            size=size,
            failure_policy=policy,
            timeout_s=60,
            dynamodb_client=MagicMock(),
            table_name="pj",
        )
