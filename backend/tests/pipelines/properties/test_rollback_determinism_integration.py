"""End-to-end moto test for :func:`deploy_pipeline` rollback ordering.


Unit-level coverage of the :class:`ResourceTracker` LIFO guarantee
lives in ``backend/tests/pipelines/infra/test_resource_tracker.py``.
This file takes the additional step of
wiring the tracker into the real Deploy Lambda flow and asserting that
failures mid-provisioning still produce LIFO rollback ordering in the
observable boto3 call sequence.

Note on parallelism — :func:`provision_lambdas_parallel` uses a
:class:`ThreadPoolExecutor`, so successful ``create_node_lambda`` calls
complete in non-deterministic order.  The tracker registers them as
futures resolve, so the relevant invariant is *reverse of track-order*,
not reverse of creation-order.  The tests below assert:

* **Rollback order is strict reverse of track order** — deletions
  observed during ``rollback_all()`` mirror the tracker's registration
  sequence in reverse.
* **Failures inside rollback don't halt subsequent deletions** — if one
  mid-rollback delete raises a non-suppressed error, the remaining
  rollbacks still run and every registered Lambda has a deletion
  attempt.

"""

from __future__ import annotations

import sys
import threading
import uuid
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


TENANT = "tenant-rollback"
PIPELINE = "pipe-rollback-001"


def _build_pipeline_with_n_lambdas(n: int):
    """Return ``(nodes, edges)`` for a trigger + ``n`` action nodes."""
    from tests.pipelines._deploy_env import (
        make_action_node,
        make_edge,
        make_trigger_node,
    )

    nodes = [make_trigger_node("n_trigger")]
    nodes.extend(
        make_action_node(f"n_act_{i:02x}", alias=f"act_{i}", node_type="send-email")
        for i in range(n)
    )
    edges = [make_edge("e_t", "n_trigger", nodes[1].instance_id)]
    for i in range(1, n):
        edges.append(make_edge(f"e_{i}", nodes[i].instance_id, nodes[i + 1].instance_id))
    return nodes, edges


