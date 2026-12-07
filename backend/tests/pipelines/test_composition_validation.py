"""Tests for sub-pipeline composition validation (PIPE_016)."""

from __future__ import annotations

from domain.models import NodeConfig
from domain.sub_pipeline import detect_composition_cycles
from domain.validation import (
    extract_sub_pipeline_targets,
    validate_composition_cycles,
)


def _invoke_node(instance_id: str, target: str | None, alias: str | None = None) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="invoke-pipeline",
        alias=alias or instance_id,
        category="flow",
        execution_pattern="task_token",
        position={},
        configuration={"target_pipeline_id": target} if target else {},
        retry_policy=None,
        version="1.0.0",
    )


def _plain_node(instance_id: str) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="metadata-extract",
        alias=instance_id,
        category="media_processing",
        execution_pattern="lambda",
        position={},
        configuration={},
        retry_policy=None,
        version="1.0.0",
    )


class TestExtractSubPipelineTargets:
    def test_extracts_only_invoke_pipeline_targets(self):
        nodes = [_plain_node("n1"), _invoke_node("n2", "pipe-B"), _invoke_node("n3", "pipe-C")]
        assert extract_sub_pipeline_targets(nodes) == ["pipe-B", "pipe-C"]

    def test_missing_target_skipped(self):
        assert extract_sub_pipeline_targets([_invoke_node("n1", None)]) == []


class TestDetectCompositionCycles:
    def test_self_invocation_is_a_cycle(self):
        assert detect_composition_cycles("A", "A", lambda _: []) == ["A", "A"]

    def test_direct_cycle_a_b_a(self):
        graph = {"B": ["A"]}
        cycle = detect_composition_cycles("A", "B", lambda p: graph.get(p, []))
        assert cycle == ["A", "B", "A"]

    def test_transitive_cycle_a_b_c_a(self):
        graph = {"B": ["C"], "C": ["A"]}
        cycle = detect_composition_cycles("A", "B", lambda p: graph.get(p, []))
        assert cycle == ["A", "B", "C", "A"]

    def test_acyclic_composition_passes(self):
        graph = {"B": ["C"], "C": []}
        assert detect_composition_cycles("A", "B", lambda p: graph.get(p, [])) is None


class TestValidateCompositionCycles:
    def test_cycle_rejected_with_named_path(self):
        graph = {"B": ["C"], "C": ["A"]}
        result = validate_composition_cycles(
            "A", [_invoke_node("n1", "B", alias="call-b")], lambda p: graph.get(p, [])
        )
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_016"
        assert "A -> B -> C -> A" in result.errors[0].message
        assert "call-b" in result.errors[0].message

    def test_acyclic_passes(self):
        graph = {"B": []}
        result = validate_composition_cycles(
            "A", [_invoke_node("n1", "B")], lambda p: graph.get(p, [])
        )
        assert result.is_valid

    def test_unresolvable_child_fails_closed(self):
        def _resolver(pid):
            raise LookupError(pid)

        result = validate_composition_cycles("A", [_invoke_node("n1", "B")], _resolver)
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_016"
        assert "could not be resolved" in result.errors[0].message

    def test_missing_target_config_rejected(self):
        result = validate_composition_cycles("A", [_invoke_node("n1", None)], lambda p: [])
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_016"

    def test_non_invoke_nodes_ignored(self):
        result = validate_composition_cycles("A", [_plain_node("n1")], lambda p: [])
        assert result.is_valid
