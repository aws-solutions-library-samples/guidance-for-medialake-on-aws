"""Characterization of how the ASL compiler handles output routes and branching shapes.

Pins the defects the general-purpose pipeline-node gap analysis
 found,
so each fix is visible when it lands:

* ``xfail(strict=True)`` tests (none left) assert the intended behaviour of what is not
  fixed yet. They fail today; when a
  fix makes one pass, strict mode turns the XPASS into a failure so the marker — and
  the temporary validation guard it backs (PIPE_031 / PIPE_032) — is removed in the
  same change.
* ``TestBranchingPipelines`` checks the sequential plan (``domain.sequential_plan``):
  PIPE_032 refuses exactly the fan-outs the compiler rejects with ``ASL_005``, every
  other branching pipeline compiles with no unreachable state, and on every path
  through the compiled machine each step runs once, after its inputs, with every
  successor of a non-router step.
"""

from __future__ import annotations

from typing import Any

import pytest
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig, PipelineSettings
from domain.validation import validate_graph
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st
from infra.sfn_generator import AslGenerationError, SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    node_type: str = "test-node",
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    config: dict | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=instance_id,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        retry_policy=None,
        configuration=config or {},
    )


def _delay(instance_id: str) -> NodeConfig:
    return _node(instance_id, "delay", NodeCategory.FLOW, {"flow_type": "wait", "seconds": 5})


def _branch(instance_id: str = "cb") -> NodeConfig:
    return _node(instance_id, "conditional-branch", NodeCategory.FLOW)


def _edge(source: str, target: str, handle: str = "") -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}-{handle}->{target}",
        source=source,
        source_handle=handle,
        target=target,
        target_handle="in",
        data_type="any",
    )


def _compile(nodes: list[NodeConfig], edges: list[EdgeConfig]) -> dict[str, Any]:
    arns = {n.alias: f"arn:aws:lambda:us-east-1:000000000000:function:{n.alias}" for n in nodes}
    return SfnDefinitionGenerator().generate(nodes, edges, PipelineSettings(), lambda_arns=arns)


def _targets(state: dict[str, Any]) -> list[str]:
    out = [state[k] for k in ("Next", "Default") if k in state]
    out += [c["Next"] for c in state.get("Choices", []) if "Next" in c]
    out += [c["Next"] for c in state.get("Catch", []) if "Next" in c]
    return out


def _walk(states: dict[str, Any], start: str) -> set[str]:
    """Names reachable from ``start`` within one ``States`` scope."""
    seen: set[str] = set()
    stack = [start]
    while stack:
        name = stack.pop()
        if name in seen or name not in states:
            continue
        seen.add(name)
        stack.extend(_targets(states[name]))
    return seen


def _unreachable(asl: dict[str, Any]) -> list[str]:
    """Every state (at top level or inside a Parallel branch) no path reaches."""
    missing: list[str] = []
    scopes = [asl]
    while scopes:
        scope = scopes.pop()
        states = scope["States"]
        reached = _walk(states, scope["StartAt"])
        missing += sorted(set(states) - reached)
        for name in reached:
            scopes.extend(states[name].get("Branches", []))
    return missing


def _all_states(asl: dict[str, Any]) -> dict[str, dict[str, Any]]:
    flat: dict[str, dict[str, Any]] = {}
    scopes = [asl]
    while scopes:
        scope = scopes.pop()
        for name, state in scope["States"].items():
            flat[name] = state
            scopes.extend(state.get("Branches", []))
    return flat


def _routes_on(asl: dict[str, Any], alias: str) -> bool:
    """True when a Choice state routes on ``alias``'s ``routed_to``."""
    variable = f"$.nodes.{alias}.routed_to"
    for state in _all_states(asl).values():
        if state.get("Type") == "Choice" and any(
            c.get("Variable") == variable for c in state.get("Choices", [])
        ):
            return True
    return False


def _input_source_ids(asl: dict[str, Any], state_name: str) -> list[str]:
    state = _all_states(asl)[state_name]
    sources = state["Parameters"]["Payload"]["context"]["input_sources"]
    return [s["instance_id"] for s in sources]


