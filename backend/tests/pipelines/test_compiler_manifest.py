"""Compiler manifest tests.

The manifest is what lets Playback enrichment translate a compiled SFN state
name into authored-node identity without recompiling historical definitions.
These tests pin: full ASL coverage (every shipped state gets an entry), exact
agreement with the compiler's naming plan (drift = hard error), and honest
classification of synthetic states.
"""

from __future__ import annotations

import pytest
from domain.compiler_manifest import (
    COMPILER_MANIFEST_VERSION,
    CompilerManifestError,
    build_compiler_manifest,
    walk_asl_states,
)
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from infra.sfn_generator import SfnDefinitionGenerator


def _node(
    instance_id: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    node_type: str = "test-node",
    configuration: dict | None = None,
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    version: str | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=execution_pattern,
        configuration=configuration or {},
        version=version,
    )


def _edge(source: str, target: str) -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}->{target}",
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type="any",
    )


def _manifest_for(nodes, edges, *, lambda_arns=None):
    """Compile a pipeline and build its manifest, exactly like deploy does."""
    gen = SfnDefinitionGenerator()
    non_trigger = [n for n in nodes if n.category != NodeCategory.TRIGGER]
    arns = lambda_arns or {
        n.alias: f"arn:aws:lambda:us-east-1:1:function:{n.alias}" for n in non_trigger
    }
    asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
    state_names, choice_names, approval_names = gen.naming_plan(nodes, edges)
    manifest = build_compiler_manifest(
        asl,
        state_names=state_names,
        choice_state_names=choice_names,
        approval_choice_names=approval_names,
        nodes_by_id={
            n.instance_id: {
                "node_type": n.node_type,
                "node_version": n.version,
                "alias": n.alias,
            }
            for n in non_trigger
        },
        pipeline_id="pipe-1",
        pipeline_version=3,
        sfn_definition_hash="h" * 64,
        generated_at="2026-08-08T22:00:00Z",
    )
    return asl, manifest


class TestLinearPipeline:
    def test_every_shipped_state_has_an_entry(self) -> None:
        nodes = [
            _node("n_1", "extract", version="1.2.0"),
            _node("n_2", "transcode"),
        ]
        edges = [_edge("n_1", "n_2")]
        asl, manifest = _manifest_for(nodes, edges)

        assert manifest["manifest_version"] == COMPILER_MANIFEST_VERSION
        assert manifest["pipeline_version"] == 3
        assert manifest["start_at"] == asl["StartAt"]
        for state_name in walk_asl_states(asl):
            assert state_name in manifest["states"], state_name

    def test_node_entries_carry_authored_identity(self) -> None:
        nodes = [_node("n_1", "extract", node_type="metadata-extract", version="1.2.0")]
        _asl, manifest = _manifest_for(nodes, [])
        entry = manifest["states"]["extract"]
        assert entry == {
            "state_kind": "node",
            "sfn_type": "Task",
            "node_instance_id": "n_1",
            "node_type": "metadata-extract",
            "node_version": "1.2.0",
            "alias": "extract",
        }


class TestWavePipeline:
    def test_wave_container_is_labelled_and_members_resolve(self) -> None:
        # n_1 fans out to n_2 + n_3 (one topological level → Wave Parallel).
        nodes = [
            _node("n_1", "ingest"),
            _node("n_2", "proxy"),
            _node("n_3", "thumbs"),
        ]
        edges = [_edge("n_1", "n_2"), _edge("n_1", "n_3")]
        asl, manifest = _manifest_for(nodes, edges)

        waves = [n for n, e in manifest["states"].items() if e["state_kind"] == "wave"]
        assert len(waves) == 1
        members = set(manifest["states"][waves[0]]["members"])
        # Members are ALL nested states: the node states plus their per-node
        # error handlers (Handle_{iid}_Error).
        assert {"proxy", "thumbs"} <= members
        # Nested wave members are still first-class node entries.
        assert manifest["states"]["proxy"]["node_instance_id"] == "n_2"
        assert manifest["states"]["thumbs"]["node_instance_id"] == "n_3"
        # Error handlers are attributed to their owning node, by instance id.
        for member in members - {"proxy", "thumbs"}:
            entry = manifest["states"][member]
            assert entry["state_kind"] == "synthetic"
            assert entry["node_instance_id"] in {"n_2", "n_3"}


