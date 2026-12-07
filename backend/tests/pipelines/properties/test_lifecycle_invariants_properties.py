"""Property-based tests for the full pipeline deploy / undeploy lifecycle.


These tests run the full moto-backed deploy flow against arbitrary
pipeline graph sizes (1..N non-trigger nodes + 0..M triggers), then the
undeploy flow, and assert three invariants:

* **P-LIFE-1** — *manifest reflects deploy*.  After a successful deploy
  the persisted :class:`ResourceManifest` has entries for exactly the
  non-trigger node instance IDs under ``lambdas`` and the trigger node
  instance IDs under ``triggers``, and every required hash field
  (``graph_hash``, ``sfn_definition_hash``, ``pattern_hash`` for each
  trigger) is a non-empty string.
* **P-LIFE-2** — *post-undeploy resources are NotFound*.  After an
  undeploy with ``final_status="deleted"`` every ARN recorded on the
  former manifest raises ``ResourceNotFoundException`` /
  ``StateMachineDoesNotExist`` when described.
* **P-LIFE-3** — *manifest cleared on undeploy*.  After undeploy the
  pipeline row has ``resource_manifest is None``,
  ``state_machine_arn is None``, and ``lambda_arns == {}``.


The strategy generates graphs with a linear chain of 1..6 non-trigger
action nodes plus 0..2 trigger nodes.  ``max_examples`` is intentionally
small (6) because each example runs a full end-to-end moto deploy and
teardown, which is costly.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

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


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# The test environment only seeds artifacts for these node types in S3.
# Keep the set small so the strategy composes deterministically with the
# moto-seeded content bucket.
_NODE_TYPES: tuple[str, ...] = ("send-email", "image-generation")

_non_trigger_count = st.integers(min_value=1, max_value=6)
_trigger_count = st.integers(min_value=0, max_value=2)


@st.composite
def _graph_strategy(draw: st.DrawFn) -> tuple[list, list, list[str]]:
    """Generate a linear pipeline graph + the list of node types needed.

    Returns ``(nodes, edges, node_types_used)`` ready to pass into
    :func:`build_deploy_env` and :func:`make_pipeline`.  The first
    element of ``nodes`` is always a trigger when ``trigger_count > 0``
    so the resulting ASL always has a valid StartAt.
    """
    from tests.pipelines._deploy_env import (
        make_action_node,
        make_edge,
        make_trigger_node,
    )

    n_triggers = draw(_trigger_count)
    n_actions = draw(_non_trigger_count)

    trigger_nodes = [
        make_trigger_node(f"n_trig_{i:02x}", alias=f"trigger_{i}") for i in range(n_triggers)
    ]
    action_nodes = []
    types_used: set[str] = set()
    for i in range(n_actions):
        nt = draw(st.sampled_from(_NODE_TYPES))
        types_used.add(nt)
        action_nodes.append(make_action_node(f"n_act_{i:02x}", alias=f"action_{i}", node_type=nt))

    nodes = [*trigger_nodes, *action_nodes]

    edges = []
    # Chain trigger → first action when a trigger exists.
    if trigger_nodes and action_nodes:
        edges.append(make_edge("e_t0", trigger_nodes[0].instance_id, action_nodes[0].instance_id))
    # Linear chain across all action nodes.
    for i in range(len(action_nodes) - 1):
        edges.append(
            make_edge(f"e_a{i}", action_nodes[i].instance_id, action_nodes[i + 1].instance_id)
        )

    return nodes, edges, sorted(types_used) or [_NODE_TYPES[0]]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


TENANT = "tenant-life"


class TestLifecycleInvariants:
    """Property-based deploy → undeploy lifecycle assertions.

    Each example seeds a pipeline with the generated graph, runs a full
    :func:`deploy_pipeline`, asserts the three P-LIFE invariants, runs
    :func:`undeploy_pipeline`, and asserts the post-undeploy invariants.
    """

    @settings(
        max_examples=6,
        deadline=None,
        suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    )
    @given(graph=_graph_strategy())
    def test_deploy_then_undeploy_preserves_all_invariants(
        self, graph: tuple[list, list, list[str]]
    ) -> None:
        """(P-LIFE-1/2/3)**."""
        nodes, edges, node_types = graph

        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import (
                deploy_pipeline,
                undeploy_pipeline,
            )
            from tests.pipelines._deploy_env import build_deploy_env, make_pipeline

            env = build_deploy_env(node_types)
            pipeline_id = f"p-{uuid.uuid4().hex[:12]}"
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                pipeline_id,
                TENANT,
                status="initializing",
                version_token=token,
                nodes=nodes,
                edges=edges,
            )
            env.repo.create(TENANT, pipeline)

            # ---------- Deploy ----------
            result = deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": pipeline_id,
                    "tenant_id": TENANT,
                    "version_token": token,
                },
                repo=env.repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                events_client=env.events_client,
                node_definitions=env.node_definitions,
            )
            assert result["status"] == "deployed"

            deployed = env.repo.get(TENANT, pipeline_id)
            assert deployed.status.value == "deployed"

            manifest_dict = deployed.resource_manifest
            assert manifest_dict is not None, "manifest must be populated on deploy"

            from domain.models import NodeCategory

            expected_lambda_ids = {
                n.instance_id for n in nodes if n.category != NodeCategory.TRIGGER
            }
            expected_trigger_ids = {
                n.instance_id for n in nodes if n.category == NodeCategory.TRIGGER
            }

            assert set(manifest_dict["lambdas"].keys()) == expected_lambda_ids, (
                "manifest.lambdas must cover exactly the non-trigger nodes"
            )
            assert set(manifest_dict["triggers"].keys()) == expected_trigger_ids, (
                "manifest.triggers must cover exactly the trigger nodes"
            )

            # Hash fields are present and non-empty.
            assert isinstance(manifest_dict["graph_hash"], str) and manifest_dict["graph_hash"]
            assert (
                isinstance(manifest_dict["sfn_definition_hash"], str)
                and manifest_dict["sfn_definition_hash"]
            )
            for entry in manifest_dict["lambdas"].values():
                assert entry["code_sha256"], "every Lambda entry must have a code_sha256"
                assert entry["config_hash"], "every Lambda entry must have a config_hash"
            for entry in manifest_dict["triggers"].values():
                assert entry["pattern_hash"], "every trigger entry must have a pattern_hash"

            # Pipeline row fields are populated.
            assert deployed.state_machine_arn
            assert deployed.lambda_arns
            assert len(deployed.lambda_arns) == len(expected_lambda_ids)

            # Capture ARNs for assertions after undeploy.
            former_lambda_arns = list(deployed.lambda_arns.values())
            former_sfn_arn = deployed.state_machine_arn
            new_token = deployed.version_token

            # ---------- Undeploy ----------
            undeploy_result = undeploy_pipeline(
                {
                    "action": "undeploy",
                    "pipeline_id": pipeline_id,
                    "tenant_id": TENANT,
                    "version_token": new_token,
                    "final_status": "deleted",
                },
                repo=env.repo,
                provisioner=env.provisioner,
                events_client=env.events_client,
            )
            assert undeploy_result["status"] == "deleted"

            cleared = env.repo.get(TENANT, pipeline_id)
            assert cleared.status.value == "deleted"
            assert cleared.resource_manifest is None
            assert cleared.state_machine_arn is None
            assert cleared.lambda_arns == {}

            # Every former Lambda ARN must raise NotFound.
            lambda_client = boto3.client("lambda", region_name="us-east-1")
            for arn in former_lambda_arns:
                with pytest.raises(ClientError) as exc_info:
                    lambda_client.get_function(FunctionName=arn)
                assert exc_info.value.response["Error"]["Code"] == "ResourceNotFoundException"

            # Former SFN must also raise NotFound.
            sfn_client = boto3.client("stepfunctions", region_name="us-east-1")
            with pytest.raises(ClientError) as exc_info:
                sfn_client.describe_state_machine(stateMachineArn=former_sfn_arn)
            assert exc_info.value.response["Error"]["Code"] in {
                "StateMachineDoesNotExist",
                "ResourceNotFoundException",
            }