def _reached_from_catch(asl: dict[str, Any], state_name: str) -> set[str]:
    states = _all_states(asl)
    reached: set[str] = set()
    for catch in states[state_name].get("Catch", []):
        reached |= _walk(states, catch["Next"])
    return reached


# ---------------------------------------------------------------------------
# Exclusive outputs (P2) — backs PIPE_031 for send-webhook and tmdb-lookup
# ---------------------------------------------------------------------------


class TestExclusiveOutputs:
    """send-webhook and tmdb-lookup route on their outcome (domain.exclusive_outputs)."""

    def test_routes_on_detects_an_existing_router(self) -> None:
        # Positive control: a conditional-branch is routed.
        nodes, edges = _shape_branch_rejoin()
        assert _routes_on(_compile(nodes, edges), "cb")

    def test_send_webhook_routes_delivered_and_rejected(self) -> None:
        nodes = [
            _node("src"),
            _node("hook", "send-webhook", NodeCategory.FLOW, {"fail_on_error": False}),
            _node("ok"),
            _node("bad"),
        ]
        edges = [
            _edge("src", "hook"),
            _edge("hook", "ok", "delivered"),
            _edge("hook", "bad", "rejected"),
        ]
        asl = _compile(nodes, edges)
        assert _routes_on(asl, "hook")
        choice = asl["States"]["hook__choice"]
        assert {c["StringEquals"]: c["Next"] for c in choice["Choices"]} == {
            "delivered": "ok",
            "rejected": "bad",
        }
        assert "Default" not in choice
        assert asl["States"]["hook"]["ResultSelector"]["routed_to.$"] == "$.Payload.routed_to"
        assert _unreachable(asl) == []

    def test_tmdb_lookup_routes_match_and_no_match(self) -> None:
        nodes = [_node("src"), _node("tmdb", "tmdb-lookup"), _node("hit"), _node("miss")]
        edges = [
            _edge("src", "tmdb"),
            _edge("tmdb", "hit", "match"),
            _edge("tmdb", "miss", "no_match"),
        ]
        asl = _compile(nodes, edges)
        assert _routes_on(asl, "tmdb")
        assert _unreachable(asl) == []

    def test_unwired_outcome_ends_the_run(self) -> None:
        nodes = [_node("src"), _node("tmdb", "tmdb-lookup"), _node("write")]
        asl = _compile(nodes, [_edge("src", "tmdb"), _edge("tmdb", "write", "match")])
        choice = asl["States"]["tmdb__choice"]
        assert choice["Default"] == "tmdb__done"
        assert asl["States"]["tmdb__done"]["Type"] == "Succeed"
        assert [c["StringEquals"] for c in choice["Choices"]] == ["match"]

    def test_routed_task_keeps_its_ordinary_retry_and_no_catch(self) -> None:
        plain = _compile(
            [_node("src"), _node("tmdb", "tmdb-lookup"), _node("w")],
            [_edge("src", "tmdb"), _edge("tmdb", "w")],
        )["States"]["tmdb"]
        routed = _compile(
            [_node("src"), _node("tmdb", "tmdb-lookup"), _node("w")],
            [_edge("src", "tmdb"), _edge("tmdb", "w", "match")],
        )["States"]["tmdb"]
        assert routed["Retry"] == plain["Retry"]
        assert "Catch" not in routed and "Catch" not in plain
        assert routed["Parameters"] == plain["Parameters"]
        assert routed["Next"] == "tmdb__choice"

    def test_outcome_wired_to_two_steps_is_refused(self) -> None:
        nodes = [_node("src"), _node("tmdb", "tmdb-lookup"), _node("a"), _node("b")]
        edges = [
            _edge("src", "tmdb"),
            _edge("tmdb", "a", "match"),
            _edge("tmdb", "b", "match"),
        ]
        assert any(e.code == "PIPE_032" for e in validate_graph(nodes, edges).errors)
        with pytest.raises(AslGenerationError) as err:
            _compile(nodes, edges)
        assert err.value.code == "ASL_003"

    def test_unrouted_exclusive_node_compiles_as_a_plain_step(self) -> None:
        # Nothing wired to an outcome → nothing to route; wave mode, no Choice.
        nodes = [_node("src"), _node("hook", "send-webhook", NodeCategory.FLOW)]
        asl = _compile(nodes, [_edge("src", "hook")])
        assert not _routes_on(asl, "hook")
        assert asl["States"]["hook"].get("End") is True

    def test_naming_plan_and_compiler_manifest_include_the_router(self) -> None:
        from domain.compiler_manifest import build_compiler_manifest

        nodes = [_node("src"), _node("tmdb", "tmdb-lookup"), _node("write")]
        edges = [_edge("src", "tmdb"), _edge("tmdb", "write", "match")]
        asl = _compile(nodes, edges)
        gen = SfnDefinitionGenerator()
        states, choices, approvals = gen.naming_plan(nodes, edges)
        assert choices == {"tmdb": "tmdb__choice"}
        assert gen.wave_membership(nodes, edges) == {}
        manifest = build_compiler_manifest(
            asl,
            state_names=states,
            choice_state_names=choices,
            approval_choice_names=approvals,
            nodes_by_id={
                n.instance_id: {"node_type": n.node_type, "alias": n.alias} for n in nodes
            },
            pipeline_id="p",
            pipeline_version=1,
            sfn_definition_hash="h",
            generated_at="t",
        )
        assert manifest["states"]["tmdb__choice"]["state_kind"] == "router"
        assert manifest["states"]["tmdb__done"]["owner_state"] == "tmdb"

    def test_multi_output_data_node_keeps_every_successor(self) -> None:
        # Produced together, so never routed: every wired step runs.
        nodes = [_node("src"), _node("sub", "subtitle-parse"), _node("lane"), _node("summary")]
        edges = [
            _edge("src", "sub"),
            _edge("sub", "lane", "segments"),
            _edge("sub", "summary", "summary"),
        ]
        asl = _compile(nodes, edges)
        assert _unreachable(asl) == []
        assert not _routes_on(asl, "sub")
        assert {"lane", "summary"} <= set(_all_states(asl))