class TestConditionRouterPipeline:
    def test_router_attributed_to_owning_node(self) -> None:
        nodes = [
            _node(
                "n_1",
                "branch",
                category=NodeCategory.FLOW,
                node_type="conditional-branch",
                configuration={
                    "branches": [
                        {"branch_id": "yes", "label": "Yes"},
                        {"branch_id": "no", "label": "No"},
                    ]
                },
            ),
            _node("n_2", "on_yes"),
            _node("n_3", "on_no"),
        ]
        edges = [_edge("n_1", "n_2"), _edge("n_1", "n_3")]
        # conditional-branch edges route by handle
        edges[0].source_handle = "yes"
        edges[1].source_handle = "no"
        _asl, manifest = _manifest_for(nodes, edges)

        routers = {n: e for n, e in manifest["states"].items() if e["state_kind"] == "router"}
        assert len(routers) == 1
        (router_entry,) = routers.values()
        assert router_entry["node_instance_id"] == "n_1"
        assert router_entry["sfn_type"] == "Choice"
        # The evaluator Task itself remains the node entry.
        assert manifest["states"]["branch"]["state_kind"] == "node"


class TestDriftDetection:
    def test_missing_node_state_fails_hard(self) -> None:
        """A planned state that never shipped = deploy failure, not a render gap."""
        with pytest.raises(CompilerManifestError, match="ghost_state"):
            build_compiler_manifest(
                {"StartAt": "a", "States": {"a": {"Type": "Task"}}},
                state_names={"n_1": "a", "n_2": "ghost_state"},
                choice_state_names={},
                approval_choice_names={},
                nodes_by_id={},
                pipeline_id="p",
                pipeline_version=1,
                sfn_definition_hash="h",
                generated_at="t",
            )

    def test_missing_router_fails_hard(self) -> None:
        with pytest.raises(CompilerManifestError, match="ghost_router"):
            build_compiler_manifest(
                {"StartAt": "a", "States": {"a": {"Type": "Task"}}},
                state_names={"n_1": "a"},
                choice_state_names={"n_1": "ghost_router"},
                approval_choice_names={},
                nodes_by_id={},
                pipeline_id="p",
                pipeline_version=1,
                sfn_definition_hash="h",
                generated_at="t",
            )


class TestSyntheticAttribution:
    def test_synthetic_state_attributed_by_prefix(self) -> None:
        asl = {
            "StartAt": "transcode",
            "States": {
                "transcode": {"Type": "Task"},
                "transcode_default": {"Type": "Pass"},
                "UnrelatedFail": {"Type": "Fail"},
            },
        }
        manifest = build_compiler_manifest(
            asl,
            state_names={"n_1": "transcode"},
            choice_state_names={},
            approval_choice_names={},
            nodes_by_id={"n_1": {"node_type": "t", "node_version": None, "alias": "transcode"}},
            pipeline_id="p",
            pipeline_version=1,
            sfn_definition_hash="h",
            generated_at="t",
        )
        attributed = manifest["states"]["transcode_default"]
        assert attributed["state_kind"] == "synthetic"
        assert attributed["node_instance_id"] == "n_1"
        assert attributed["owner_state"] == "transcode"
        # No fabricated owner for a state nothing explains.
        assert "node_instance_id" not in manifest["states"]["UnrelatedFail"]

    def test_walk_reaches_map_item_processor_states(self) -> None:
        asl = {
            "StartAt": "m",
            "States": {
                "m": {
                    "Type": "Map",
                    "ItemProcessor": {
                        "StartAt": "ProcessItem",
                        "States": {"ProcessItem": {"Type": "Pass", "End": True}},
                    },
                }
            },
        }
        walked = walk_asl_states(asl)
        assert set(walked) == {"m", "ProcessItem"}


