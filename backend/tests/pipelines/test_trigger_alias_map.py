"""Unit tests for ``_trigger_alias_map`` — trigger aliases must survive to the runtime.

Trigger nodes are stripped before ASL generation, so their alias reaches the
runtime resolver only through this map. A dropped alias makes every
``{{nodes.<trigger>.output.*}}`` reference in that pipeline fail with ``VAR_001``.

**The regression this guards:** a trigger's ``category`` is not trustworthy. The
canvas serializer defaults it (``category: n.data.category ?? 'flow'`` in
``pipelineSerializer.ts``), so every canvas-authored pipeline stores its trigger
as ``category="flow"``, while the seeded platform templates hard-code
``"trigger"`` in their bodies. Both shapes are live in the same account.

The map used to special-case ``manual-trigger`` alone — the one type whose
``flow`` shape had been hit in practice. That fixed the instance and left the
class: a canvas-authored pipeline on any other trigger lost its alias silently.
"""

from __future__ import annotations

import pytest

from tests.pipelines._deploy_env import set_deploy_env_vars


@pytest.fixture(autouse=True)
def _env() -> None:
    """The handler reads env vars at import time."""
    set_deploy_env_vars()


def _node(node_type: str, category: str, alias: str, instance_id: str = "i-1"):
    from domain.models import ExecutionPattern, NodeCategory, NodeConfig

    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory(category),
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
    )


def _map(nodes):
    from pipelines.workers.deploy_pipeline.handler import _trigger_alias_map

    return _trigger_alias_map(nodes)


class TestTriggerAliasMap:
    def test_canvas_authored_connector_trigger_keeps_its_alias(self):
        """The exact shape that broke: connector ingest trigger saved as ``flow``.

        Before the fix this alias was dropped, so
        ``{{nodes.connector_ingest_trigger.output.asset_id}}`` — the only way a
        connector-triggered pipeline can name its asset — never resolved.
        """
        nodes = [
            _node("connector-ingest-trigger", "flow", "connector_ingest_trigger", "i-trig"),
            _node("load-output", "data_transformation", "load_output", "i-load"),
        ]
        assert _map(nodes) == {"connector_ingest_trigger": "i-trig"}

    @pytest.mark.parametrize(
        "node_type",
        [
            "agent-trigger",
            "connector-event-trigger",
            "connector-ingest-trigger",
            "manual-trigger",
            "pipeline-event-trigger",
            "representation-registered-trigger",
            "schedule-trigger",
            "service-event-trigger",
        ],
    )
    def test_every_trigger_type_survives_the_canvas_category(self, node_type: str):
        """No trigger type may depend on ``category`` being correct."""
        nodes = [_node(node_type, "flow", "trigger_alias", "i-t")]
        assert _map(nodes) == {"trigger_alias": "i-t"}

    @pytest.mark.parametrize(
        "node_type",
        [
            "agent-trigger",
            "connector-ingest-trigger",
            "manual-trigger",
            "schedule-trigger",
        ],
    )
    def test_seeded_category_trigger_still_works(self, node_type: str):
        """Seeded templates hard-code ``category="trigger"`` — must not regress."""
        nodes = [_node(node_type, "trigger", "trigger_alias", "i-t")]
        assert _map(nodes) == {"trigger_alias": "i-t"}

    def test_non_trigger_nodes_are_excluded(self):
        """Only triggers belong here — execution nodes get their alias from the generator."""
        nodes = [
            _node("load-output", "data_transformation", "load_output", "i-1"),
            _node("create-entity", "entities", "create_interview", "i-2"),
            _node("update-asset-metadata", "asset_operations", "diarization_meta", "i-3"),
        ]
        assert _map(nodes) == {}

    def test_a_node_without_an_alias_is_skipped(self):
        nodes = [_node("manual-trigger", "flow", "", "i-t")]
        assert _map(nodes) == {}

    def test_mixed_pipeline_maps_only_the_trigger(self):
        """A realistic roster: one trigger, many execution nodes."""
        nodes = [
            _node("connector-ingest-trigger", "flow", "connector_ingest_trigger", "i-trig"),
            _node("external-sfn-step", "third_party_integration", "external_state_machine", "i-x"),
            _node("update-asset-metadata", "asset_operations", "diarization_meta", "i-m"),
            _node("load-output", "data_transformation", "load_output", "i-l"),
        ]
        assert _map(nodes) == {"connector_ingest_trigger": "i-trig"}


class TestTriggerNodeTypesRegistry:
    """The set must not drift from the node types actually shipped."""

    def test_matches_the_trigger_nodes_on_disk(self):
        """Every ``extensions/nodes/*-trigger`` directory must be in the set.

        A trigger shipped but missing from the set silently loses its alias in
        every canvas-authored pipeline, which is precisely the failure mode this
        registry exists to prevent.
        """
        from pathlib import Path

        from domain.trigger_provisioner import TRIGGER_NODE_TYPES

        repo_root = Path(__file__).resolve().parents[3]
        nodes_dir = repo_root / "extensions" / "nodes"
        if not nodes_dir.is_dir():
            pytest.skip("extensions/nodes not available in this checkout")

        on_disk = {
            p.name for p in nodes_dir.iterdir() if p.is_dir() and p.name.endswith("-trigger")
        }
        assert on_disk, "expected at least one trigger node directory"
        missing = on_disk - set(TRIGGER_NODE_TYPES)
        assert not missing, f"trigger node types shipped but absent from the registry: {missing}"

    def test_every_registered_type_is_a_trigger_by_name(self):
        """Guards against a non-trigger node type being added by mistake."""
        from domain.trigger_provisioner import TRIGGER_NODE_TYPES

        assert all(t.endswith("-trigger") for t in TRIGGER_NODE_TYPES)
