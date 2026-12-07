"""Tests for the deployment-system additions to :class:`PipelineRepository`.

Covers the optimistic-lock + manifest persistence methods added by the
pipeline-system-implementation spec:

* :meth:`PipelineRepository.conditional_update_status`
* :meth:`PipelineRepository.finalize_deployment`
* :meth:`PipelineRepository.clear_deployment`

Covers:
    * Only one concurrent
      ``conditional_update_status`` call wins the race.
    * Conditional expression enforces both
      ``status`` and ``version_token``.
    * ``clear_deployment`` nulls
      out every deployment-system field and rotates the version token.
    * ``finalize_deployment`` writes status,
      token, manifest, ARNs, and lambda_arns atomically in one call.
"""

from __future__ import annotations

import json
import uuid

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

PIPELINES_TABLE = "test-pipelines"
TENANT = "tenant-a"
PIPELINE = "pipe-001"


def _create_pipelines_table() -> None:
    """Create a pipelines table matching the real schema (PK/SK + GSI2)."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=PIPELINES_TABLE,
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
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _seed_pipeline(status: str, version_token: str) -> None:
    """Put a pipeline row into the moto-backed table with given status+token."""
    from domain.models import (
        DeploymentStatus,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )
    from infra.repositories import PipelineRepository

    repo = PipelineRepository(PIPELINES_TABLE)
    pipeline = Pipeline(
        pipeline_id=PIPELINE,
        tenant_id=TENANT,
        name="test",
        description="",
        active=False,
        status=DeploymentStatus(status),
        configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
        version_token=version_token,
    )
    repo.create(TENANT, pipeline)


def _get_item() -> dict:
    """Fetch the raw DynamoDB item for the seeded pipeline."""
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(PIPELINES_TABLE)
    resp = table.get_item(Key={"PK": f"TENANT#{TENANT}", "SK": f"PIPELINE#{PIPELINE}"})
    return resp["Item"]


class TestConditionalUpdateStatus:
    """Coverage for :meth:`conditional_update_status`."""

    def test_matching_token_and_status_succeeds(self) -> None:
        """Happy path — both conditions satisfied, status transitions."""
        with mock_aws():
            _create_pipelines_table()
            token = str(uuid.uuid4())
            _seed_pipeline("initializing", token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            repo.conditional_update_status(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                expected_token=token,
                expected_status="initializing",
                new_status="provisioning",
            )
            assert _get_item()["status"] == "provisioning"
            # Token preserved when new_version_token is None.
            assert _get_item()["version_token"] == token

    def test_stale_token_raises_conditional_check_failed(self) -> None:
        """Stale token mismatch raises the typed repository exception."""
        with mock_aws():
            _create_pipelines_table()
            token = str(uuid.uuid4())
            _seed_pipeline("initializing", token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            with pytest.raises(repo.ConditionalCheckFailed):
                repo.conditional_update_status(
                    tenant_id=TENANT,
                    pipeline_id=PIPELINE,
                    expected_token="00000000-0000-0000-0000-000000000000",
                    expected_status="initializing",
                    new_status="provisioning",
                )

    def test_wrong_status_raises_conditional_check_failed(self) -> None:
        """Status mismatch raises the typed repository exception."""
        with mock_aws():
            _create_pipelines_table()
            token = str(uuid.uuid4())
            _seed_pipeline("draft", token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            with pytest.raises(repo.ConditionalCheckFailed):
                repo.conditional_update_status(
                    tenant_id=TENANT,
                    pipeline_id=PIPELINE,
                    expected_token=token,
                    expected_status="initializing",
                    new_status="provisioning",
                )

    def test_new_version_token_rotates_atomically(self) -> None:
        """Supplying ``new_version_token`` rotates it in the same UpdateItem."""
        with mock_aws():
            _create_pipelines_table()
            old_token = str(uuid.uuid4())
            new_token = str(uuid.uuid4())
            _seed_pipeline("initializing", old_token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            repo.conditional_update_status(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                expected_token=old_token,
                expected_status="initializing",
                new_status="provisioning",
                new_version_token=new_token,
            )
            item = _get_item()
            assert item["status"] == "provisioning"
            assert item["version_token"] == new_token


class TestOptimisticLockRace:
    """concurrent lock acquisition elects exactly one winner.

    The guarantee is DynamoDB's, and that is exactly what makes it hard to test
    here: this suite runs against moto, whose ``ConditionExpression`` evaluation is
    not atomic across threads. Two threads can each pass the condition check before
    either writes, so a threaded race tests the mock rather than the repository —
    and it did, flakily, failing under CI load with ``got [True, True]`` while
    passing every time locally.

    So the property is asserted in the two halves that CAN hold deterministically:

    1. contention is REFUSED — a second attempt against the same expected token
       loses, which is the observable behaviour a loser sees;
    2. the write actually carries the ``ConditionExpression`` that delegates
       atomicity to DynamoDB, which is the part a mock can never prove and the part
       that would silently break if the condition were dropped.
    """

    def test_a_second_acquirer_with_the_same_expected_token_loses(self) -> None:
        """

        Both callers believe the pipeline is ``initializing`` under the same token.
        Exactly one transition succeeds; the other gets
        :class:`PipelineRepository.ConditionalCheckFailed`.
        """
        with mock_aws():
            _create_pipelines_table()
            token = str(uuid.uuid4())
            _seed_pipeline("initializing", token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)

            def acquire() -> bool:
                try:
                    repo.conditional_update_status(
                        tenant_id=TENANT,
                        pipeline_id=PIPELINE,
                        expected_token=token,
                        expected_status="initializing",
                        new_status="provisioning",
                    )
                    return True
                except repo.ConditionalCheckFailed:
                    return False

            results = [acquire(), acquire()]

            assert results == [True, False], f"expected exactly one winner, got {results}"
            assert _get_item()["status"] == "provisioning"

    def test_the_transition_is_guarded_by_a_condition_expression(self) -> None:
        """The atomicity is DynamoDB's, so assert the guard is actually sent.

        This is the half no in-process mock can demonstrate. Without it, dropping
        the ``ConditionExpression`` would leave every functional test green while
        two concurrent deploys both acquired the lock in production.
        """
        from unittest.mock import MagicMock

        from infra.repositories import PipelineRepository

        repo = PipelineRepository(PIPELINES_TABLE)
        table = MagicMock()
        repo._table = table

        repo.conditional_update_status(
            tenant_id=TENANT,
            pipeline_id=PIPELINE,
            expected_token="tok-1",
            expected_status="initializing",
            new_status="provisioning",
        )

        kwargs = table.update_item.call_args.kwargs
        condition = kwargs["ConditionExpression"]
        # Both halves of the guard: the status the caller believes, and the token it
        # believes. Either one alone lets a stale caller through.
        assert "#status = :expected_status" in condition
        assert "#version_token_cond = :expected_token" in condition
        assert kwargs["ExpressionAttributeValues"][":expected_status"] == "initializing"
        assert kwargs["ExpressionAttributeValues"][":expected_token"] == "tok-1"
        assert kwargs["ExpressionAttributeNames"]["#version_token_cond"] == "version_token"


class TestFinalizeDeployment:
    """Coverage for :meth:`finalize_deployment`."""

    def test_writes_status_token_manifest_and_arns(self) -> None:
        """Manifest, SFN ARN, lambda ARNs, status, and token are all persisted."""
        with mock_aws():
            _create_pipelines_table()
            initial_token = str(uuid.uuid4())
            _seed_pipeline("provisioning", initial_token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            new_token = str(uuid.uuid4())
            manifest = {"iam_role_arn": "arn:iam:role/x", "lambdas": {}, "triggers": {}}
            repo.finalize_deployment(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                status="deployed",
                version_token=new_token,
                resource_manifest=manifest,
                state_machine_arn="arn:sfn:abc",
                lambda_arns={"email": "arn:lambda:email"},
            )

            item = _get_item()
            assert item["status"] == "deployed"
            assert item["version_token"] == new_token
            assert item["state_machine_arn"] == "arn:sfn:abc"
            assert item["lambda_arns"] == {"email": "arn:lambda:email"}
            # Manifest serialised as a JSON string (consistent with the
            # write-side encoding in ``_pipeline_to_item``).
            assert json.loads(item["resource_manifest"]) == manifest

    def test_writes_active_true_when_provided(self) -> None:
        """Passing active=True persists the active flag on the row."""
        with mock_aws():
            _create_pipelines_table()
            initial_token = str(uuid.uuid4())
            _seed_pipeline("provisioning", initial_token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            new_token = str(uuid.uuid4())
            manifest = {"iam_role_arn": "arn:iam:role/x", "lambdas": {}, "triggers": {}}
            repo.finalize_deployment(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                status="deployed",
                version_token=new_token,
                resource_manifest=manifest,
                state_machine_arn="arn:sfn:abc",
                lambda_arns={},
                active=True,
            )

            item = _get_item()
            assert item["active"] is True

    def test_writes_active_false_when_disabled(self) -> None:
        """Passing active=False persists active=False on the row (buffering pipeline)."""
        with mock_aws():
            _create_pipelines_table()
            initial_token = str(uuid.uuid4())
            _seed_pipeline("provisioning", initial_token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            new_token = str(uuid.uuid4())
            manifest = {"iam_role_arn": "arn:iam:role/x", "lambdas": {}, "triggers": {}}
            repo.finalize_deployment(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                status="deployed",
                version_token=new_token,
                resource_manifest=manifest,
                state_machine_arn="arn:sfn:abc",
                lambda_arns={},
                active=False,
            )

            item = _get_item()
            assert item["active"] is False

    def test_omitting_active_leaves_row_unchanged(self) -> None:
        """When active is not passed, the existing active attribute is untouched."""
        with mock_aws():
            _create_pipelines_table()
            initial_token = str(uuid.uuid4())
            # _seed_pipeline creates the row with active=False by default.
            _seed_pipeline("provisioning", initial_token)

            from infra.repositories import PipelineRepository

            repo = PipelineRepository(PIPELINES_TABLE)
            new_token = str(uuid.uuid4())
            manifest = {"iam_role_arn": "arn:iam:role/x", "lambdas": {}, "triggers": {}}
            # Manually set active=True on the seeded item so we can verify it isn't changed.
            table = repo._table
            table.update_item(
                Key={"PK": f"TENANT#{TENANT}", "SK": f"PIPELINE#{PIPELINE}"},
                UpdateExpression="SET active = :v",
                ExpressionAttributeValues={":v": True},
            )

            repo.finalize_deployment(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                status="deployed",
                version_token=new_token,
                resource_manifest=manifest,
                state_machine_arn="arn:sfn:abc",
                lambda_arns={},
                # active omitted intentionally
            )

            item = _get_item()
            # The active flag written manually above must be unchanged.
            assert item["active"] is True


class TestClearDeployment:
    """``clear_deployment`` nulls out every deployment field."""

    def test_clears_manifest_arns_and_error(self) -> None:
        """Clearing a deployment resets the manifest, ARNs and error."""
        with mock_aws():
            _create_pipelines_table()
            # Seed a record that looks like a deployed pipeline with manifest
            # and an earlier deployment error hanging around.
            from domain.models import (
                DeploymentStatus,
                Pipeline,
                PipelineConfiguration,
                PipelineSettings,
            )
            from infra.repositories import PipelineRepository

            initial_token = str(uuid.uuid4())
            repo = PipelineRepository(PIPELINES_TABLE)
            pipeline = Pipeline(
                pipeline_id=PIPELINE,
                tenant_id=TENANT,
                name="test",
                description="",
                active=False,
                status=DeploymentStatus.DELETING,
                configuration=PipelineConfiguration(
                    nodes=[], edges=[], settings=PipelineSettings()
                ),
                state_machine_arn="arn:sfn:abc",
                lambda_arns={"email": "arn:lambda:email"},
                version_token=initial_token,
                deployment_error={"code": "PIPE_CLEANUP_PARTIAL", "message": "x"},
                resource_manifest={"iam_role_arn": "arn:iam:role/x"},
            )
            repo.create(TENANT, pipeline)

            new_token = str(uuid.uuid4())
            repo.clear_deployment(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                new_status="deleted",
                new_version_token=new_token,
            )

            item = _get_item()
            assert item["status"] == "deleted"
            assert item["version_token"] == new_token
            assert "state_machine_arn" not in item
            assert "lambda_arns" not in item
            assert "resource_manifest" not in item
            assert "deployment_error" not in item
