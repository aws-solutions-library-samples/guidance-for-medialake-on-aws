"""Resume (native Step Functions redrive) must restart at the failed node's own task.

A redrive restarts at the state that failed LAST. When a node's task failed into a
``Catch`` that led to a ``Fail`` state, that last failed state was the ``Fail`` state, so
a resumed run failed again at once. The compiler now leaves a plain node's failure
uncaught: its own task is the last failed state, and redrive re-runs it and everything
after it while the nodes that passed keep their results.

``last_failed_state`` follows Step Functions' own error handling for one failing task:
a Retry has run out, the first matching ``Catch`` routes on, and the run ends at the
first ``Fail`` state it reaches (the state redrive would restart) or, with no matching
``Catch``, at the task itself.
"""

from __future__ import annotations

from typing import Any

import pytest
from domain.models import PipelineSettings
from infra.sfn_generator import SfnDefinitionGenerator

from tests.pipelines.infra.test_map_items_coexists_with_fanout import _edge as _map_edge
from tests.pipelines.infra.test_map_items_coexists_with_fanout import (
    _map_node,
    _processor,
)
from tests.pipelines.infra.test_map_items_coexists_with_fanout import _node as _map_plain_node
from tests.pipelines.infra.test_sfn_generator_task_token import _edge as _tt_edge
from tests.pipelines.infra.test_sfn_generator_task_token import _node as _tt_node
from tests.pipelines.infra.test_sfn_generator_task_token import _task_token_node
from tests.pipelines.infra.test_sfn_routing_characterization import (
    _all_states,
    _compile,
    _edge,
    _node,
)

# What a failing node task raises once its retries are spent.
_TASK_ERRORS = ("NodeExecutionError", "States.TaskFailed", "States.Timeout")

_TASK_TYPES = {"Task", "Map"}


def _scopes(asl: dict[str, Any]) -> list[dict[str, dict[str, Any]]]:
    """Every ``States`` map in the machine: the top level and each Parallel branch."""
    found: list[dict[str, dict[str, Any]]] = []
    stack = [asl["States"]]
    while stack:
        states = stack.pop()
        found.append(states)
        for state in states.values():
            for branch in state.get("Branches", []) or []:
                stack.append(branch["States"])
    return found


def last_failed_state(scope: dict[str, dict[str, Any]], task: str, error: str) -> str:
    """The state a redrive would restart after ``task`` raised ``error`` in ``scope``."""
    current = task
    raised = error
    for _ in range(len(scope) + 1):
        state = scope[current]
        if state["Type"] == "Fail":
            return current
        caught = next(
            (
                c
                for c in state.get("Catch", []) or []
                if raised in c["ErrorEquals"] or "States.ALL" in c["ErrorEquals"]
            ),
            None,
        )
        if caught is None:
            return current
        current = caught["Next"]
        # A state reached through a Catch only ends the run when it is a Fail state.
        if scope[current]["Type"] != "Fail":
            return current
    raise AssertionError(f"Catch loop from {task}")


def _linear() -> dict[str, Any]:
    nodes = [_node("a"), _node("b"), _node("c")]
    return _compile(nodes, [_edge("a", "b"), _edge("b", "c")])


def _diamond() -> dict[str, Any]:
    nodes = [_node("a"), _node("b"), _node("c"), _node("d")]
    return _compile(nodes, [_edge("a", "b"), _edge("a", "c"), _edge("b", "d"), _edge("c", "d")])


def _task_token() -> dict[str, Any]:
    nodes = [_tt_node("n_one", "one"), _task_token_node(), _tt_node("n_two", "two")]
    edges = [_tt_edge("n_one", "n_wait_001"), _tt_edge("n_wait_001", "n_two")]
    arns = {n.alias: f"arn:aws:lambda:us-east-1:000000000000:function:{n.alias}" for n in nodes}
    return SfnDefinitionGenerator().generate(nodes, edges, PipelineSettings(), lambda_arns=arns)


def _map() -> dict[str, Any]:
    nodes = [_map_node(), _processor(), _map_plain_node("n_after")]
    edges = [_map_edge("n_map", "n_after")]
    return SfnDefinitionGenerator().generate(
        nodes=nodes,
        edges=edges,
        settings=PipelineSettings(),
        lambda_arns={n.alias: f"arn:aws:lambda:us-east-1:1:function:pipe-{n.alias}" for n in nodes},
    )


MACHINES = {
    "linear": _linear,
    "diamond_parallel_wave": _diamond,
    "task_token": _task_token,
    "map_items": _map,
}


@pytest.mark.parametrize("machine", sorted(MACHINES))
def test_the_failed_node_task_is_the_state_a_redrive_restarts(machine: str) -> None:
    asl = MACHINES[machine]()
    checked = 0
    for scope in _scopes(asl):
        for name, state in scope.items():
            if state["Type"] not in _TASK_TYPES:
                continue
            for error in _TASK_ERRORS:
                assert last_failed_state(scope, name, error) == name, (
                    f"{machine}: when {name} fails with {error}, a redrive would restart at "
                    f"{last_failed_state(scope, name, error)}, not at the task"
                )
            checked += 1
    assert checked >= 2


@pytest.mark.parametrize("machine", sorted(MACHINES))
def test_no_node_failure_ends_in_a_fail_state_of_its_own(machine: str) -> None:
    """The per-node ``Handle_*`` Fail states are gone: nothing is left to restart at."""
    asl = MACHINES[machine]()
    assert [n for n in _all_states(asl) if n.startswith("Handle_")] == []
    for state in _all_states(asl).values():
        assert state["Type"] != "Fail"


def test_a_redrive_keeps_the_nodes_that_passed() -> None:
    """Only states from the failed task onward run again; earlier states are not entered.

    Step Functions redrive re-enters the failed state with that state's own input and
    continues along ``Next``. So the states that run again are exactly the failed task and
    what its ``Next`` chain reaches; every state before it is out of reach.
    """
    asl = _linear()
    states = asl["States"]
    order: list[str] = []
    name = asl["StartAt"]
    while name:
        order.append(name)
        name = states[name].get("Next")
    assert len(order) == 3
    failed = order[1]
    assert last_failed_state(states, failed, "NodeExecutionError") == failed

    reruns: list[str] = []
    name = failed
    while name:
        reruns.append(name)
        name = states[name].get("Next")
    assert reruns == order[1:]
    assert order[0] not in reruns
