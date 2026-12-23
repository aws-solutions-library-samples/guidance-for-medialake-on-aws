"""Pipeline-state IAM: per-pipeline partitions, read-only trigger rows, no Scan."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from domain import state_keys as k
from infra.policy_size import PIPELINE_INLINE_POLICY_BUDGET_CHARS, check_policy_size
from infra.provisioner import PipelineProvisioner, StateGrant

TENANT, PIPELINE = "tenant-a", "8f0c2d1e-5b7a-4c3e-9d2f-1a2b3c4d5e6f"
BUCKET = "mlake-dev-runtime-data-1234567-ap-southeast-2"


def _provisioner() -> PipelineProvisioner:
    provisioner = PipelineProvisioner(
        region="us-east-1",
        account_id="123456789012",
        sfn_client=MagicMock(),
        lambda_client=MagicMock(),
        iam_client=MagicMock(),
        sqs_client=MagicMock(),
        events_client=MagicMock(),
        s3_client=MagicMock(),
        logs_client=MagicMock(),
        permissions_boundary_arn="arn:aws:iam::123456789012:policy/boundary",
        resource_prefix="mlake",
        environment="dev",
        runtime_data_bucket=BUCKET,
        derived_bucket="mlake-dev-derived-1234567-ap-southeast-2",
        # The real shape (PipelinesServiceStack), so the size budget is measured honestly.
        platform_bucket_template="arn:aws:s3:::mlake-dev-{name}-1234567-*",
    )
    provisioner._iam.create_role.return_value = {
        "Role": {"Arn": "arn:aws:iam::123456789012:role/r"}
    }
    return provisioner


def _policy(state: StateGrant | None, node_types=None) -> dict:
    provisioner = _provisioner()
    provisioner.create_iam_role(PIPELINE, tenant_id=TENANT, node_types=node_types, state=state)
    return json.loads(provisioner._iam.put_role_policy.call_args.kwargs["PolicyDocument"])


def _by_sid(policy: dict) -> dict[str, dict]:
    return {stmt["Sid"]: stmt for stmt in policy["Statement"]}


def _actions(policy: dict) -> set[str]:
    out: set[str] = set()
    for stmt in policy["Statement"]:
        action = stmt.get("Action", [])
        out.update(action if isinstance(action, list) else [action])
    return out


def test_state_argument_is_required():
    """A caller that forgets the grant fails at the call site, not silently at runtime."""
    with pytest.raises(TypeError):
        _provisioner().create_iam_role(PIPELINE, tenant_id=TENANT)  # type: ignore[call-arg]


def test_no_state_means_no_state_statements():
    sids = set(_by_sid(_policy(None)))
    assert not sids & {
        "PipelineStateReadWrite",
        "PipelineTriggerStateRead",
        "PipelineStateOverflow",
        "PipelineStateOverflowList",
    }


@pytest.mark.parametrize("partitions", [1, 8, 16])
def test_state_statements_name_exact_partition_values(partitions):
    sids = _by_sid(_policy(StateGrant(TENANT, PIPELINE, partitions)))
    rw = sids["PipelineStateReadWrite"]
    keys = rw["Condition"]["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]
    assert keys == [f"TENANT#{TENANT}#PIPE#{PIPELINE}#STATE#{s}" for s in range(partitions)]
    assert keys == k.state_pks(TENANT, PIPELINE, partitions)
    assert not any("*" in key for key in keys)
    assert sorted(rw["Action"]) == [
        "dynamodb:DeleteItem",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:Query",
        "dynamodb:UpdateItem",
    ]
    trig = sids["PipelineTriggerStateRead"]
    assert sorted(trig["Action"]) == ["dynamodb:GetItem", "dynamodb:Query"]
    assert trig["Condition"]["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"] == [
        k.trigger_pk(TENANT, PIPELINE)
    ]
    assert sids["PipelineStateOverflow"]["Resource"] == (
        f"arn:aws:s3:::{BUCKET}/pipeline-state/{TENANT}/{PIPELINE}/*"
    )
    assert sids["PipelineStateOverflowList"]["Condition"] == {
        "StringLike": {"s3:prefix": [f"pipeline-state/{TENANT}/{PIPELINE}/*"]}
    }


def test_no_scan_batch_partiql_or_transactions_anywhere():
    actions = _actions(_policy(StateGrant(TENANT, PIPELINE, 16), node_types={"face-detect"}))
    forbidden = {
        "dynamodb:Scan",
        "dynamodb:BatchGetItem",
        "dynamodb:BatchWriteItem",
        "dynamodb:ConditionCheckItem",
        "dynamodb:TransactWriteItems",
        "dynamodb:TransactGetItems",
        "dynamodb:PartiQLSelect",
        "dynamodb:*",
    }
    assert not actions & forbidden


def test_another_pipeline_and_tenant_are_outside_the_grant():
    sids = _by_sid(_policy(StateGrant(TENANT, PIPELINE, 8)))
    granted = set(
        sids["PipelineStateReadWrite"]["Condition"]["ForAllValues:StringEquals"][
            "dynamodb:LeadingKeys"
        ]
    )
    assert k.state_pk(TENANT, "other-pipeline", 0) not in granted
    assert k.state_pk("tenant-b", PIPELINE, 0) not in granted
    assert k.trigger_pk(TENANT, PIPELINE) not in granted  # trigger rows are read-only


def test_policy_with_every_capability_fits_the_inline_budget():
    """IAM caps a role's aggregate inline policy at 10,240 characters (whitespace
    excluded); the budget is 9,000 so a later statement has margin."""
    policy = _provisioner().build_pipeline_execution_policy(
        TENANT,
        node_types={"face-detect", "face-identify", "face-index-write"},
        state=StateGrant(TENANT, PIPELINE, 16),
    )
    compact = json.dumps(policy, separators=(",", ":"))
    assert "rekognition:" in compact  # the heavy capability really is in
    size = check_policy_size(policy)
    print(f"PipelineExecutionPolicy worst case: {size} of {PIPELINE_INLINE_POLICY_BUDGET_CHARS}")


def test_trigger_role_is_confined_to_its_tenants_trigger_partitions():
    policy = _provisioner()._build_trigger_role_policy(
        tenant_id=TENANT,
        executions_table="mlake-dev-pipeline-executions",
        pipelines_table="mlake-dev-pipelines",
        trigger_state_table="mlake-dev-pipeline-trigger-state",
    )
    stmt = _by_sid(policy)["TriggerState"]
    # The exact tenant partition holds the start-admission ledger (SK=CONC#…); it
    # has no wildcard, so a #STATE partition stays out of reach.
    assert stmt["Condition"] == {
        "ForAllValues:StringLike": {
            "dynamodb:LeadingKeys": [f"TENANT#{TENANT}#PIPE#*#TRIG", f"TENANT#{TENANT}"]
        }
    }
    assert "dynamodb:Scan" not in stmt["Action"]
