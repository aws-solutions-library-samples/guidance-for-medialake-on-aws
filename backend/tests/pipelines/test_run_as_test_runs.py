"""A test run a person starts acts as that person (design: pipeline-run-as).

The custom authorizer reads ``started_by_user_id`` from the run's row. For a test run the
deploy worker writes it, before the run starts, and the row still ends up complete. A test
run nobody is named for writes no starter. The pipeline's role never carries the run-as: it
is on the pipeline's row, which the authorizer reads on every call.
"""

from __future__ import annotations

import inspect
import uuid

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

from tests.pipelines._deploy_env import (
    build_deploy_env,
    make_action_node,
    make_edge,
    make_pipeline,
    make_trigger_node,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TENANT = "tenant-a"
PIPELINE = "pipe-run-as-001"


def _draft(env, **fields):
    pipeline = make_pipeline(
        PIPELINE,
        TENANT,
        status="draft",
        version_token=uuid.uuid4().hex,
        nodes=[
            make_trigger_node("n_trigger1"),
            make_action_node("n_send1", alias="send_email", node_type="send-email"),
        ],
        edges=[make_edge("e1", "n_trigger1", "n_send1")],
    )
    for name, value in fields.items():
        setattr(pipeline, name, value)
    env.repo.create(TENANT, pipeline)
    return pipeline


def _test_run(env, **event):
    from pipelines.workers.deploy_pipeline.handler import test_pipeline

    return test_pipeline(
        {
            "action": "test",
            "pipeline_id": PIPELINE,
            "tenant_id": TENANT,
            "test_payload": {},
            "timeout_seconds": 300,
            **event,
        },
        repo=env.repo,
        execution_repo=env.execution_repo,
        provisioner=env.provisioner,
        sfn_gen=env.sfn_gen,
        node_definitions=env.node_definitions,
    )


def _row(env, execution_id):
    return env.execution_repo._table.get_item(  # noqa: SLF001 - the raw row is the subject
        Key={"PK": f"TENANT#{TENANT}", "SK": f"EXEC#{execution_id}"}
    ).get("Item", {})


def test_the_tester_is_on_the_runs_row_and_the_row_is_complete():
    with mock_aws():
        env = build_deploy_env(["send-email"])
        _draft(env)
        result = _test_run(env, user_id="user-alice")

        row = _row(env, result["test_execution_id"])
        assert row["started_by_user_id"] == "user-alice"
        assert row["pipeline_id"] == PIPELINE
        # everything the plain create would have written is there too
        execution = env.execution_repo.get_execution(TENANT, result["test_execution_id"])
        assert execution.is_test is True and execution.ttl is not None
        assert execution.trigger_source == "test" and execution.status.value == "running"
        assert execution.execution_arn and execution.state_machine_arn


def test_a_test_run_with_nobody_named_writes_no_starter():
    with mock_aws():
        env = build_deploy_env(["send-email"])
        _draft(env)
        result = _test_run(env)
        row = _row(env, result["test_execution_id"])
        assert "started_by_user_id" not in row and row["is_test"] is True


def test_a_run_as_is_never_written_onto_the_pipelines_role():
    """The run-as lives on the pipeline's row and nowhere else: the authorizer reads the
    row on every call, so a copy on the role could only ever disagree with it."""
    with mock_aws():
        env = build_deploy_env(["send-email"])
        _draft(env, run_as_kind="team", run_as_id="news")
        _test_run(env, user_id="user-alice")

        iam = boto3.client("iam", region_name="us-east-1")
        roles = [
            r["RoleName"]
            for r in iam.list_roles()["Roles"]
            if any(
                t["Key"] == "PipelineId" and t["Value"] == PIPELINE
                for t in iam.list_role_tags(RoleName=r["RoleName"])["Tags"]
            )
        ]
        assert roles, "the pipeline's node role was not created"
        for role in roles:
            tags = {t["Key"]: t["Value"] for t in iam.list_role_tags(RoleName=role)["Tags"]}
            assert not [key for key in tags if "runas" in key.lower().replace("_", "")]
            assert "news" not in tags.values()


def test_the_starter_is_written_before_the_run_starts():
    """Read from the source: a node of the run must never be able to call while the row
    says nobody started it."""
    from pipelines.workers.deploy_pipeline import handler

    source = inspect.getsource(handler.test_pipeline)
    assert source.index("record_run_starter(") < source.index("start_execution(")


class TestTheRepositoryWrite:
    def test_it_creates_the_row_once_and_keeps_the_first_starter(self):
        with mock_aws():
            env = build_deploy_env(["send-email"])
            repo = env.execution_repo
            repo.record_run_starter(TENANT, "e1", PIPELINE, "user-alice")
            repo.record_run_starter(TENANT, "e1", PIPELINE, "user-bob")
            row = _row(env, "e1")
            assert row["started_by_user_id"] == "user-alice"
            assert (row["execution_id"], row["pipeline_id"], row["tenant_id"]) == (
                "e1",
                PIPELINE,
                TENANT,
            )
            assert repo.execution_exists(TENANT, "e1") is True
