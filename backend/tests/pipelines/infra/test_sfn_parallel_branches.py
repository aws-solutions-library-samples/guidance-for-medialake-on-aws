"""Branching pipelines with ``settings.parallelBranches`` compile fan-outs to ``Parallel``.

``domain.sequential_plan`` plans each eligible fan-out as stages of branches; the
compiler emits a stage with several branches as ``Wave_{k}``. These pin the
emission rules: every Catch target stays in its branch, a ``map-items`` chain and
a task-token Task can sit inside a branch, a route that leaves a branch ends the
branch, an unwired outcome ends the branch, and ``wave_membership`` names the
same waves as the compiled ASL.
"""

from __future__ import annotations

from typing import Any

import pytest
from domain.compiler_manifest import build_compiler_manifest
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig, PipelineSettings
from domain.validation import validate_graph
from infra.sfn_generator import AslGenerationError, SfnDefinitionGenerator


def _node(
    instance_id: str,
    node_type: str = "test-node",
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    config: dict | None = None,
    pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=instance_id,
        category=category,
        execution_pattern=pattern,
        retry_policy=None,
        configuration=config or {},
    )


def _branch(instance_id: str) -> NodeConfig:
    return _node(instance_id, "conditional-branch", NodeCategory.FLOW)


def _map(instance_id: str, processor: str) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="map-items",
        alias=instance_id,
        category=NodeCategory.DATA_TRANSFORMATION,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="1.0.0",
        retry_policy=None,
        configuration={
            "execution_mode": "inline",
            "items_path": "items",
            "chunking": {"strategy": "size", "chunk_size": 1},
            "max_concurrency": 5,
            "max_iterations": 100,
            "processor": {"node_instance_id": processor},
            "failure_policy": {"mode": "fail_fast"},
            "reduce": {"strategy": "manifest"},
        },
    )


def _edge(source: str, target: str, handle: str = "") -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}-{handle}->{target}",
        source=source,
        source_handle=handle,
        target=target,
        target_handle="in",
        data_type="any",
    )


def _graph() -> tuple[list[NodeConfig], list[EdgeConfig]]:
    """``top`` routes into ``f``, which fans out to three branches that join at ``j``.

    * ``cb`` routes ``branch_1`` to ``x`` (inside its branch) and ``default`` to ``j``
      (out of the branch).
    * ``mp`` is a map-items chain with processor ``proc``.
    * ``tt`` is a task-token step.
    """
    nodes = [
        _branch("top"),
        _node("f"),
        _branch("cb"),
        _node("x"),
        _map("mp", "proc"),
        _node("proc"),
        _node("tt", pattern=ExecutionPattern.TASK_TOKEN),
        _node("j"),
        _node("other"),
    ]
    edges = [
        _edge("top", "f", "branch_1"),
        _edge("top", "other", "default"),
        _edge("f", "cb"),
        _edge("f", "mp"),
        _edge("f", "tt"),
        _edge("cb", "x", "branch_1"),
        _edge("cb", "j", "default"),
        _edge("x", "j"),
        _edge("mp", "j"),
        _edge("tt", "j"),
    ]
    return nodes, edges


def _compile(parallel: bool) -> dict[str, Any]:
    nodes, edges = _graph()
    arns = {n.alias: f"arn:aws:lambda:us-east-1:000000000000:function:{n.alias}" for n in nodes}
    return SfnDefinitionGenerator().generate(
        nodes, edges, PipelineSettings(parallel_branches=parallel), lambda_arns=arns
    )


def _targets(state: dict[str, Any]) -> list[str]:
    out = [state[k] for k in ("Next", "Default") if k in state]
    out += [c["Next"] for c in state.get("Choices", []) if "Next" in c]
    out += [c["Next"] for c in state.get("Catch", []) if "Next" in c]
    return out


def _scopes(asl: dict[str, Any]) -> list[dict[str, Any]]:
    out = [asl]
    i = 0
    while i < len(out):
        for state in out[i]["States"].values():
            out.extend(state.get("Branches", []))
        i += 1
    return out


