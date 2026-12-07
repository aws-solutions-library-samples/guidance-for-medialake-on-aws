"""PIPE_031 / PIPE_032: refuse routes and shapes the ASL compiler cannot honour.

These are temporary guards from the general-purpose pipeline-node gap analysis.
The compiler routes only conditional-branch and waiting human-review outputs; every
other output edge is an ordinary success edge, and a pipeline that branches is
compiled with one successor per node. ``tests/pipelines/infra/
test_sfn_routing_characterization.py`` pins the compiler behaviour each guard
stands in for.
"""

from __future__ import annotations

from types import SimpleNamespace

from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import (
    edge_route_key,
    validate_graph,
    validate_output_routes,
    validate_pipeline_configuration,
)


def _node(
    instance_id: str,
    node_type: str = "test-node",
    *,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    config: dict | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=instance_id,
        category=category,
        execution_pattern=pattern,
        configuration=config or {},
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


def _definition(*outputs: tuple[str, list[str]]) -> SimpleNamespace:
    return SimpleNamespace(
        connections=SimpleNamespace(
            inputs=[SimpleNamespace(name="in", types=["any"], kinds=["any"])],
            outputs=[SimpleNamespace(name=n, kinds=k, types=k) for n, k in outputs],
        )
    )


DEFINITIONS = {
    "test-node": _definition(("out", ["data"])),
    "load-output": _definition(("transcript", ["data"]), ("failure", ["error"])),
    "tmdb-lookup": _definition(("match", ["data"]), ("no_match", ["data"]), ("failure", ["error"])),
    "send-webhook": _definition(("delivered", ["data"]), ("rejected", ["data"])),
    "http-request": _definition(
        ("success", ["data"]), ("client_error", ["data"]), ("server_error", ["data"])
    ),
    "subtitle-parse": _definition(("segments", ["data"]), ("summary", ["data"])),
}


def _codes(nodes, edges, existing=frozenset()) -> list[str]:
    return [e.code for e in validate_output_routes(nodes, edges, DEFINITIONS, set(existing)).errors]


# ---------------------------------------------------------------------------
# PIPE_031 — output routes
# ---------------------------------------------------------------------------


class TestFailureOutputs:
    def test_failure_output_of_a_lambda_node_is_allowed(self) -> None:
        nodes = [_node("lo", "load-output"), _node("nxt"), _node("onfail")]
        edges = [_edge("lo", "nxt", "transcript"), _edge("lo", "onfail", "failure")]
        assert _codes(nodes, edges) == []

    def test_failure_output_of_a_container_node_is_refused(self) -> None:
        definitions = {**DEFINITIONS, "audio-proxy": _definition(("failure", ["error"]))}
        definitions["audio-proxy"].execution_pattern = "ecs_fargate"
        nodes = [_node("ap", "audio-proxy"), _node("onfail")]
        result = validate_output_routes(
            nodes, [_edge("ap", "onfail", "failure")], definitions, set()
        )
        assert [e.code for e in result.errors] == ["PIPE_031"]
        assert result.errors[0].instance_id == "ap"
        assert "container" in result.errors[0].message

    def test_failure_step_that_also_runs_on_success_is_refused(self) -> None:
        nodes = [_node("lo", "load-output"), _node("nxt"), _node("onfail")]
        edges = [
            _edge("lo", "nxt", "transcript"),
            _edge("lo", "onfail", "failure"),
            _edge("nxt", "onfail", "out"),
        ]
        result = validate_output_routes(nodes, edges, DEFINITIONS, set())
        assert [e.code for e in result.errors] == ["PIPE_031"]
        assert "also take input" in result.errors[0].message


class TestExclusiveOutcomesAreRouted:
    """send-webhook and tmdb-lookup outcomes compile to a Choice, so PIPE_031 allows them."""

    def test_tmdb_outcomes_are_allowed(self) -> None:
        nodes = [_node("tmdb", "tmdb-lookup"), _node("a"), _node("b")]
        edges = [_edge("tmdb", "a", "match"), _edge("tmdb", "b", "no_match")]
        assert _codes(nodes, edges) == []

    def test_send_webhook_outcomes_are_allowed_in_either_mode(self) -> None:
        for config in ({}, {"fail_on_error": False}):
            nodes = [_node("hook", "send-webhook", config=config), _node("ok"), _node("bad")]
            edges = [_edge("hook", "ok", "delivered"), _edge("hook", "bad", "rejected")]
            assert _codes(nodes, edges) == [], config

    def test_http_request_outcomes_are_allowed(self) -> None:
        nodes = [_node("call", "http-request"), _node("a"), _node("b"), _node("c")]
        edges = [
            _edge("call", "a", "success"),
            _edge("call", "b", "client_error"),
            _edge("call", "c", "server_error"),
        ]
        assert _codes(nodes, edges) == []

    def test_tmdb_failure_output_is_allowed(self) -> None:
        nodes = [_node("tmdb", "tmdb-lookup"), _node("onfail")]
        assert _codes(nodes, [_edge("tmdb", "onfail", "failure")]) == []


class TestUnaffectedShapes:
    def test_multi_output_data_node_is_allowed(self) -> None:
        nodes = [_node("sub", "subtitle-parse"), _node("a"), _node("b")]
        edges = [_edge("sub", "a", "segments"), _edge("sub", "b", "summary")]
        assert _codes(nodes, edges) == []

    def test_trigger_sources_are_ignored(self) -> None:
        trigger = _node("t", "load-output", category=NodeCategory.TRIGGER)
        assert _codes([trigger, _node("x")], [_edge("t", "x", "failure")]) == []

    def test_unknown_node_type_does_not_crash(self) -> None:
        # PIPE_014 owns unknown types; this guard falls back to the node's pattern.
        nodes = [_node("u", "not-in-catalog"), _node("x")]
        assert _codes(nodes, [_edge("u", "x", "failure")]) == []


class TestStoredEdgesAreGrandfathered:
    """An unsupported failure path already saved keeps saving; deploy still refuses it."""

    def _joins(self):
        nodes = [_node("lo", "load-output"), _node("nxt"), _node("onfail")]
        edge = _edge("lo", "onfail", "failure")
        edges = [_edge("lo", "nxt", "transcript"), edge, _edge("nxt", "onfail", "out")]
        return nodes, edges, edge

    def test_existing_edge_keeps_saving(self) -> None:
        nodes, edges, edge = self._joins()
        assert _codes(nodes, edges, existing={edge_route_key(edge)}) == []

    def test_edited_edge_is_refused(self) -> None:
        nodes, edges, edge = self._joins()
        stored = _edge("lo", "elsewhere", "failure")
        assert _codes(nodes, edges, existing={edge_route_key(stored)}) == ["PIPE_031"]

    def test_wrapper_passes_stored_edges_through(self) -> None:
        nodes, edges, edge = self._joins()
        fresh = validate_pipeline_configuration(
            nodes, edges, "Valid Name", node_definitions=DEFINITIONS
        )
        stored = validate_pipeline_configuration(
            nodes,
            edges,
            "Valid Name",
            node_definitions=DEFINITIONS,
            existing_edges={edge_route_key(edge)},
        )
        assert "PIPE_031" in [e.code for e in fresh.errors]
        assert "PIPE_031" not in [e.code for e in stored.errors]

    def test_guard_is_skipped_without_catalog_definitions(self) -> None:
        # Deploy validates without this wrapper; the compiler refuses with ASL_006.
        nodes, edges, _edge_ = self._joins()
        result = validate_pipeline_configuration(nodes, edges, "Valid Name")
        assert "PIPE_031" not in [e.code for e in result.errors]


# ---------------------------------------------------------------------------
# PIPE_032 — branching pipeline shapes
# ---------------------------------------------------------------------------


def _branch(instance_id: str = "cb") -> NodeConfig:
    return _node(instance_id, "conditional-branch", category=NodeCategory.FLOW)


def _review(instance_id: str = "rv", waits: bool = True) -> NodeConfig:
    return _node(
        instance_id,
        "human-review",
        category=NodeCategory.REVIEW,
        pattern=ExecutionPattern.HUMAN_APPROVAL,
        config={"waitForCompletion": waits},
    )


def _pipe024(nodes, edges) -> list:
    return [e for e in validate_graph(nodes, edges).errors if e.code == "PIPE_032"]


class TestBranchingShape:
    """PIPE_032 refuses only fan-outs the sequential plan cannot order.

    Fan-outs of plain steps (with or without a join), side chains that end on
    their own, and independent starting steps are ordered one after another and
    compile; ``tests/pipelines/infra/test_sfn_routing_characterization.py``
    checks the compiled paths.
    """

    def test_fan_out_after_a_branch_is_allowed(self) -> None:
        nodes = [_node("src"), _branch(), _node("a"), _node("a1"), _node("a2"), _node("d")]
        edges = [
            _edge("src", "cb"),
            _edge("cb", "a", "branch_x"),
            _edge("cb", "d", "default"),
            _edge("a", "a1"),
            _edge("a", "a2"),
        ]
        assert _pipe024(nodes, edges) == []

    def test_side_step_before_a_branch_is_allowed(self) -> None:
        nodes = [_node("src"), _node("side"), _branch(), _node("x"), _node("y")]
        edges = [
            _edge("src", "side"),
            _edge("src", "cb"),
            _edge("cb", "x", "branch_1"),
            _edge("cb", "y", "default"),
        ]
        assert _pipe024(nodes, edges) == []

    def test_independent_entry_node_is_allowed(self) -> None:
        nodes = [_node("r1"), _node("r2"), _branch(), _node("x"), _node("y")]
        edges = [_edge("r1", "cb"), _edge("cb", "x", "branch_1"), _edge("cb", "y", "default")]
        assert _pipe024(nodes, edges) == []

    def test_trigger_fan_out_that_joins_before_the_branch_is_allowed(self) -> None:
        trigger = _node("t", "manual-trigger", category=NodeCategory.TRIGGER)
        nodes = [trigger, _node("a"), _node("b"), _branch(), _node("x"), _node("y")]
        edges = [
            _edge("t", "a"),
            _edge("t", "b"),
            _edge("a", "cb"),
            _edge("b", "cb"),
            _edge("cb", "x", "branch_1"),
            _edge("cb", "y", "default"),
        ]
        assert _pipe024(nodes, edges) == []

    def test_two_branches_in_parallel_are_refused(self) -> None:
        nodes = [_node("src"), _branch("cb1"), _branch("cb2")] + [
            _node(n) for n in ("x1", "y1", "x2", "y2")
        ]
        edges = [
            _edge("src", "cb1"),
            _edge("src", "cb2"),
            _edge("cb1", "x1", "branch_1"),
            _edge("cb1", "y1", "default"),
            _edge("cb2", "x2", "branch_1"),
            _edge("cb2", "y2", "default"),
        ]
        errors = _pipe024(nodes, edges)
        assert [e.instance_id for e in errors] == ["src"]
        assert "cb1, cb2" in errors[0].message

    def test_side_step_that_feeds_a_branch_outcome_is_refused(self) -> None:
        nodes = [_node("src"), _node("a"), _branch(), _node("x"), _node("j")]
        edges = [
            _edge("src", "a"),
            _edge("src", "cb"),
            _edge("a", "j"),
            _edge("cb", "x", "branch_1"),
            _edge("cb", "j", "default"),
        ]
        assert [e.instance_id for e in _pipe024(nodes, edges)] == ["src"]

    def test_two_entry_nodes_that_each_reach_a_branch_are_refused(self) -> None:
        nodes = [_node("r1"), _node("r2"), _branch("cb1"), _branch("cb2")] + [
            _node(n) for n in ("x1", "y1", "x2", "y2")
        ]
        edges = [
            _edge("r1", "cb1"),
            _edge("r2", "cb2"),
            _edge("cb1", "x1", "branch_1"),
            _edge("cb1", "y1", "default"),
            _edge("cb2", "x2", "branch_1"),
            _edge("cb2", "y2", "default"),
        ]
        errors = _pipe024(nodes, edges)
        assert len(errors) == 1 and errors[0].instance_id is None
        assert "r1, r2" in errors[0].message

    def test_branch_rejoin_is_allowed(self) -> None:
        nodes = [_node("src"), _branch(), _node("x"), _node("y"), _node("j")]
        edges = [
            _edge("src", "cb"),
            _edge("cb", "x", "branch_1"),
            _edge("cb", "y", "default"),
            _edge("x", "j"),
            _edge("y", "j"),
        ]
        assert _pipe024(nodes, edges) == []

    def test_fan_out_without_a_branch_is_allowed(self) -> None:
        # No router → wave compilation, which runs parallel steps concurrently.
        nodes = [_node("r1"), _node("r2"), _node("src"), _node("a"), _node("b")]
        edges = [_edge("src", "a"), _edge("src", "b")]
        assert _pipe024(nodes, edges) == []

    def test_decision_routed_review_counts_as_a_branch(self) -> None:
        nodes = [_node("src"), _review(), _branch()] + [_node(n) for n in ("ok", "x", "y")]
        edges = [
            _edge("src", "rv"),
            _edge("src", "cb"),
            _edge("rv", "ok", "approved"),
            _edge("cb", "x", "branch_1"),
            _edge("cb", "y", "default"),
        ]
        assert [e.instance_id for e in _pipe024(nodes, edges)] == ["src"]

    def test_outcome_wired_to_two_steps_is_refused(self) -> None:
        nodes = [_node("tmdb", "tmdb-lookup"), _node("a"), _node("b")]
        edges = [_edge("tmdb", "a", "match"), _edge("tmdb", "b", "match")]
        errors = _pipe024(nodes, edges)
        assert [e.instance_id for e in errors] == ["tmdb"]
        assert "match outcome to 2 steps (a, b)" in errors[0].message

    def test_review_decision_wired_to_two_steps_is_refused(self) -> None:
        nodes = [_node("src"), _review(), _node("a"), _node("b")]
        edges = [_edge("src", "rv"), _edge("rv", "a", "approved"), _edge("rv", "b", "approved")]
        assert [e.instance_id for e in _pipe024(nodes, edges)] == ["rv"]

    def test_routed_exclusive_node_counts_as_a_branch(self) -> None:
        nodes = [_node("src"), _node("tmdb", "tmdb-lookup"), _branch()] + [
            _node(n) for n in ("hit", "x", "y")
        ]
        edges = [
            _edge("src", "tmdb"),
            _edge("src", "cb"),
            _edge("tmdb", "hit", "match"),
            _edge("cb", "x", "branch_1"),
            _edge("cb", "y", "default"),
        ]
        assert [e.instance_id for e in _pipe024(nodes, edges)] == ["src"]

    def test_non_waiting_review_is_not_a_branch(self) -> None:
        nodes = [_node("src"), _review(waits=False), _node("a"), _node("b")]
        edges = [_edge("src", "rv"), _edge("rv", "a", "review_created"), _edge("rv", "b")]
        assert _pipe024(nodes, edges) == []

    def test_unconnected_map_processor_is_not_an_entry_node(self) -> None:
        # A map-items processor sits unconnected on the canvas by design and runs
        # inside the Map, so it must not count as a second starting step.
        mapper = _node(
            "map",
            "map-items",
            category=NodeCategory.FLOW,
            config={"processor": {"node_instance_id": "proc"}},
        )
        nodes = [_node("src"), mapper, _node("proc"), _branch(), _node("x"), _node("y")]
        edges = [
            _edge("src", "map"),
            _edge("map", "cb"),
            _edge("cb", "x", "branch_1"),
            _edge("cb", "y", "default"),
        ]
        assert _pipe024(nodes, edges) == []