# ---------------------------------------------------------------------------
# Failure outputs (P3) — backs PIPE_031 for error-kind outputs
# ---------------------------------------------------------------------------


class TestFailureOutputs:
    """A wired failure output runs on failure, then the run fails with the original error."""

    def _wave(self):
        nodes = [_node("src"), _node("lo", "load-output"), _node("nxt"), _node("onfail")]
        edges = [
            _edge("src", "lo"),
            _edge("lo", "nxt", "transcript"),
            _edge("lo", "onfail", "failure"),
        ]
        return nodes, edges

    def test_wave_mode_failure_output_runs_only_on_failure(self) -> None:
        nodes, edges = self._wave()
        asl = _compile(nodes, edges)
        assert "onfail" in _reached_from_catch(asl, "lo")
        # Not on the success path any more: lo goes straight to nxt.
        assert asl["States"]["lo"]["Next"] == "nxt"
        assert _unreachable(asl) == []

    def test_sequential_mode_failure_output_runs_only_on_failure(self) -> None:
        nodes = [
            _node("src"),
            _branch(),
            _node("lo", "load-output"),
            _node("dflt"),
            _node("nxt"),
            _node("onfail"),
        ]
        edges = [
            _edge("src", "cb"),
            _edge("cb", "lo", "branch_1"),
            _edge("cb", "dflt", "default"),
            _edge("lo", "nxt", "transcript"),
            _edge("lo", "onfail", "failure"),
        ]
        asl = _compile(nodes, edges)
        assert "onfail" in _reached_from_catch(asl, "lo")
        assert asl["States"]["lo"]["Next"] == "nxt"
        assert _unreachable(asl) == []

    def test_failure_path_shape(self) -> None:
        nodes, edges = self._wave()
        states = _compile(nodes, edges)["States"]
        assert states["lo"]["Catch"] == [
            {"ErrorEquals": ["States.ALL"], "ResultPath": "$.nodes.lo.error", "Next": "lo__failure"}
        ]
        assert "Handle_lo_Error" not in states
        assert states["lo__failure"]["Next"] == "lo__failure_write"
        write = states["lo__failure_write"]
        assert write["Resource"] == "arn:aws:states:::aws-sdk:s3:putObject"
        assert "nodes/lo__failure/output.json" in write["Parameters"]["Key.$"]
        assert write["Next"] == "onfail"
        assert write["Catch"][0]["Next"] == "lo__failed"
        assert states["onfail"]["Next"] == "lo__failed"
        assert states["lo__failed"] == {
            "Type": "Fail",
            "Comment": "'lo' failed; its failure output ran first.",
            "ErrorPath": "$.nodes.lo.error.Error",
            "CausePath": "$.nodes.lo.error.Cause",
        }

    def test_handler_reads_the_failure_under_the_failed_alias(self) -> None:
        nodes, edges = self._wave()
        states = _all_states(_compile(nodes, edges))
        context = states["onfail"]["Parameters"]["Payload"]["context"]
        assert context["input_sources"] == [
            {"instance_id": "lo__failure", "alias": "lo", "handle": "failure"}
        ]
        assert context["alias_map"] == {"lo": "lo__failure"}
        # {{nodes.lo.output.error}} resolves through `aliases` in every runtime.
        assert context["aliases"]["lo"] == "lo__failure"
        # ...for the failure path only: the success path still reads lo itself.
        assert states["nxt"]["Parameters"]["Payload"]["context"]["aliases"]["lo"] == "lo"

    def test_failure_path_inside_a_parallel_wave_stays_in_its_branch(self) -> None:
        nodes = [_node("src"), _node("lo", "load-output"), _node("side"), _node("onfail")]
        edges = [
            _edge("src", "lo"),
            _edge("src", "side"),
            _edge("lo", "onfail", "failure"),
        ]
        asl = _compile(nodes, edges)
        wave = next(st for st in asl["States"].values() if st.get("Type") == "Parallel")
        branch = next(b for b in wave["Branches"] if b["StartAt"] == "lo")
        assert {"lo", "lo__failure", "lo__failure_write", "onfail", "lo__failed"} <= set(
            branch["States"]
        )
        assert "onfail" not in asl["States"]
        assert _unreachable(asl) == []
        gen = SfnDefinitionGenerator()
        assert list(gen.wave_membership(nodes, edges).values()) == [["lo", "side"]]

    def test_handler_chain_runs_in_dependency_order(self) -> None:
        nodes = [_node("src"), _node("lo", "load-output"), _node("note"), _node("page")]
        edges = [
            _edge("src", "lo"),
            _edge("lo", "note", "failure"),
            _edge("note", "page"),
        ]
        states = _compile(nodes, edges)["States"]
        assert states["lo__failure_write"]["Next"] == "note"
        assert states["note"]["Next"] == "page"
        assert states["page"]["Next"] == "lo__failed"
        assert _input_source_ids({"States": states, "StartAt": "src"}, "page") == ["note"]

    def test_routed_exclusive_node_can_route_its_failure_too(self) -> None:
        nodes = [_node("src"), _node("tmdb", "tmdb-lookup"), _node("hit"), _node("onfail")]
        edges = [
            _edge("src", "tmdb"),
            _edge("tmdb", "hit", "match"),
            _edge("tmdb", "onfail", "failure"),
        ]
        asl = _compile(nodes, edges)
        rules = {c["StringEquals"]: c["Next"] for c in asl["States"]["tmdb__choice"]["Choices"]}
        assert rules == {"match": "hit"}
        assert "onfail" in _reached_from_catch(asl, "tmdb")
        assert _unreachable(asl) == []

    def test_compiler_manifest_attributes_the_failure_states(self) -> None:
        from domain.compiler_manifest import build_compiler_manifest

        nodes, edges = self._wave()
        asl = _compile(nodes, edges)
        states, choices, approvals = SfnDefinitionGenerator().naming_plan(nodes, edges)
        manifest = build_compiler_manifest(
            asl,
            state_names=states,
            choice_state_names=choices,
            approval_choice_names=approvals,
            nodes_by_id={
                n.instance_id: {"node_type": n.node_type, "alias": n.alias} for n in nodes
            },
            pipeline_id="p",
            pipeline_version=1,
            sfn_definition_hash="h",
            generated_at="t",
        )
        assert manifest["states"]["onfail"]["state_kind"] == "node"
        for synthetic in ("lo__failure", "lo__failure_write", "lo__failed"):
            assert manifest["states"][synthetic]["owner_state"] == "lo"


