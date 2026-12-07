"""PIPE_018: a human-review output must match the node's Wait for Completion mode.

human-review 1.1.0 has one output per decision (approved, rejected,
changes_requested, timed_out), which only fire after a decision, and
review_created, which fires as soon as the review exists when the node does not
wait. Wiring an output the node's mode never takes is refused at validation, so
a pipeline cannot deploy that silently skips or pre-empts the review.
"""

from __future__ import annotations

import pytest
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import validate_graph


def _review(waits: bool | None = None) -> NodeConfig:
    cfg = {} if waits is None else {"waitForCompletion": waits}
    return NodeConfig(
        instance_id="n_review",
        node_type="human-review",
        alias="review",
        category=NodeCategory.REVIEW,
        execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
        configuration=cfg,
    )


def _target(instance_id: str = "n_pub") -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=instance_id,
        category=NodeCategory.ASSET_OPERATIONS,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
    )


def _edge(handle: str, target: str = "n_pub") -> EdgeConfig:
    return EdgeConfig(
        id=f"n_review-{handle}->{target}",
        source="n_review",
        source_handle=handle,
        target=target,
        target_handle="in",
        data_type="any",
    )


def _codes(nodes, edges) -> list[str]:
    return [e.code for e in validate_graph(nodes, edges).errors]


@pytest.mark.parametrize("waits", [None, True])
def test_review_created_is_refused_while_waiting(waits):
    result = validate_graph([_review(waits), _target()], [_edge("review_created")])
    assert [e.code for e in result.errors] == ["PIPE_018"]
    assert "Review created" in result.errors[0].message
    assert result.errors[0].instance_id == "n_review"


@pytest.mark.parametrize("handle", ["approved", "rejected", "changes_requested", "timed_out"])
def test_decision_outputs_are_refused_without_waiting(handle):
    result = validate_graph([_review(False), _target()], [_edge(handle)])
    assert [e.code for e in result.errors] == ["PIPE_018"]
    assert handle in result.errors[0].message


@pytest.mark.parametrize("handle", ["approved", "rejected", "changes_requested", "timed_out"])
def test_decision_outputs_are_valid_while_waiting(handle):
    assert "PIPE_018" not in _codes([_review(True), _target()], [_edge(handle)])


def test_review_created_is_valid_without_waiting():
    assert "PIPE_018" not in _codes([_review(False), _target()], [_edge("review_created")])


@pytest.mark.parametrize("waits", [True, False])
def test_1_0_x_decision_output_is_unaffected(waits):
    assert "PIPE_018" not in _codes([_review(waits), _target()], [_edge("decision")])


def test_unwired_review_is_valid():
    assert "PIPE_018" not in _codes([_review(), _target()], [])
