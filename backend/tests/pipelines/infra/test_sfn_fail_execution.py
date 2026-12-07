"""``fail-execution`` compiles to a ``Fail`` state, and PIPE_033 refuses what that strands.

A ``Fail`` state ends the run and has no ``Next``, so a Fail Execution step must be
the last thing scheduled on its path. Every shape below is checked both ways: what
validation says, and whether the compiled machine leaves a state unreachable.
"""

from __future__ import annotations

from typing import Any

import pytest
from domain.models import NodeCategory
from domain.native_controls import INTENTIONAL_STOP_ERROR, is_native_control
from domain.validation import validate_graph

from tests.pipelines.infra.test_sfn_routing_characterization import (
    _all_states,
    _branch,
    _compile,
    _delay,
    _edge,
    _node,
    _unreachable,
)


def _stop(instance_id: str = "f", code: str = "NO_MATCH", message: str = "nothing found"):
    return _node(
        instance_id,
        "fail-execution",
        NodeCategory.FLOW,
        {"flow_type": "fail", "code": code, "message": message},
    )


def _pipe025(nodes, edges) -> list[str]:
    return [e.message for e in validate_graph(nodes, edges).errors if e.code == "PIPE_033"]


#: name → (nodes, edges, refused by PIPE_033)
SHAPES: dict[str, tuple[list, list, bool]] = {
    "on_a_branch": (
        [_node("a"), _branch(), _stop(), _node("ok")],
        [_edge("a", "cb"), _edge("cb", "f", "false"), _edge("cb", "ok", "true")],
        False,
    ),
    "on_an_outcome": (
        [_node("t", "tmdb-lookup"), _stop(), _node("ok")],
        [_edge("t", "ok", "match"), _edge("t", "f", "no_match")],
        False,
    ),
    "on_a_failure_output": (
        [_node("a"), _stop(), _node("b")],
        [_edge("a", "b"), _edge("a", "f", "failure")],
        False,
    ),
    "after_a_failure_handler": (
        [_node("a"), _node("h"), _stop(), _node("b")],
        [_edge("a", "b"), _edge("a", "h", "failure"), _edge("h", "f")],
        False,
    ),
    "after_a_step_on_a_branch": (
        [_node("a"), _branch(), _node("g"), _stop(), _node("ok")],
        [
            _edge("a", "cb"),
            _edge("cb", "g", "false"),
            _edge("g", "f"),
            _edge("cb", "ok", "true"),
        ],
        False,
    ),
    "always": ([_node("a"), _stop()], [_edge("a", "f")], True),
    "always_beside_a_step": (
        [_node("a"), _stop(), _node("b"), _node("c")],
        [_edge("a", "f"), _edge("a", "b"), _edge("b", "c")],
        True,
    ),
    "side_step_before_a_branch": (
        [_node("a"), _branch(), _stop(), _node("ok"), _node("x")],
        [_edge("a", "cb"), _edge("a", "f"), _edge("cb", "ok", "true"), _edge("cb", "x", "false")],
        True,
    ),
    "leads_somewhere": (
        [_node("a"), _branch(), _stop(), _node("ok"), _node("z")],
        [_edge("a", "cb"), _edge("cb", "f", "false"), _edge("cb", "ok", "true"), _edge("f", "z")],
        True,
    ),
    "failure_output_continues_past_it": (
        [_node("a"), _node("h"), _stop(), _node("k"), _node("b")],
        [
            _edge("a", "b"),
            _edge("a", "h", "failure"),
            _edge("h", "f"),
            _edge("h", "k"),
        ],
        True,  # the chain runs h, f, k: k would never run
    ),
}


def _fail_states(asl: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        name: state
        for name, state in _all_states(asl).items()
        if state.get("Type") == "Fail" and state.get("Error") == INTENTIONAL_STOP_ERROR
    }


def test_the_node_is_a_native_control() -> None:
    assert is_native_control(_stop())


def test_fail_state_shape() -> None:
    nodes, edges, _ = SHAPES["on_a_branch"]
    states = _fail_states(_compile(nodes, edges))
    assert list(states.values()) == [
        {
            "Type": "Fail",
            "Comment": "'f' stopped the run on purpose.",
            "Error": "PipelineStopped",
            "Cause": "NO_MATCH: nothing found",
        }
    ]


def test_cause_without_a_message_is_the_code() -> None:
    nodes, edges, _ = SHAPES["on_a_branch"]
    nodes = [*nodes[:2], _stop(message=""), *nodes[3:]]
    assert next(iter(_fail_states(_compile(nodes, edges)).values()))["Cause"] == "NO_MATCH"


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_validation_and_compiler_agree(name: str) -> None:
    nodes, edges, refused = SHAPES[name]
    messages = _pipe025(nodes, edges)
    assert bool(messages) == refused, messages
    if refused:
        return
    asl = _compile(nodes, edges)
    assert _unreachable(asl) == []
    assert len(_fail_states(asl)) == 1


def test_a_refused_stranding_shape_really_strands() -> None:
    """The side-step shape compiles to an unreachable branch — what PIPE_033 prevents."""
    nodes, edges, _ = SHAPES["side_step_before_a_branch"]
    assert _unreachable(_compile(nodes, edges))


def test_failure_output_order_is_checked_against_the_compiled_chain() -> None:
    nodes, edges, _ = SHAPES["failure_output_continues_past_it"]
    messages = _pipe025(nodes, edges)
    asl = _compile(nodes, edges)
    assert bool(messages) == bool(_unreachable(asl)), (messages, _unreachable(asl))


def test_messages_name_the_step() -> None:
    nodes, edges, _ = SHAPES["always"]
    assert _pipe025(nodes, edges) == [
        "Every run would stop at 'f'. Put it on a branch, an outcome or a failure output, "
        "so it runs only when that path is taken."
    ]
    nodes, edges, _ = SHAPES["leads_somewhere"]
    assert _pipe025(nodes, edges) == ["'f' ends the run, so it cannot lead to another step."]


def test_a_failure_output_ending_in_a_stop_ends_with_its_code() -> None:
    nodes, edges, _ = SHAPES["after_a_failure_handler"]
    states = _all_states(_compile(nodes, edges))
    assert states["h"]["Next"] == "f"
    # The write step's Catch still reaches the original-error Fail state.
    assert "a__failed" in states


def test_a_delay_can_run_on_a_failure_output() -> None:
    """A native control as a failure handler has no payload to repoint."""
    nodes = [_node("a"), _delay("d"), _node("h"), _node("b")]
    edges = [_edge("a", "b"), _edge("a", "d", "failure"), _edge("d", "h")]
    asl = _compile(nodes, edges)
    states = _all_states(asl)
    assert states["d"]["Type"] == "Wait"
    assert _unreachable(asl) == []