def _failure_shape(kind: str):
    nodes = [_node("src"), _node("lo", "load-output"), _node("nxt"), _node("onfail")]
    edges = [_edge("src", "lo"), _edge("lo", "nxt", "transcript"), _edge("lo", "onfail", "failure")]
    if kind == "joins_success":
        edges.append(_edge("nxt", "onfail"))
    elif kind == "router":
        nodes += [_branch(), _node("x"), _node("y")]
        edges += [_edge("onfail", "cb"), _edge("cb", "x", "branch_1"), _edge("cb", "y", "default")]
    elif kind == "shared":
        nodes += [_node("lo2", "load-output")]
        edges += [_edge("src", "lo2"), _edge("lo2", "onfail", "failure")]
    elif kind == "fails_itself":
        nodes[-1] = _node("onfail", "load-output")
        nodes.append(_node("deeper"))
        edges.append(_edge("onfail", "deeper", "failure"))
    elif kind == "source_kind":
        nodes[1] = NodeConfig(
            instance_id="lo",
            node_type="audio-proxy",
            alias="lo",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.ECS_FARGATE,
            configuration={},
        )
    return nodes, edges


class TestUnsupportedFailurePaths:
    """Validation (PIPE_031) and the compiler (ASL_006) refuse the same paths."""

    @pytest.mark.parametrize(
        "kind", ["joins_success", "router", "shared", "fails_itself", "source_kind"]
    )
    def test_refused_by_both(self, kind: str) -> None:
        from types import SimpleNamespace

        from domain.validation import validate_output_routes

        nodes, edges = _failure_shape(kind)
        definitions = {
            n.node_type: SimpleNamespace(execution_pattern=n.execution_pattern.value) for n in nodes
        }
        errors = validate_output_routes(nodes, edges, definitions, set()).errors
        assert [e.code for e in errors] and {e.code for e in errors} == {"PIPE_031"}
        with pytest.raises(AslGenerationError) as err:
            _compile(nodes, edges)
        assert err.value.code == "ASL_006"
        assert kind in err.value.message


