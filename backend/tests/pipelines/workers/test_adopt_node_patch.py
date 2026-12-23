"""Automatic patch adoption for deployed pipelines (R14)."""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TABLE = "test-pipelines-adopt"


def _create_table() -> None:
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _node(instance_id: str, node_type: str, version: str, version_range: str | None = None):
    from domain.models import ExecutionPattern, NodeCategory, NodeConfig

    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=instance_id,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        version=version,
        version_range=version_range,
    )


def _seed(tenant: str, pipeline_id: str, nodes, *, status="deployed", auto_adopt=True):
    from domain.models import DeploymentStatus, Pipeline, PipelineConfiguration, PipelineSettings
    from infra.repositories import PipelineRepository

    repo = PipelineRepository(TABLE)
    repo.create(
        tenant,
        Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=tenant,
            name=pipeline_id,
            description="",
            active=True,
            status=DeploymentStatus(status),
            configuration=PipelineConfiguration(nodes=nodes, edges=[], settings=PipelineSettings()),
            version_token="tok-1",
            auto_adopt_patches=auto_adopt,
        ),
    )
    return repo


def _sqs_event(
    node_id: str, version: str, detail_type: str = "NodeCreated", message_id: str = "m1"
):
    return {
        "Records": [
            {
                "messageId": message_id,
                "body": json.dumps(
                    {
                        "detail-type": detail_type,
                        "source": "media-lake.nodes",
                        "detail": {"node_id": node_id, "version": version},
                    }
                ),
            }
        ]
    }


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("PIPELINES_TABLE", TABLE)
    monkeypatch.setenv(
        "DEPLOY_PIPELINE_FN_ARN", "arn:aws:lambda:us-east-1:123456789012:function:deploy"
    )


@mock_aws
def test_patch_in_range_is_adopted_on_every_instance_and_redeployed(env):
    _create_table()
    repo = _seed(
        "t1",
        "p1",
        [
            _node("n1", "s3-copy", "1.2.0", "~1.2.0"),
            _node("n2", "s3-copy", "1.2.0", "~1.2.0"),
            _node("n3", "delay", "1.0.0"),
        ],
    )
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        result = h.process(_sqs_event("s3-copy", "1.2.3"), repo=repo, table_name=TABLE)

    assert result["batchItemFailures"] == []
    assert [o["outcome"] for o in result["outcomes"]] == ["adopted"]
    after = repo.get("t1", "p1")
    assert [n.version for n in after.configuration.nodes] == ["1.2.3", "1.2.3", "1.0.0"]
    assert after.status.value == "initializing"  # lock taken, redeploy in flight
    assert after.current_version == 2
    history = repo.get_version("t1", "p1", 2)
    snap = json.loads(history["snapshot"])
    assert snap["trigger"] == "node_patch" and snap["from"] == "1.2.0" and snap["to"] == "1.2.3"
    invoke.assert_called_once()
    assert invoke.call_args.kwargs["node_type"] == "s3-copy"


@mock_aws
def test_minor_is_not_adopted(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "s3-copy", "1.2.0", "~1.2.0")])
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        result = h.process(_sqs_event("s3-copy", "1.3.0"), repo=repo, table_name=TABLE)
    assert [o["outcome"] for o in result["outcomes"]] == ["skipped_not_patch"]
    assert repo.get("t1", "p1").configuration.nodes[0].version == "1.2.0"
    invoke.assert_not_called()


@mock_aws
def test_opt_out_leaves_the_pipeline_alone(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "s3-copy", "1.2.0", "~1.2.0")], auto_adopt=False)
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        result = h.process(_sqs_event("s3-copy", "1.2.1"), repo=repo, table_name=TABLE)
    assert [o["outcome"] for o in result["outcomes"]] == ["skipped_opt_out"]
    invoke.assert_not_called()


@mock_aws
def test_hand_placed_node_without_a_recorded_range_takes_patches(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "delay", "1.0.0")])  # no version_range recorded
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke"):
        result = h.process(_sqs_event("delay", "1.0.4"), repo=repo, table_name=TABLE)
    assert [o["outcome"] for o in result["outcomes"]] == ["adopted"]
    assert repo.get("t1", "p1").configuration.nodes[0].version_range == "~1.0.0"


