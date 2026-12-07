"""The deploy worker gives requeue-self nodes, and only them, their own trigger queue.

``PIPELINE_TRIGGER_QUEUE_NAME`` is computed with the provisioner's queue-name rule
(the call that created the queue), so it names the deployed queue after a rename too
(pipeline).
"""

from __future__ import annotations

from types import SimpleNamespace


def _node(instance_id: str, node_type: str):
    return SimpleNamespace(instance_id=instance_id, node_type=node_type, alias=instance_id)


def test_only_requeue_self_nodes_get_the_queue_name():
    from pipelines.workers.deploy_pipeline.handler import _build_env_builder, _requeue_self_env

    nodes = [_node("n_requeue", "requeue-self"), _node("n_other", "invoke-pipeline")]
    calls: list[int] = []

    def queue_name() -> str:
        calls.append(1)
        return "ml-dev-pipe-live-hour-1a2b3c4d-trigger"

    env = _requeue_self_env(nodes, queue_name, {"n_other": {"ML_NODE_INTEGRATIONS": "{}"}})
    assert env == {
        "n_requeue": {"PIPELINE_TRIGGER_QUEUE_NAME": "ml-dev-pipe-live-hour-1a2b3c4d-trigger"},
        "n_other": {"ML_NODE_INTEGRATIONS": "{}"},
    }
    assert calls == [1]

    builder = _build_env_builder("pipe-1", "t-1", node_env=env)
    assert (
        builder(nodes[0])["PIPELINE_TRIGGER_QUEUE_NAME"] == "ml-dev-pipe-live-hour-1a2b3c4d-trigger"
    )
    assert "PIPELINE_TRIGGER_QUEUE_NAME" not in builder(nodes[1])


def test_no_requeue_self_node_never_asks_for_the_name():
    from pipelines.workers.deploy_pipeline.handler import _requeue_self_env

    def queue_name() -> str:
        raise AssertionError("not needed without a requeue-self node")

    base = {"n_a": {"X": "1"}}
    env = _requeue_self_env([_node("n_a", "analyze-text")], queue_name, base)
    assert env == base and env is not base


def test_the_name_is_the_provisioners_queue_name():
    from infra.provisioner import PipelineProvisioner

    provisioner = PipelineProvisioner.__new__(PipelineProvisioner)
    provisioner._resource_prefix = "ml"
    provisioner._environment = "dev"
    provisioner._pipeline_name = "Live Hour Interviews"
    name = provisioner._pipeline_queue_name("1a2b3c4d-0000-0000-0000-000000000000")
    assert name.startswith("ml-dev-pipe-") and name.endswith("-trigger")