# ---------------------------------------------------------------------------
# Native control pass-through (P4)
# ---------------------------------------------------------------------------


class TestNativeControlPassThrough:
    def test_input_source_helper_reads_a_plain_edge(self) -> None:
        # Positive control: without a native control in between, c reads src.
        asl = _compile([_node("src"), _node("c")], [_edge("src", "c")])
        assert _input_source_ids(asl, "c") == ["src"]

    def test_node_after_delay_reads_the_delays_upstream(self) -> None:
        nodes = [_node("src"), _delay("d"), _node("c")]
        asl = _compile(nodes, [_edge("src", "d"), _edge("d", "c")])
        assert asl["States"]["d"]["Type"] == "Wait"
        assert _input_source_ids(asl, "c") == ["src"]

    def test_chained_delays_pass_through_to_the_last_real_node(self) -> None:
        nodes = [_node("src"), _delay("d1"), _delay("d2"), _node("c")]
        edges = [_edge("src", "d1"), _edge("d1", "d2"), _edge("d2", "c")]
        assert _input_source_ids(_compile(nodes, edges), "c") == ["src"]

    def test_delay_beside_a_direct_edge_keeps_one_source(self) -> None:
        nodes = [_node("src"), _delay("d"), _node("c")]
        edges = [_edge("src", "d"), _edge("d", "c"), _edge("src", "c", "extra")]
        sources = _all_states(_compile(nodes, edges))["c"]["Parameters"]["Payload"]["context"][
            "input_sources"
        ]
        assert [s["instance_id"] for s in sources] == ["src"]

    def test_node_after_a_root_delay_has_no_sources(self) -> None:
        # The trigger seeds this node's input.json (domain.entry_nodes) instead.
        nodes = [_delay("d"), _node("c")]
        assert _input_source_ids(_compile(nodes, [_edge("d", "c")]), "c") == []

    def test_lambda_flow_node_is_not_passed_through(self) -> None:
        # A FLOW node without flow_type (send-email) runs a Lambda and writes output.
        nodes = [_node("src"), _node("mail", "send-email", NodeCategory.FLOW), _node("c")]
        asl = _compile(nodes, [_edge("src", "mail"), _edge("mail", "c")])
        assert _input_source_ids(asl, "c") == ["mail"]