@mock_aws
def test_non_deployed_pipelines_are_ignored(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "s3-copy", "1.2.0", "~1.2.0")], status="draft")
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        result = h.process(_sqs_event("s3-copy", "1.2.1"), repo=repo, table_name=TABLE)
    assert result["outcomes"] == []
    invoke.assert_not_called()


@mock_aws
def test_two_patches_released_together_are_both_adopted(env):
    """The first adoption redeploys the pipeline; the second release finds it
    mid-deploy. It used to be skipped silently and for good; it is now retried
    and adopted once the redeploy has finished."""
    _create_table()
    repo = _seed(
        "t1",
        "p1",
        [_node("n1", "s3-copy", "1.2.0", "~1.2.0"), _node("n2", "delay", "1.0.0", "~1.0.0")],
    )
    from pipelines.workers.adopt_node_patch import handler as h

    batch = {
        "Records": [
            *_sqs_event("s3-copy", "1.2.1", message_id="m-copy")["Records"],
            *_sqs_event("delay", "1.0.1", message_id="m-delay")["Records"],
        ]
    }
    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        first = h.process(batch, repo=repo, table_name=TABLE)
    assert [o["outcome"] for o in first["outcomes"]] == ["adopted", "retry_deploying"]
    assert first["batchItemFailures"] == [{"itemIdentifier": "m-delay"}]
    assert invoke.call_count == 1

    # The redeploy finishes; SQS redelivers the second release.
    repo.update_status("t1", "p1", "deployed")
    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        second = h.process(
            _sqs_event("delay", "1.0.1", message_id="m-delay"), repo=repo, table_name=TABLE
        )
    assert [o["outcome"] for o in second["outcomes"]] == ["adopted"]
    assert second["batchItemFailures"] == []
    assert [n.version for n in repo.get("t1", "p1").configuration.nodes] == ["1.2.1", "1.0.1"]


@mock_aws
def test_a_release_arriving_mid_deploy_is_retried(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "s3-copy", "1.2.0", "~1.2.0")], status="building_asl")
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        result = h.process(
            _sqs_event("s3-copy", "1.2.1", message_id="m-9"), repo=repo, table_name=TABLE
        )
    assert [o["outcome"] for o in result["outcomes"]] == ["retry_deploying"]
    assert result["batchItemFailures"] == [{"itemIdentifier": "m-9"}]
    invoke.assert_not_called()
    assert repo.get("t1", "p1").configuration.nodes[0].version == "1.2.0"


@mock_aws
def test_a_deploy_in_progress_does_not_delay_a_release_it_does_not_use(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "delay", "1.0.0")], status="initializing")
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        result = h.process(_sqs_event("s3-copy", "1.2.1"), repo=repo, table_name=TABLE)
    assert result == {"batchItemFailures": [], "outcomes": []}
    invoke.assert_not_called()


@mock_aws
def test_lock_conflict_is_a_batch_item_failure_for_retry(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "s3-copy", "1.2.0", "~1.2.0")])
    from pipelines.workers.adopt_node_patch import handler as h

    # Simulate a concurrent deploy that rotated the token after we read the row.
    boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).update_item(
        Key={"PK": "TENANT#t1", "SK": "PIPELINE#p1"},
        UpdateExpression="SET version_token = :t",
        ExpressionAttributeValues={":t": "someone-else"},
    )
    original_get = repo.get

    def stale_get(tenant_id, pipeline_id):
        p = original_get(tenant_id, pipeline_id)
        p.version_token = "tok-1"  # our stale read
        return p

    with (
        patch.object(repo, "get", side_effect=stale_get),
        patch.object(h, "_deploy_lambda_invoke") as invoke,
    ):
        result = h.process(
            _sqs_event("s3-copy", "1.2.1", message_id="msg-7"), repo=repo, table_name=TABLE
        )
    assert result["batchItemFailures"] == [{"itemIdentifier": "msg-7"}]
    assert [o["outcome"] for o in result["outcomes"]] == ["retry_locked"]
    invoke.assert_not_called()
    assert original_get("t1", "p1").configuration.nodes[0].version == "1.2.0"


