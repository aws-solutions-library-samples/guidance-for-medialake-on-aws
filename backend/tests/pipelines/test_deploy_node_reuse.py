"""The deploy worker hands the compiler each pinned version's reuse identity.

``allow_reuse`` and ``code_package_digest`` are fixed per catalog VERSION:
a pipeline pinned to an older, non-deterministic version must not get a replay
block because the newest version became deterministic, and vice versa. The same
map must reach the definition hash, or a redeploy reports "unchanged" while the
shipped ASL lacks (or still carries) the replay block.
"""

from __future__ import annotations

import pytest

from tests.pipelines.test_ecs_fargate_provisioning import _FakeNodesTable

_ROWS = {
    "NODE#plan-time-windows": {
        "node_id": "plan-time-windows",
        "entity_type": "NodeDefinition",
        "latest_version": "2.0.0",
        "execution_pattern": "lambda",
    },
    "NODE#plan-time-windows#VERSION#1.0.0": {
        "node_id": "plan-time-windows",
        "entity_type": "NodeVersion",
        "version": "1.0.0",
        "execution_pattern": "lambda",
        "runtime": "python3.13",
        "allow_reuse": True,
        "code_package_digest": "sha256:" + "1" * 64,
        "max_retries": 2,
    },
    "NODE#plan-time-windows#VERSION#2.0.0": {
        "node_id": "plan-time-windows",
        "entity_type": "NodeVersion",
        "version": "2.0.0",
        "execution_pattern": "lambda",
        "runtime": "python3.13",
        "allow_reuse": False,
        "code_package_digest": "sha256:" + "2" * 64,
    },
}


@pytest.fixture
def handler(monkeypatch):
    import boto3

    import pipelines.workers.deploy_pipeline.handler as h

    monkeypatch.setenv("NODES_TABLE", "nodes-table")
    monkeypatch.setattr(boto3, "client", lambda *_a, **_kw: _FakeNodesTable(_ROWS))
    return h


def test_pinned_deterministic_version_is_reusable(handler):
    defs = handler._batch_fetch_node_versions({"plan-time-windows"}, {"plan-time-windows": "1.0.0"})
    assert handler._node_reuse_map(defs) == {
        "plan-time-windows@1.0.0": {
            "allow_reuse": True,
            "code_package_digest": "sha256:" + "1" * 64,
            "runtime": "python3.13",
            "handler_identity": "",
        }
    }


def test_pinned_non_deterministic_version_is_not(handler):
    defs = handler._batch_fetch_node_versions({"plan-time-windows"}, {"plan-time-windows": "2.0.0"})
    assert handler._node_reuse_map(defs) == {}


def test_the_hash_sees_the_replay_block(handler):
    from domain.models import ExecutionPattern, NodeCategory, NodeConfig, PipelineSettings
    from infra.sfn_generator import SfnDefinitionGenerator

    nodes = [
        NodeConfig(
            instance_id="n_a",
            node_type="plan-time-windows",
            alias="a",
            category=NodeCategory.DATA_TRANSFORMATION,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
            version="1.0.0",
        )
    ]
    defs = handler._batch_fetch_node_versions({"plan-time-windows"}, {"plan-time-windows": "1.0.0"})
    with_reuse = handler._build_sfn_hash(
        SfnDefinitionGenerator(), PipelineSettings(), node_reuse=handler._node_reuse_map(defs)
    )
    without = handler._build_sfn_hash(SfnDefinitionGenerator(), PipelineSettings())
    assert with_reuse(nodes, [], {}) != without(nodes, [], {})


def test_node_lambdas_get_the_executions_table(handler, monkeypatch):
    monkeypatch.setattr(handler, "EXECUTIONS_TABLE", "mlake-dev-pipeline-executions")
    assert handler._node_service_env()["EXECUTIONS_TABLE"] == "mlake-dev-pipeline-executions"


def test_the_definitions_the_deploy_uses_carry_reuse(handler, monkeypatch):
    """The deploy compiles from _fetch_node_definitions, which builds a fresh entry
    per node. It dropped the reuse record, so the deployed ASL had no replay block
    even though the catalog row allowed reuse (found deploying to a dev account)."""
    monkeypatch.setattr(
        handler,
        "_resolve_artifact_from_ssm",
        lambda *_a: (
            "nodes/plan-time-windows/1.0.0.zip",
            "abc",
            "python3.13",
            None,
            "zip",
            None,
            None,
        ),
    )
    defs = handler._fetch_node_definitions({"plan-time-windows"}, {"plan-time-windows": "1.0.0"})
    assert handler._node_reuse_map(defs) == {
        "plan-time-windows@1.0.0": {
            "allow_reuse": True,
            "code_package_digest": "sha256:" + "1" * 64,
            "runtime": "python3.13",
            "handler_identity": "",
        }
    }


def test_the_definitions_carry_the_node_max_retries(handler, monkeypatch):
    """The deploy compiled every step with 0 attempts for unclassified failures: the
    entry dropped the version's max_retries, so R44's node default never applied (seen
    live on a test deployment: a Generate Embeddings step got no States.TaskFailed retrier)."""
    monkeypatch.setattr(
        handler,
        "_resolve_artifact_from_ssm",
        lambda *_a: (
            "nodes/plan-time-windows/1.0.0.zip",
            "abc",
            "python3.13",
            None,
            "zip",
            None,
            None,
        ),
    )
    defs = handler._fetch_node_definitions({"plan-time-windows"}, {"plan-time-windows": "1.0.0"})
    assert handler._node_max_retries_map(defs) == {"plan-time-windows@1.0.0": 2}