# ---------------------------------------------------------------------------
# Branching shapes (P1) — backs PIPE_032
# ---------------------------------------------------------------------------


def _shape_fan_out_after_branch():
    nodes = [_node("src"), _branch(), _node("a"), _node("a1"), _node("a2"), _node("d")]
    edges = [
        _edge("src", "cb"),
        _edge("cb", "a", "branch_x"),
        _edge("cb", "d", "default"),
        _edge("a", "a1"),
        _edge("a", "a2"),
    ]
    return nodes, edges


def _shape_fan_out_and_join_inside_branch():
    nodes = [_node("src"), _branch(), _node("a"), _node("p"), _node("q"), _node("j"), _node("d")]
    edges = [
        _edge("src", "cb"),
        _edge("cb", "a", "branch_x"),
        _edge("cb", "d", "default"),
        _edge("a", "p"),
        _edge("a", "q"),
        _edge("p", "j"),
        _edge("q", "j"),
        _edge("d", "j"),
    ]
    return nodes, edges


def _shape_fan_out_before_branch():
    nodes = [_node("src"), _node("side"), _branch(), _node("x"), _node("y")]
    edges = [
        _edge("src", "side"),
        _edge("src", "cb"),
        _edge("cb", "x", "branch_1"),
        _edge("cb", "y", "default"),
    ]
    return nodes, edges


def _shape_two_entries():
    nodes = [_node("r1"), _node("r2"), _branch(), _node("x"), _node("y")]
    edges = [_edge("r1", "cb"), _edge("cb", "x", "branch_1"), _edge("cb", "y", "default")]
    return nodes, edges


def _shape_branch_rejoin():
    nodes = [_node("src"), _branch(), _node("x"), _node("y"), _node("j")]
    edges = [
        _edge("src", "cb"),
        _edge("cb", "x", "branch_1"),
        _edge("cb", "y", "default"),
        _edge("x", "j"),
        _edge("y", "j"),
    ]
    return nodes, edges


def _shape_two_routers_in_parallel():
    nodes = [
        _node("src"),
        _branch("cb1"),
        _branch("cb2"),
        _node("x1"),
        _node("y1"),
        _node("x2"),
        _node("y2"),
    ]
    edges = [
        _edge("src", "cb1"),
        _edge("src", "cb2"),
        _edge("cb1", "x1", "branch_1"),
        _edge("cb1", "y1", "default"),
        _edge("cb2", "x2", "branch_1"),
        _edge("cb2", "y2", "default"),
    ]
    return nodes, edges


def _shape_side_step_joins_a_branch():
    # `a` runs beside the branch but feeds `j`, which is also one of the branch's
    # outcomes. Running `a` first would make `j` run on every path, not only the
    # default one, so the compiler refuses rather than guess.
    nodes = [_node("src"), _node("a"), _branch(), _node("x"), _node("j")]
    edges = [
        _edge("src", "a"),
        _edge("src", "cb"),
        _edge("a", "j"),
        _edge("cb", "x", "branch_1"),
        _edge("cb", "j", "default"),
    ]
    return nodes, edges


def _shape_fan_out_without_branch():
    nodes = [_node("src"), _node("a"), _node("b"), _node("j")]
    edges = [_edge("src", "a"), _edge("src", "b"), _edge("a", "j"), _edge("b", "j")]
    return nodes, edges