@mock_aws
def test_invoke_failure_reverts_the_pin(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "s3-copy", "1.2.0", "~1.2.0")])
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke", side_effect=RuntimeError("lambda down")):
        result = h.process(_sqs_event("s3-copy", "1.2.1"), repo=repo, table_name=TABLE)
    assert [o["outcome"] for o in result["outcomes"]] == ["reverted_invoke_failed"]
    after = repo.get("t1", "p1")
    assert after.configuration.nodes[0].version == "1.2.0"
    assert after.status.value == "deployed"
    assert result["batchItemFailures"] == []  # not retried for this version
    # History: the attempt and the revert, in that order, both attributed.
    attempt = json.loads(repo.get_version("t1", "p1", 2)["snapshot"])
    revert = json.loads(repo.get_version("t1", "p1", 3)["snapshot"])
    assert attempt["trigger"] == "node_patch" and attempt["outcome"] == "adopted"
    assert revert["trigger"] == "node_patch" and revert["outcome"] == "reverted_invoke_failed"
    assert revert["from"] == "1.2.1" and revert["to"] == "1.2.0"
    assert "lambda down" in revert["reason"]
    assert revert["nodes"][0]["version"] == "1.2.0"
    assert after.current_version == 3


@mock_aws
def test_idempotent_when_already_at_the_new_version(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "s3-copy", "1.2.3", "~1.2.0")])
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke") as invoke:
        result = h.process(_sqs_event("s3-copy", "1.2.3"), repo=repo, table_name=TABLE)
    assert [o["outcome"] for o in result["outcomes"]] == ["skipped_same"]
    invoke.assert_not_called()


def test_only_node_events_are_parsed():
    from pipelines.workers.adopt_node_patch.handler import _node_events

    event = {
        "Records": [
            {
                "messageId": "a",
                "body": json.dumps(
                    {"detail-type": "NodeCreated", "detail": {"node_id": "x", "version": "1.0.1"}}
                ),
            },
            {
                "messageId": "b",
                "body": json.dumps(
                    {
                        "detail-type": "NodePresetCreated",
                        "detail": {"node_id": "x", "version": "1.0.1"},
                    }
                ),
            },
            {"messageId": "c", "body": "not json"},
        ]
    }
    assert _node_events(event) == [("a", "x", "1.0.1")]
    assert os.environ is not None


def test_re_announced_versions_are_not_a_release():
    """The seeder emits NodeUpdated for every shipped version on every deploy."""
    from pipelines.workers.adopt_node_patch.handler import _node_events

    def body(written):
        return json.dumps(
            {
                "detail-type": "NodeUpdated",
                "detail": {"node_id": "x", "version": "1.0.1", "version_written": written},
            }
        )

    event = {
        "Records": [
            {"messageId": "a", "body": body(False)},
            {"messageId": "b", "body": body(True)},
            {
                "messageId": "c",
                "body": json.dumps(
                    {"detail-type": "NodeUpdated", "detail": {"node_id": "x", "version": "1.0.1"}}
                ),
            },
        ]
    }
    # An absent flag (API-published versions, older producers) still counts as a release.
    assert _node_events(event) == [("b", "x", "1.0.1"), ("c", "x", "1.0.1")]


@mock_aws
def test_unreadable_pin_skips_that_pipeline_instead_of_failing_the_fleet(env):
    _create_table()
    repo = _seed("t1", "p1", [_node("n1", "s3-copy", "latest")])
    _seed("t1", "p2", [_node("n1", "s3-copy", "1.2.0", "~1.2.0")])
    from pipelines.workers.adopt_node_patch import handler as h

    with patch.object(h, "_deploy_lambda_invoke"):
        result = h.process(_sqs_event("s3-copy", "1.2.3"), repo=repo, table_name=TABLE)

    by_pipeline = {o["pipeline_id"]: o["outcome"] for o in result["outcomes"]}
    assert by_pipeline == {"p1": "skipped_not_patch", "p2": "adopted"}
    assert result["batchItemFailures"] == []
