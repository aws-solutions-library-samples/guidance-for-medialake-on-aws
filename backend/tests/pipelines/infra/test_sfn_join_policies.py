"""Join policies (``domain.join_policies``): validation, the compiled states, and that they agree.

Each shape is checked both ways: PIPE_027 refuses exactly what the compiler refuses
with ASL_008, and an accepted shape compiles with no unreachable state.
"""

from __future__ import annotations

from typing import Any

import pytest
from domain.validation import validate_graph
from infra.sfn_generator import AslGenerationError

from tests.pipelines.infra.test_sfn_routing_characterization import (
    _all_states,
    _branch,
    _compile,
    _delay,
    _edge,
    _node,
    _unreachable,
)


def _join(instance_id: str, policy: str):
    return _node(instance_id, config={"join_policy": policy})


def _diamond(policy: str):
    nodes = [_node("a"), _node("b"), _node("c"), _join("j", policy)]
    edges = [_edge("a", "b"), _edge("a", "c"), _edge("b", "j"), _edge("c", "j")]
    return nodes, edges


SHAPES: dict[str, tuple[list, list, bool]] = {
    "all_success_default": (*_diamond("all_success"), False),
    "one_success_wave": (*_diamond("one_success"), False),
    "all_done_wave": (*_diamond("all_done"), False),
    "none_failed_rejoin": (
        [_node("a"), _branch(), _node("x"), _node("y"), _join("j", "none_failed_min_one_success")],
        [
            _edge("a", "cb"),
            _edge("cb", "x", "true"),
            _edge("cb", "y", "false"),
            _edge("x", "j"),
            _edge("y", "j"),
        ],
        False,
    ),
    "one_success_through_a_delay": (
        [_node("a"), _node("b"), _delay("d"), _join("j", "one_success")],
        [_edge("a", "b"), _edge("a", "d"), _edge("b", "j"), _edge("d", "j")],
        True,  # a delay cannot continue on failure (input_kind)
    ),
    "input_also_feeds_a_strict_step": (
        [_node("a"), _node("b"), _node("c"), _join("j", "all_done"), _node("k")],
        [_edge("a", "b"), _edge("a", "c"), _edge("b", "j"), _edge("c", "j"), _edge("b", "k")],
        True,
    ),
    "input_routes_its_failure": (
        [_node("a"), _node("b"), _node("c"), _join("j", "one_success"), _node("h")],
        [
            _edge("a", "b"),
            _edge("a", "c"),
            _edge("b", "j"),
            _edge("c", "j"),
            _edge("b", "h", "failure"),
        ],
        True,
    ),
    "unknown_policy": (*_diamond("sometimes"), True),
    "no_inputs": ([_join("j", "one_success")], [], True),
}


def _pipe027(nodes, edges) -> list[str]:
    return [e.message for e in validate_graph(nodes, edges).errors if e.code == "PIPE_027"]


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_validation_and_compiler_agree(name: str) -> None:
    nodes, edges, refused = SHAPES[name]
    messages = _pipe027(nodes, edges)
    assert bool(messages) == refused, messages
    if refused:
        with pytest.raises(AslGenerationError) as err:
            _compile(nodes, edges)
        assert err.value.code == "ASL_008"
        return
    assert _unreachable(_compile(nodes, edges)) == []


def _wave_branches(asl: dict[str, Any]) -> dict[str, dict[str, Any]]:
    wave = next(s for s in asl["States"].values() if s.get("Type") == "Parallel")
    return {b["StartAt"]: b["States"] for b in wave["Branches"]}


def test_default_adds_nothing() -> None:
    nodes, edges = _diamond("all_success")
    asl = _compile(nodes, edges)
    states = _all_states(asl)
    assert not any("__join" in s or "__continue" in s for s in states)
    assert states["b"]["Catch"][0]["Next"] == "Handle_b_Error"


def test_tolerant_inputs_continue_on_failure() -> None:
    asl = _compile(*_diamond("all_done"))
    for name, branch in _wave_branches(asl).items():
        assert branch[name]["Catch"] == [
            {
                "ErrorEquals": ["States.ALL"],
                "ResultPath": f"$.handled_{name}",
                "Next": f"{name}__continue",
            }
        ]
        assert branch[name]["Retry"]  # retries still run before the failure is tolerated
        assert branch[f"{name}__continue"]["Type"] == "Pass"
        assert f"Handle_{name}_Error" not in branch
    # all_done adds no check
    assert not any("__join" in s for s in _all_states(asl))


def test_one_success_checks_each_input_before_the_step() -> None:
    asl = _compile(*_diamond("one_success"))
    states = _all_states(asl)
    wave = next(n for n, s in asl["States"].items() if s.get("Type") == "Parallel")
    assert asl["States"][wave]["Next"] == "j__join_0"
    check = states["j__join_0"]
    assert check["Resource"] == "arn:aws:states:::aws-sdk:s3:listObjectsV2"
    assert check["Parameters"]["Prefix.$"] == (
        "States.Format('{}nodes/b/output.json', $.context.execution_prefix)"
    )
    assert check["Next"] == "j__join_1" and states["j__join_1"]["Next"] == "j__join"
    choice = states["j__join"]
    assert choice["Choices"][0]["Next"] == "j" and choice["Default"] == "j__join_unmet"
    assert states["j__join_unmet"]["Error"] == "JoinNotSatisfied"


def test_rejoin_checks_but_does_not_tolerate_failures() -> None:
    nodes, edges, _ = SHAPES["none_failed_rejoin"]
    states = _all_states(_compile(nodes, edges))
    assert "x__continue" not in states and "y__continue" not in states
    assert {"j__join_0", "j__join_1", "j__join"} <= set(states)
    # Both branches now enter the join through the check.
    assert states["x"]["Next"] == "j__join_0" and states["y"]["Next"] == "j__join_0"


def test_a_single_input_check_uses_a_plain_rule() -> None:
    nodes = [_node("a"), _join("j", "one_success")]
    states = _all_states(_compile(nodes, [_edge("a", "j")]))
    rule = states["j__join"]["Choices"][0]
    assert "Or" not in rule and rule["Variable"] == "$.joins_j_0.count"


def test_messages_name_the_steps() -> None:
    nodes, edges, _ = SHAPES["input_also_feeds_a_strict_step"]
    assert _pipe027(nodes, edges) == [
        "'j' runs even when an input fails, but that input also feeds 'k', which needs it "
        "to succeed. Give 'k' a tolerant join policy too, or connect it differently."
    ]


def test_join_not_satisfied_is_classified() -> None:
    from domain.error_classes import classify_error_type

    assert classify_error_type("JoinNotSatisfied") == ("permanent", True)