def _shape_branch_with_map_processor():
    # The processor is unconnected on purpose; it compiles inside the Map.
    mapper = NodeConfig(
        instance_id="map",
        node_type="map-items",
        alias="map",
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
            "processor": {"node_instance_id": "proc"},
            "failure_policy": {"mode": "fail_fast"},
            "reduce": {"strategy": "manifest"},
        },
    )
    nodes = [_node("src"), mapper, _node("proc"), _branch(), _node("x"), _node("y")]
    edges = [
        _edge("src", "map"),
        _edge("map", "cb"),
        _edge("cb", "x", "branch_1"),
        _edge("cb", "y", "default"),
    ]
    return nodes, edges


_SHAPES = {
    "fan_out_after_branch": _shape_fan_out_after_branch,
    "fan_out_and_join_inside_branch": _shape_fan_out_and_join_inside_branch,
    "fan_out_before_branch": _shape_fan_out_before_branch,
    "two_entries": _shape_two_entries,
    "branch_rejoin": _shape_branch_rejoin,
    "two_routers_in_parallel": _shape_two_routers_in_parallel,
    "side_step_joins_a_branch": _shape_side_step_joins_a_branch,
    "fan_out_without_branch": _shape_fan_out_without_branch,
    "branch_with_map_processor": _shape_branch_with_map_processor,
}
_REFUSED = {"two_routers_in_parallel", "side_step_joins_a_branch"}


# ---------------------------------------------------------------------------
# Path checking: walk every execution path of a compiled sequential machine
# ---------------------------------------------------------------------------


def _paths(asl: dict[str, Any]) -> list[list[str]]:
    """Every success path from StartAt to End, as the ordered state names visited.

    Choice states fork; Catch routes (failures) are not success paths. Only
    sequential (branching) machines are walked, so there are no Parallel states.
    """
    states = asl["States"]
    out: list[list[str]] = []
    stack: list[tuple[str, list[str]]] = [(asl["StartAt"], [])]
    while stack:
        name, path = stack.pop()
        state = states[name]
        assert state.get("Type") != "Parallel", "sequential machines have no Parallel"
        path = [*path, name]
        if state.get("Type") == "Choice":
            for target in [c["Next"] for c in state.get("Choices", [])] + (
                [state["Default"]] if "Default" in state else []
            ):
                stack.append((target, path))
        elif state.get("End") or state.get("Type") in {"Succeed", "Fail"}:
            out.append(path)
        else:
            stack.append((state["Next"], path))
    return out


def _check_every_path(
    nodes: list[NodeConfig], edges: list[EdgeConfig], asl: dict[str, Any]
) -> None:
    """Each step runs once, after its inputs, and with every non-router successor."""
    ids = {n.instance_id for n in nodes}
    routers = {n.instance_id for n in nodes if n.node_type in {"conditional-branch", "tmdb-lookup"}}
    succ: dict[str, set[str]] = {i: set() for i in ids}
    pred: dict[str, set[str]] = {i: set() for i in ids}
    for e in edges:
        if e.source in ids and e.target in ids:
            succ[e.source].add(e.target)
            pred[e.target].add(e.source)
    paths = _paths(asl)
    assert paths, "the machine has no path to End"
    for path in paths:
        ran = [p for p in path if p in ids]
        assert len(ran) == len(set(ran)), f"a step ran twice on {path}"
        position = {nid: i for i, nid in enumerate(ran)}
        for nid in ran:
            assert not pred[nid] or pred[nid] & set(ran[: position[nid]]), (
                f"{nid} ran although none of its inputs ran before it on {path}"
            )
        for nid in ran:
            for s in succ[nid]:
                if nid in routers:
                    continue
                assert s in position, f"{nid} ran but its successor {s} did not on {path}"
                assert position[nid] < position[s], f"{s} ran before its input {nid} on {path}"