class TestRollbackDeterminismEndToEnd:
    """Rollback ordering + continue-on-error in the full Deploy Lambda flow."""

    def test_rollback_order_is_strict_reverse_of_track_order(self) -> None:
        """End-to-end.

        A thread-safe counter ensures exactly 5 creations succeed before
        the 6th raises.  Record the ARNs the tracker sees in registration
        order by wrapping ``tracker.track`` and compare against the
        observable delete-order to assert strict LIFO.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import DeployError, deploy_pipeline
            from tests.pipelines._deploy_env import build_deploy_env, make_pipeline

            env = build_deploy_env(["send-email"])
            nodes, edges = _build_pipeline_with_n_lambdas(6)
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="initializing",
                version_token=token,
                nodes=nodes,
                edges=edges,
            )
            env.repo.create(TENANT, pipeline)

            # Thread-safe counter for deterministic "first 5 succeed" semantics.
            lock = threading.Lock()
            create_attempts = [0]
            original_create = env.provisioner.create_node_lambda

            def counting_create(pipeline_id, node, role_arn, s3_uri, *args, **kwargs):
                with lock:
                    n = create_attempts[0]
                    create_attempts[0] = n + 1
                if n >= 5:
                    raise ClientError(
                        error_response={
                            "Error": {"Code": "InternalFailure", "Message": "synthetic"},
                            "ResponseMetadata": {"HTTPStatusCode": 500},
                        },
                        operation_name="CreateFunction",
                    )
                return original_create(pipeline_id, node, role_arn, s3_uri)

            env.provisioner.create_node_lambda = counting_create

            # Intercept ``ResourceTracker.track`` to capture registration order.
            from infra.resource_tracker import ResourceTracker

            track_order: list[str] = []
            original_track = ResourceTracker.track

            def recording_track(self, resource_type, arn, delete_fn):
                if resource_type == "lambda":
                    track_order.append(arn)
                return original_track(self, resource_type, arn, delete_fn)

            ResourceTracker.track = recording_track

            # Record observable deletions.
            deleted_order: list[str] = []
            original_delete = env.provisioner._delete_lambda  # noqa: SLF001

            def recording_delete(arn: str) -> None:
                deleted_order.append(arn)
                return original_delete(arn)

            env.provisioner._delete_lambda = recording_delete

            try:
                with pytest.raises(DeployError):
                    deploy_pipeline(
                        {
                            "action": "deploy",
                            "pipeline_id": PIPELINE,
                            "tenant_id": TENANT,
                            "version_token": token,
                        },
                        repo=env.repo,
                        provisioner=env.provisioner,
                        sfn_gen=env.sfn_gen,
                        events_client=env.events_client,
                        node_definitions=env.node_definitions,
                    )
            finally:
                ResourceTracker.track = original_track

            # Exactly five Lambdas were tracked (the 6th never got an ARN).
            assert len(track_order) == 5, (
                f"Expected 5 tracked Lambda ARNs, got {len(track_order)}: {track_order}"
            )

            # Every tracked ARN was deleted exactly once.
            lambda_deletions = [a for a in deleted_order if a in set(track_order)]
            assert sorted(lambda_deletions) == sorted(track_order), (
                "Every tracked ARN must have exactly one observable deletion. "
                f"Tracked: {track_order} | Deletions (filtered): {lambda_deletions}"
            )

            # Deletions happen in strict reverse of track order.
            assert lambda_deletions == list(reversed(track_order)), (
                "Rollback must be strict LIFO of track order. "
                f"Track order: {track_order} | Delete order (filtered): {lambda_deletions}"
            )

            # Every Lambda is gone from moto's Lambda backend.
            lambda_client = boto3.client("lambda", region_name="us-east-1")
            for arn in track_order:
                with pytest.raises(ClientError) as exc_info:
                    lambda_client.get_function(FunctionName=arn)
                assert exc_info.value.response["Error"]["Code"] == "ResourceNotFoundException"

            # Pipeline is FAILED with a populated deployment_error.
            pipeline_after = env.repo.get(TENANT, PIPELINE)
            assert pipeline_after.status.value == "failed"
            assert pipeline_after.deployment_error is not None
            assert pipeline_after.deployment_error.get("code")

    def test_rollback_continues_when_intermediate_deletion_raises(self) -> None:
        """End-to-end.

        When one of the mid-rollback ``_delete_lambda`` calls raises a
        non-suppressed error, the remaining deletions still run, and the
        pipeline still lands in FAILED.
        """
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import DeployError, deploy_pipeline
            from tests.pipelines._deploy_env import build_deploy_env, make_pipeline

            env = build_deploy_env(["send-email"])
            nodes, edges = _build_pipeline_with_n_lambdas(5)
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="initializing",
                version_token=token,
                nodes=nodes,
                edges=edges,
            )
            env.repo.create(TENANT, pipeline)

            # First 4 creations succeed, 5th fails — triggers rollback.
            lock = threading.Lock()
            create_attempts = [0]
            original_create = env.provisioner.create_node_lambda

            def counting_create(pipeline_id, node, role_arn, s3_uri, *args, **kwargs):
                with lock:
                    n = create_attempts[0]
                    create_attempts[0] = n + 1
                if n >= 4:
                    raise ClientError(
                        error_response={
                            "Error": {"Code": "InternalFailure", "Message": "synthetic"},
                            "ResponseMetadata": {"HTTPStatusCode": 500},
                        },
                        operation_name="CreateFunction",
                    )
                return original_create(pipeline_id, node, role_arn, s3_uri)

            env.provisioner.create_node_lambda = counting_create

            # Capture track order so we can deterministically identify the
            # "middle" deletion to sabotage.
            from infra.resource_tracker import ResourceTracker

            track_order: list[str] = []
            original_track = ResourceTracker.track

            def recording_track(self, resource_type, arn, delete_fn):
                if resource_type == "lambda":
                    track_order.append(arn)
                return original_track(self, resource_type, arn, delete_fn)

            ResourceTracker.track = recording_track

            # Inject a failure on one specific mid-rollback deletion. We
            # can't know the track order until runtime, so we record the
            # deletion-order counter and fail the 2nd attempt.
            deletion_attempts: list[str] = []
            original_delete = env.provisioner._delete_lambda  # noqa: SLF001
            faked_arn_holder: list[str] = []

            def flaky_delete(arn: str) -> None:
                deletion_attempts.append(arn)
                if len(deletion_attempts) == 2:
                    faked_arn_holder.append(arn)
                    raise ClientError(
                        error_response={
                            "Error": {
                                "Code": "ServiceException",
                                "Message": "synthetic rollback failure",
                            },
                            "ResponseMetadata": {"HTTPStatusCode": 500},
                        },
                        operation_name="DeleteFunction",
                    )
                return original_delete(arn)

            env.provisioner._delete_lambda = flaky_delete

            try:
                with pytest.raises(DeployError):
                    deploy_pipeline(
                        {
                            "action": "deploy",
                            "pipeline_id": PIPELINE,
                            "tenant_id": TENANT,
                            "version_token": token,
                        },
                        repo=env.repo,
                        provisioner=env.provisioner,
                        sfn_gen=env.sfn_gen,
                        events_client=env.events_client,
                        node_definitions=env.node_definitions,
                    )
            finally:
                ResourceTracker.track = original_track

            # Four Lambdas were tracked.
            assert len(track_order) == 4, (
                f"Expected 4 tracked Lambda ARNs, got {len(track_order)}: {track_order}"
            )

            # Every tracked ARN had a deletion attempt despite the mid
            # failure.
            lambda_deletions = [a for a in deletion_attempts if a in set(track_order)]
            assert set(lambda_deletions) == set(track_order), (
                f"Every tracked ARN must have a deletion attempt. "
                f"Tracked: {set(track_order)} | Attempts (filtered): {set(lambda_deletions)}"
            )

            # The synthetic-failure ARN survives in moto; the other three
            # are gone.
            assert faked_arn_holder, "Expected the flaky delete to fire at least once"
            faked_arn = faked_arn_holder[0]

            lambda_client = boto3.client("lambda", region_name="us-east-1")
            survivors = []
            not_found = []
            for arn in track_order:
                try:
                    lambda_client.get_function(FunctionName=arn)
                    survivors.append(arn)
                except ClientError as exc:
                    assert exc.response["Error"]["Code"] == "ResourceNotFoundException"
                    not_found.append(arn)

            assert survivors == [faked_arn], (
                "Exactly one ARN (the one whose delete faked a failure) should survive. "
                f"Survivors: {survivors} | NotFound: {not_found}"
            )
            assert len(not_found) == len(track_order) - 1

            pipeline_after = env.repo.get(TENANT, PIPELINE)
            assert pipeline_after.status.value == "failed"
            assert pipeline_after.deployment_error is not None
