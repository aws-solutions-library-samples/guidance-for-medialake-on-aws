"""Tests for the KMS-grant self-heal on IAM RoleId change.

Node Lambda env vars are encrypted with the managed ``aws/lambda`` key; Lambda
mints the decrypt grant per-function against the execution role's RoleId and
re-mints it only on ``create_function``. If the role is deleted+recreated (same
name, new RoleId), an update-only redeploy leaves the node unable to decrypt its
env vars. The deploy worker records the RoleId in the manifest and, when it
changes, reroutes every existing node Lambda through delete+recreate so the
grant is re-minted.
"""

from __future__ import annotations

from domain.incremental import ResourceDiff
from domain.models import ExecutionPattern, NodeCategory, NodeConfig

from pipelines.domain.resource_manifest import ResourceManifest
from pipelines.workers.deploy_pipeline.handler import (
    _force_recreate_lambdas_for_grant_remint,
)


def _node(instance_id: str, alias: str) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="send-email",
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
    )


# ---------------------------------------------------------------------------
# Manifest round-trips the RoleId
# ---------------------------------------------------------------------------


def test_manifest_round_trips_iam_role_id():
    m = ResourceManifest(iam_role_arn="arn:aws:iam::1:role/r", iam_role_id="AROAEXAMPLE123")
    restored = ResourceManifest.from_dict(m.to_dict())
    assert restored.iam_role_id == "AROAEXAMPLE123"


def test_legacy_manifest_without_role_id_defaults_empty():
    old = {"iam_role_arn": "arn:aws:iam::1:role/r", "sfn_arn": "arn:sfn"}
    restored = ResourceManifest.from_dict(old)
    assert restored.iam_role_id == ""


# ---------------------------------------------------------------------------
# _force_recreate_lambdas_for_grant_remint
# ---------------------------------------------------------------------------


def test_unchanged_lambda_rerouted_to_delete_and_create():
    node = _node("n1", "a")
    diff = ResourceDiff(lambdas_unchanged={"n1": "arn:aws:lambda:::function:f1"})

    delete_first = _force_recreate_lambdas_for_grant_remint(diff, [node])

    # The node's existing function must be deleted first…
    assert delete_first == {"n1": "arn:aws:lambda:::function:f1"}
    # …and it is now slated for a fresh create (not left in unchanged).
    assert [n.instance_id for n in diff.lambdas_to_create] == ["n1"]
    assert diff.lambdas_unchanged == {}


def test_update_buckets_consolidated_into_create():
    n1, n2 = _node("n1", "a"), _node("n2", "b")
    diff = ResourceDiff(
        lambdas_to_update_code={"n1": "s3://bucket/n1.zip"},
        lambdas_to_update_config={"n2": {"FOO": "bar"}},
    )

    delete_first = _force_recreate_lambdas_for_grant_remint(diff, [n1, n2])

    # No ARNs are known for update-bucket nodes here, so nothing to pre-delete,
    # but both are moved to create and cleared from the update buckets.
    assert delete_first == {}
    created = {n.instance_id for n in diff.lambdas_to_create}
    assert created == {"n1", "n2"}
    assert diff.lambdas_to_update_code == {}
    assert diff.lambdas_to_update_config == {}


def test_already_creating_node_not_duplicated():
    node = _node("n1", "a")
    diff = ResourceDiff(lambdas_to_create=[node])

    delete_first = _force_recreate_lambdas_for_grant_remint(diff, [node])

    assert delete_first == {}
    # Still exactly one create entry — not duplicated.
    assert [n.instance_id for n in diff.lambdas_to_create] == ["n1"]


def test_forces_work_on_an_otherwise_noop_diff():
    """A RoleId change on an otherwise-unchanged pipeline must produce work."""
    node = _node("n1", "a")
    diff = ResourceDiff(lambdas_unchanged={"n1": "arn:aws:lambda:::function:f1"})
    assert diff.has_changes is False

    _force_recreate_lambdas_for_grant_remint(diff, [node])

    assert diff.has_changes is True