class TestNamingPlanReceivesTheCompiledNodeSet:
    """The manifest must be planned from the SAME nodes that produced the ASL.

    The deploy handler compiles with `non_trigger_nodes` — eventbridge-pattern
    nodes removed, then the catalog's authoritative category/execution_pattern
    overlaid — but once called `naming_plan(pipeline.configuration.nodes, ...)`
    with the RAW persisted list. The canvas persists every node as
    ``category="flow"`` / ``execution_pattern="lambda"``, so the two lists
    disagree on state kind, the planned router name differs from the shipped one,
    and this fail-closed manifest turned that into a PIPE_COMPILER_MANIFEST
    failure for any pipeline containing a conditional or approval node.

    ``_manifest_for`` above cannot catch that: it passes one list to both calls,
    which is precisely the consistency production lacked. These tests model the
    asymmetry directly.
    """

    @staticmethod
    def _persisted_conditional() -> tuple[list[NodeConfig], list[EdgeConfig]]:
        """A conditional pipeline as the CANVAS persists it — everything flow/lambda."""
        nodes = [
            _node(
                "n_1",
                "branch",
                category=NodeCategory.FLOW,
                node_type="conditional-branch",
                execution_pattern=ExecutionPattern.LAMBDA,
                configuration={
                    "branches": [
                        {"branch_id": "yes", "label": "Yes"},
                        {"branch_id": "no", "label": "No"},
                    ]
                },
            ),
            _node("n_2", "on_yes", category=NodeCategory.FLOW),
            _node("n_3", "on_no", category=NodeCategory.FLOW),
        ]
        edges = [_edge("n_1", "n_2"), _edge("n_1", "n_3")]
        edges[0].source_handle = "yes"
        edges[1].source_handle = "no"
        return nodes, edges

    def test_planning_from_the_compiled_set_builds_a_manifest(self) -> None:
        """Same list to both calls — what the handler now does. Must succeed."""
        nodes, edges = self._persisted_conditional()
        gen = SfnDefinitionGenerator()
        arns = {n.alias: f"arn:aws:lambda:us-east-1:1:function:{n.alias}" for n in nodes}
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        state_names, choice_names, approval_names = gen.naming_plan(nodes, edges)

        manifest = build_compiler_manifest(
            asl,
            state_names=state_names,
            choice_state_names=choice_names,
            approval_choice_names=approval_names,
            nodes_by_id={
                n.instance_id: {
                    "node_type": n.node_type,
                    "node_version": n.version,
                    "alias": n.alias,
                }
                for n in nodes
            },
            pipeline_id="pipe-1",
            pipeline_version=1,
            sfn_definition_hash="h" * 64,
            generated_at="2026-08-11T00:00:00Z",
        )
        for state_name in walk_asl_states(asl):
            assert state_name in manifest["states"], state_name

    def test_planning_from_a_different_node_set_is_caught_not_silently_wrong(self) -> None:
        """An extra node in the plan that never compiled must fail the deploy.

        This is the shape of the original defect: `naming_plan` saw a node the
        ASL does not contain (an eventbridge trigger the compiler had removed),
        so it claimed a state name nothing shipped. Fail-closed is correct — the
        bug was feeding it the wrong list, not the gate itself.
        """
        nodes, edges = self._persisted_conditional()
        gen = SfnDefinitionGenerator()
        arns = {n.alias: f"arn:aws:lambda:us-east-1:1:function:{n.alias}" for n in nodes}

        # Compile WITHOUT the extra node, plan WITH it — the handler's old asymmetry.
        asl = gen.generate(nodes, edges, PipelineSettings(), lambda_arns=arns)
        extra = _node("n_4", "connector_ingest", category=NodeCategory.FLOW)
        plan_states, plan_choices, plan_approvals = gen.naming_plan([*nodes, extra], edges)

        assert "n_4" in plan_states, "guard: the extra node must actually be planned"

        with pytest.raises(CompilerManifestError):
            build_compiler_manifest(
                asl,
                state_names=plan_states,
                choice_state_names=plan_choices,
                approval_choice_names=plan_approvals,
                nodes_by_id={
                    n.instance_id: {
                        "node_type": n.node_type,
                        "node_version": n.version,
                        "alias": n.alias,
                    }
                    for n in [*nodes, extra]
                },
                pipeline_id="pipe-1",
                pipeline_version=1,
                sfn_definition_hash="h" * 64,
                generated_at="2026-08-11T00:00:00Z",
            )