class TestBranchingPipelines:
    """PIPE_032 refuses a fan-out exactly when the compiler rejects it."""

    @pytest.mark.parametrize("shape", sorted(_SHAPES))
    def test_guard_and_compiler_agree(self, shape: str) -> None:
        nodes, edges = _SHAPES[shape]()
        refused = any(e.code == "PIPE_032" for e in validate_graph(nodes, edges).errors)
        assert refused == (shape in _REFUSED)
        if refused:
            with pytest.raises(AslGenerationError) as err:
                _compile(nodes, edges)
            assert err.value.code == "ASL_005"
            return
        asl = _compile(nodes, edges)
        assert _unreachable(asl) == []

    @pytest.mark.parametrize(
        "shape",
        sorted(s for s in _SHAPES if s not in _REFUSED and s != "fan_out_without_branch"),
    )
    def test_every_path_runs_every_required_step(self, shape: str) -> None:
        nodes, edges = _SHAPES[shape]()
        _check_every_path(nodes, edges, _compile(nodes, edges))

    def test_side_step_runs_before_the_branch(self) -> None:
        nodes, edges = _shape_fan_out_before_branch()
        asl = _compile(nodes, edges)
        assert asl["States"]["src"]["Next"] == "side"
        assert asl["States"]["side"]["Next"] == "cb"

    def test_independent_entry_runs_first(self) -> None:
        nodes, edges = _shape_two_entries()
        asl = _compile(nodes, edges)
        assert asl["StartAt"] == "r2"
        assert asl["States"]["r2"]["Next"] == "r1"

    def test_branch_rejoin_reads_both_branches(self) -> None:
        # The XOR rejoin works today; the join node lists both branches and reads
        # whichever ran (the middleware skips the one that did not).
        nodes, edges = _shape_branch_rejoin()
        asl = _compile(nodes, edges)
        assert sorted(_input_source_ids(asl, "j")) == ["x", "y"]

    def test_serialized_steps_still_read_their_own_inputs(self) -> None:
        # Ordering changes Next only; each step still reads its inbound edges.
        nodes, edges = _shape_fan_out_and_join_inside_branch()
        asl = _compile(nodes, edges)
        assert _input_source_ids(asl, "q") == ["a"]
        assert sorted(_input_source_ids(asl, "j")) == ["d", "p", "q"]


# ---------------------------------------------------------------------------
# Property: random branching DAGs
# ---------------------------------------------------------------------------


@st.composite
def _branching_dags(draw):
    size = draw(st.integers(min_value=3, max_value=8))
    ids = [f"n{i}" for i in range(size)]
    pairs = [(i, j) for i in range(size) for j in range(i + 1, size)]
    chosen = draw(st.lists(st.sampled_from(pairs), unique=True, max_size=12)) if pairs else []
    out: dict[int, list[int]] = {i: [] for i in range(size)}
    for i, j in sorted(chosen):
        out[i].append(j)
    router_candidates = [i for i in range(size) if len(out[i]) >= 2]
    lookup_candidates = [i for i in range(size) if 1 <= len(out[i]) <= 2]
    routers = set(
        draw(st.lists(st.sampled_from(router_candidates), unique=True)) if router_candidates else []
    )
    lookups = (
        set(
            draw(st.lists(st.sampled_from(lookup_candidates), unique=True))
            if lookup_candidates
            else []
        )
        - routers
    )
    if not routers and not lookups:
        return None
    nodes = [
        _branch(ids[i])
        if i in routers
        else _node(ids[i], "tmdb-lookup")
        if i in lookups
        else _node(ids[i])
        for i in range(size)
    ]
    edges = []
    for i in range(size):
        for k, j in enumerate(out[i]):
            if i in routers:
                handle = "default" if k == 0 else f"branch_{k}"
            elif i in lookups:
                handle = ("match", "no_match")[k]
            else:
                handle = ""
            edges.append(_edge(ids[i], ids[j], handle))
    return nodes, edges


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.filter_too_much])
@given(_branching_dags())
def test_random_branching_pipelines(graph) -> None:
    """Refused ⇔ ASL_005; otherwise no unreachable state and every path is complete."""
    if graph is None:
        event("no router")
        return
    nodes, edges = graph
    refused = any(e.code == "PIPE_032" for e in validate_graph(nodes, edges).errors)
    try:
        asl = _compile(nodes, edges)
    except AslGenerationError as err:
        event("refused")
        assert err.code == "ASL_005"
        assert refused
        return
    event("compiled")
    assert not refused
    assert _unreachable(asl) == []
    _check_every_path(nodes, edges, asl)
