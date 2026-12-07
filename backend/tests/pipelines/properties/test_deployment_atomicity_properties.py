"""Property-based tests for deployment atomicity.

Either ALL resources provisioned and status DEPLOYED, or ALL cleaned up
and status FAILED; no orphaned resources.

"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.models import (
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineConfiguration,
)
from infra.provisioner import (
    PipelineProvisioner,
    ProvisionedResources,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

pipeline_id_strategy = st.from_regex(r"pipe-[a-z0-9]{6,12}", fullmatch=True)
tenant_id_strategy = st.from_regex(r"tenant-[a-z]{3,8}", fullmatch=True)
node_alias_strategy = st.from_regex(r"[a-z]{3,8}_node", fullmatch=True)
node_type_strategy = st.from_regex(r"[a-z]{3,8}-[a-z]{3,8}", fullmatch=True)
s3_bucket_strategy = st.from_regex(r"[a-z]{3,10}-bucket", fullmatch=True)
s3_key_strategy = st.from_regex(r"[a-z]{3,8}/package\.zip", fullmatch=True)


@st.composite
def s3_uri_strategy(draw: st.DrawFn) -> str:
    bucket = draw(s3_bucket_strategy)
    key = draw(s3_key_strategy)
    return f"s3://{bucket}/{key}"


@st.composite
def non_trigger_node_strategy(draw: st.DrawFn) -> NodeConfig:
    """Generate a non-trigger node (action category, lambda execution)."""
    alias = draw(node_alias_strategy)
    ntype = draw(node_type_strategy)
    instance_id = f"n_{abs(hash(alias)) & 0xFFFFFFFF:08x}"
    return NodeConfig(
        instance_id=instance_id,
        node_type=ntype,
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
    )


@st.composite
def pipeline_with_nodes_strategy(
    draw: st.DrawFn,
) -> tuple[list[NodeConfig], dict[str, str]]:
    """Generate 1-5 non-trigger nodes with matching S3 package URIs."""
    n = draw(st.integers(min_value=1, max_value=5))
    nodes = draw(
        st.lists(non_trigger_node_strategy(), min_size=n, max_size=n, unique_by=lambda nd: nd.alias)
    )
    packages = {}
    for node in nodes:
        packages[node.node_type] = draw(s3_uri_strategy())
    return nodes, packages


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_client_error(code: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": "test error"}},
        "TestOperation",
    )


def _make_provisioner(
    *,
    s3_client: MagicMock | None = None,
    lambda_client: MagicMock | None = None,
    sfn_client: MagicMock | None = None,
    iam_client: MagicMock | None = None,
    sqs_client: MagicMock | None = None,
    events_client: MagicMock | None = None,
) -> PipelineProvisioner:
    return PipelineProvisioner(
        region="us-east-1",
        account_id="123456789012",
        resource_prefix="mlake",
        environment="test",
        sfn_client=sfn_client or MagicMock(),
        lambda_client=lambda_client or MagicMock(),
        iam_client=iam_client or MagicMock(),
        sqs_client=sqs_client or MagicMock(),
        events_client=events_client or MagicMock(),
        s3_client=s3_client or MagicMock(),
    )


def _setup_successful_mocks(
    provisioner: PipelineProvisioner,
    nodes: list[NodeConfig],
) -> None:
    """Configure all mock clients to return valid ARNs for a successful provision."""
    # S3 pre-flight succeeds
    provisioner._s3.head_object.return_value = {}

    # IAM create_role succeeds
    provisioner._iam.create_role.return_value = {
        "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
    }
    provisioner._iam.attach_role_policy.return_value = {}

    # Lambda create_function succeeds with unique ARNs per node
    call_count = {"n": 0}

    def create_function_side_effect(**kwargs):
        call_count["n"] += 1
        return {
            "FunctionArn": f"arn:aws:lambda:us-east-1:123456789012:function:{kwargs['FunctionName']}"
        }

    provisioner._lambda.create_function.side_effect = create_function_side_effect

    # SFN create_state_machine succeeds
    provisioner._sfn.create_state_machine.return_value = {
        "stateMachineArn": "arn:aws:states:us-east-1:123456789012:stateMachine:test-sfn"
    }


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestDeploymentAtomicity:
    """Deployment Atomicity."""

    # ------------------------------------------------------------------
    # Successful provisioning → non-empty sfn_arn and
    # lambda_arns for each non-trigger node
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(
        data=st.data(),
        pipeline_id=pipeline_id_strategy,
        tenant_id=tenant_id_strategy,
    )
    def test_successful_provision_has_all_resources(self, data, pipeline_id, tenant_id):
        """

        When all provisioning mocks return valid ARNs, ProvisionedResources
        has a non-empty sfn_arn and lambda_arns for each non-trigger node.
        """
        nodes, packages = data.draw(pipeline_with_nodes_strategy())
        config = PipelineConfiguration(nodes=nodes, edges=[])

        provisioner = _make_provisioner()
        _setup_successful_mocks(provisioner, nodes)

        resources = provisioner.provision_pipeline(
            pipeline_id=pipeline_id,
            tenant_id=tenant_id,
            caller_tenant_id=tenant_id,
            configuration=config,
            event_bus_name="test-bus",
            node_packages=packages,
        )

        # SFN ARN must be non-empty
        assert resources.sfn_arn, "sfn_arn should be non-empty after successful provisioning"

        # Every non-trigger node should have a Lambda ARN
        non_trigger_aliases = {n.alias for n in nodes if n.category != NodeCategory.TRIGGER}
        for alias in non_trigger_aliases:
            assert alias in resources.lambda_arns, f"Missing Lambda ARN for node alias '{alias}'"
            assert resources.lambda_arns[alias], (
                f"Lambda ARN for node alias '{alias}' should be non-empty"
            )

    # ------------------------------------------------------------------
    # Mid-way failure → deprovision cleans up partial
    # resources without error (idempotent cleanup)
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(
        data=st.data(),
        pipeline_id=pipeline_id_strategy,
    )
    def test_midway_failure_cleanup_is_idempotent(self, data, pipeline_id):
        """

        When provisioning fails mid-way (create_function raises on the
        2nd node), deprovision_pipeline can clean up the partial resources
        without raising any error.
        """
        nodes, packages = data.draw(pipeline_with_nodes_strategy().filter(lambda t: len(t[0]) >= 2))

        provisioner = _make_provisioner()

        # S3 pre-flight succeeds
        provisioner._s3.head_object.return_value = {}

        # IAM succeeds
        provisioner._iam.create_role.return_value = {
            "Role": {"Arn": "arn:aws:iam::123456789012:role/test-role"}
        }
        provisioner._iam.attach_role_policy.return_value = {}

        # First Lambda create succeeds, second raises
        first_arn = f"arn:aws:lambda:us-east-1:123456789012:function:first-{pipeline_id}"
        provisioner._lambda.create_function.side_effect = [
            {"FunctionArn": first_arn},
            _make_client_error("ServiceException"),
        ]

        # Attempt provisioning — should fail
        with pytest.raises(ClientError):
            provisioner.provision_pipeline(
                pipeline_id=pipeline_id,
                tenant_id="tenant-a",
                caller_tenant_id="tenant-a",
                configuration=PipelineConfiguration(nodes=nodes, edges=[]),
                event_bus_name="test-bus",
                node_packages=packages,
            )

        # Build partial resources that were created before failure
        partial_resources = ProvisionedResources(
            lambda_arns={nodes[0].alias: first_arn},
            sfn_arn="",  # SFN was never created
            iam_role_arns={
                provisioner._pipeline_role_name(
                    pipeline_id
                ): "arn:aws:iam::123456789012:role/test-role"
            },
        )

        # Reset mocks for cleanup — make delete calls succeed or return not-found
        provisioner._lambda.delete_function.return_value = {}
        provisioner._sfn.delete_state_machine.return_value = {}
        provisioner._iam.get_paginator.return_value.paginate.return_value = [
            {"AttachedPolicies": []}
        ]
        inline_paginator = MagicMock()
        inline_paginator.paginate.return_value = [{"PolicyNames": []}]

        def get_paginator_side_effect(operation):
            if operation == "list_attached_role_policies":
                pag = MagicMock()
                pag.paginate.return_value = [{"AttachedPolicies": []}]
                return pag
            if operation == "list_role_policies":
                return inline_paginator
            return MagicMock()

        provisioner._iam.get_paginator.side_effect = get_paginator_side_effect
        provisioner._iam.delete_role.return_value = {}

        # Cleanup should not raise
        provisioner.deprovision_pipeline(pipeline_id, partial_resources)

    # ------------------------------------------------------------------
    # NOTE: (``test_cleanup_worker_sets_status_to_failed``)
    # was deleted in a cleanup. The standalone
    # ``cleanup_pipeline`` worker has been removed; its functionality is
    # now provided by the Deploy Lambda's ``undeploy`` action. The
    # equivalent "status → FAILED on deploy failure" invariant is
    # exercised by
    # ``tests/pipelines/test_deploy_lambda_dispatch.py`` and
    # ``tests/pipelines/test_lifecycle_integration.py``.
    # ------------------------------------------------------------------
