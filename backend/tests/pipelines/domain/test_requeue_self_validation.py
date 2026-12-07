"""PIPE_041: a ``requeue-self`` node's self-recursion stays bounded."""

from __future__ import annotations

from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import validate_composition_cycles, validate_graph


def _node(instance_id, node_type, alias, category=NodeCategory.FLOW, **config) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=config,
    )


def _edge(edge_id: str, source: str, target: str) -> EdgeConfig:
    return EdgeConfig(
        id=edge_id,
        source=source,
        source_handle="output",
        target=target,
        target_handle="trigger",
        data_type="any",
    )


def _body(*, schedule=True, require="schedule", run_origin=None):
    """The live-hour body's shape: an event trigger first, the hourly sweep, the re-queue."""
    nodes = [
        _node("n_commit", "service-event-trigger", "window_commit", NodeCategory.TRIGGER),
        _node("n_classify", "live-hour-advance-prepare", "classify"),
        _node(
            "n_requeue",
            "requeue-self",
            "requeue",
            items="{{nodes.classify.output.stale}}",
            requireOrigin=require,
            runOrigin=(
                "{{nodes.window_commit.output.origin.kind}}" if run_origin is None else run_origin
            ),
        ),
    ]
    if schedule:
        nodes.insert(
            1, _node("n_sweep", "schedule-trigger", "finalize_sweep", NodeCategory.TRIGGER)
        )
    edges = [_edge("e1", "n_commit", "n_classify"), _edge("e3", "n_classify", "n_requeue")]
    if schedule:
        edges.append(_edge("e2", "n_sweep", "n_classify"))
    return nodes, edges


def _codes(nodes, edges) -> list[str]:
    return [e.code for e in validate_graph(nodes, edges).errors if e.code == "PIPE_041"]


def test_the_part_b_body_is_accepted():
    assert _codes(*_body()) == []


def test_no_schedule_trigger_is_refused():
    assert _codes(*_body(schedule=False)) == ["PIPE_041"]


def test_require_origin_other_than_schedule_is_refused():
    assert _codes(*_body(require="service-event")) == ["PIPE_041"]


def test_a_literal_run_origin_is_refused():
    assert _codes(*_body(run_origin="schedule")) == ["PIPE_041"]


def test_run_origin_must_reference_a_trigger_node():
    assert _codes(*_body(run_origin="{{nodes.classify.output.origin.kind}}")) == ["PIPE_041"]


def test_requeue_self_is_not_a_composition_edge():
    nodes, _ = _body()

    def targets(_pipeline_id):  # pragma: no cover - never called without invoke-pipeline
        raise AssertionError("requeue-self must not be walked as a sub-pipeline")

    assert validate_composition_cycles("pipe-live", nodes, targets).errors == []