class TestParallelBranches:
    def test_flag_off_keeps_refusing_the_fan_out(self) -> None:
        """Without the setting the serial plan applies, exactly as before."""
        with pytest.raises(AslGenerationError, match="ASL_005"):
            _compile(parallel=False)
        nodes, edges = _graph()
        codes = {e.code for e in validate_graph(nodes, edges).errors}
        assert "PIPE_032" in codes

    def test_fan_out_is_one_wave(self) -> None:
        asl = _compile(parallel=True)
        states = asl["States"]
        assert states["f"]["Next"] == "Wave_0"
        wave = states["Wave_0"]
        assert wave["Type"] == "Parallel"
        assert wave["ResultPath"] is None
        assert wave["Next"] == "j"
        assert sorted(b["StartAt"] for b in wave["Branches"]) == ["cb", "mp", "tt"]

    def test_every_transition_resolves_in_its_own_scope(self) -> None:
        asl = _compile(parallel=True)
        for scope in _scopes(asl):
            names = set(scope["States"])
            for name, state in scope["States"].items():
                for target in _targets(state):
                    assert target in names, f"{name} → {target} leaves its scope"

    def test_route_out_of_a_branch_ends_the_branch(self) -> None:
        asl = _compile(parallel=True)
        (branch,) = [b for b in asl["States"]["Wave_0"]["Branches"] if b["StartAt"] == "cb"]
        inner = branch["States"]
        exits = [n for n, s in inner.items() if s.get("Type") == "Pass" and s.get("End")]
        assert exits == ["cb__end"]
        choice = next(s for s in inner.values() if s.get("Type") == "Choice")
        assert "cb__end" in _targets(choice)
        assert inner["x"]["Next"] == "cb__end"

    def test_no_node_has_a_fail_handler_state(self) -> None:
        """A redrive restarts at the state that failed last, so a node's own state must be it."""
        asl = _compile(parallel=True)
        names = [n for scope in _scopes(asl) for n in scope["States"]]
        assert [n for n in names if n.startswith("Handle_")] == []
        for branch in asl["States"]["Wave_0"]["Branches"]:
            assert all("Catch" not in s for s in branch["States"].values())

    def test_map_items_chain_sits_inside_its_branch(self) -> None:
        asl = _compile(parallel=True)
        (mp_branch,) = [b for b in asl["States"]["Wave_0"]["Branches"] if b["StartAt"] == "mp"]
        assert any(s.get("Type") == "Map" for s in mp_branch["States"].values())

    def test_wave_membership_matches_the_asl(self) -> None:
        nodes, edges = _graph()
        membership = SfnDefinitionGenerator().wave_membership(
            nodes, edges, PipelineSettings(parallel_branches=True)
        )
        assert list(membership) == ["Wave_0"]
        assert set(membership["Wave_0"]) == {"cb", "x", "mp", "tt"}

    def test_validation_accepts_what_compiles(self) -> None:
        nodes, edges = _graph()
        codes = {e.code for e in validate_graph(nodes, edges, parallel_branches=True).errors}
        assert "PIPE_032" not in codes

    def test_compiler_manifest_classifies_the_wave(self) -> None:
        nodes, edges = _graph()
        asl = _compile(parallel=True)
        gen = SfnDefinitionGenerator()
        state_names, choice_names, approval_names = gen.naming_plan(nodes, edges)
        manifest = build_compiler_manifest(
            asl=asl,
            pipeline_id="p",
            pipeline_version=1,
            sfn_definition_hash="h",
            generated_at="2026-01-01T00:00:00Z",
            state_names=state_names,
            choice_state_names=choice_names,
            approval_choice_names=approval_names,
            nodes_by_id={n.instance_id: n.model_dump() for n in nodes},
        )
        assert manifest["states"]["Wave_0"]["state_kind"] == "wave"
        assert manifest["states"]["cb__end"]["owner_state"] == "cb"


def _with_end_branch(nid: str, *, primary_exit: bool = False):
    nodes, edges = _graph()
    nodes = [
        n.model_copy(update={"configuration": {"on_failure": "end_branch"}})
        if n.instance_id == nid
        else n
        for n in nodes
    ]
    if primary_exit:
        edges = [
            e.model_copy(update={"is_primary": True}) if (e.source, e.target) == ("x", "j") else e
            for e in edges
        ]
    return nodes, edges


def _generate(nodes: list[NodeConfig], edges: list[EdgeConfig], parallel: bool = True):
    arns = {n.alias: f"arn:aws:lambda:us-east-1:000000000000:function:{n.alias}" for n in nodes}
    return SfnDefinitionGenerator().generate(
        nodes, edges, PipelineSettings(parallel_branches=parallel), lambda_arns=arns
    )


class TestEndBranchOnFailure:
    """``on_failure: end_branch``: an exhausted failure ends the branch, not the run."""

    def test_the_failure_goes_to_the_branch_exit_without_a_fail_state(self) -> None:
        nodes, edges = _with_end_branch("x")
        asl = _generate(nodes, edges)
        wave = asl["States"]["Wave_0"]
        (branch,) = [b for b in wave["Branches"] if b["StartAt"] == "cb"]
        inner = branch["States"]
        (catch,) = inner["x"]["Catch"]
        assert catch["ErrorEquals"] == ["States.ALL"]
        assert catch["ResultPath"] == "$.nodes.x.error"
        handled = inner[catch["Next"]]
        assert handled["Next"] == "cb__end"
        # The Retry still runs first; the other steps keep failing the run at their own state.
        assert inner["x"]["Retry"]
        assert "Catch" not in inner["cb"]
        assert wave["Next"] == "j"
        for scope in _scopes(asl):
            names = set(scope["States"])
            for name, state in scope["States"].items():
                for target in _targets(state):
                    assert target in names, f"{name} → {target} leaves its scope"

    def test_validation_accepts_what_compiles(self) -> None:
        nodes, edges = _with_end_branch("x")
        errors = validate_graph(nodes, edges, parallel_branches=True).errors
        assert not [e for e in errors if e.code == "PIPE_029"]

    def test_outside_a_parallel_branch_it_is_refused(self) -> None:
        nodes = [_node("a", config={"on_failure": "end_branch"}), _node("b")]
        edges = [_edge("a", "b")]
        with pytest.raises(AslGenerationError, match="ASL_006.*end_branch_not_in_branch"):
            _generate(nodes, edges)
        codes = [e.code for e in validate_graph(nodes, edges, parallel_branches=True).errors]
        assert "PIPE_029" in codes

    def test_a_primary_edge_out_of_the_branch_is_refused(self) -> None:
        nodes, edges = _with_end_branch("x", primary_exit=True)
        with pytest.raises(AslGenerationError, match="end_branch_feeds"):
            _generate(nodes, edges)
        errors = validate_graph(nodes, edges, parallel_branches=True).errors
        assert any(e.code == "PIPE_029" and "ordering-only" in e.message for e in errors)

    def test_a_task_token_step_cannot_end_its_branch(self) -> None:
        nodes, edges = _with_end_branch("tt")
        with pytest.raises(AslGenerationError, match="end_branch_kind"):
            _generate(nodes, edges)
