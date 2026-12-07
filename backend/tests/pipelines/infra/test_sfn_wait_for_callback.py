"""``wait-for-callback`` compiles to a task-token state with no Retry at all.

The node registers a wait bound to its task token and sends the matching callback URL
before it returns. A Step Functions retry would run with a new task token, so the URL
already sent could resume nothing; the node retries its delivery itself instead.
"""

from __future__ import annotations

import pytest
from domain.models import ExecutionPattern, NodeCategory, NodeConfig

from tests.pipelines.infra.test_sfn_routing_characterization import _compile, _edge, _node


def _wait(node_type: str = "wait-for-callback", **config) -> NodeConfig:
    return NodeConfig(
        instance_id="w",
        node_type=node_type,
        alias="w",
        category=NodeCategory.FLOW,
        execution_pattern=ExecutionPattern.TASK_TOKEN,
        retry_policy=None,
        configuration={"timeout_seconds": 3600, **config},
    )


def test_no_retry_and_its_own_timeout() -> None:
    state = _compile([_node("a"), _wait(), _node("b")], [_edge("a", "w"), _edge("w", "b")])[
        "States"
    ]["w"]
    assert state["Resource"].endswith(".waitForTaskToken")
    assert "Retry" not in state
    assert state["TimeoutSeconds"] == 3600
    assert state["Catch"]  # timeouts and errors still fail the step


def test_other_task_token_nodes_keep_their_retry() -> None:
    state = _compile([_wait("wait-for-async-job")], [])["States"]["w"]
    assert state["Retry"][0] == {"ErrorEquals": ["ExternalJobFailed"], "MaxAttempts": 0}


# ---------------------------------------------------------------------------
# 1.1.0: a timeout routes to Timed Out when a step is connected to it
# ---------------------------------------------------------------------------

from domain.validation import validate_graph  # noqa: E402

from tests.pipelines.infra.test_sfn_routing_characterization import _targets  # noqa: E402


def _routed(edges):
    nodes = [_node("a"), _wait(), _node("ok"), _node("late")]
    return nodes, edges, _compile(nodes, edges)["States"]


def _reachable(states: dict, start: str) -> set[str]:
    seen, todo = set(), [start]
    while todo:
        name = todo.pop()
        if name in seen or name not in states:
            continue
        seen.add(name)
        todo.extend(_targets(states[name]))
    return seen


def test_unconnected_timed_out_compiles_as_before() -> None:
    nodes = [_node("a"), _wait(), _node("b")]
    edges = [_edge("a", "w"), _edge("w", "b", "result")]
    states = _compile(nodes, edges)["States"]
    assert "w__timed_out" not in states and "w__choice" not in states
    timeout = next(c for c in states["w"]["Catch"] if c["ErrorEquals"] == ["States.Timeout"])
    assert timeout["Next"] == "Handle_w_Error"


def test_a_timeout_routes_to_timed_out_and_a_callback_to_result() -> None:
    _, _, states = _routed(
        [_edge("a", "w"), _edge("w", "ok", "result"), _edge("w", "late", "timed_out")]
    )
    task = states["w"]
    assert task["ResultSelector"]["routed_to"] == "result"
    assert task["Next"] == "w__choice"
    timeout = next(c for c in task["Catch"] if c["ErrorEquals"] == ["States.Timeout"])
    assert timeout["Next"] == "w__timed_out"
    # Other errors still fail the step.
    others = [c for c in task["Catch"] if c["ErrorEquals"] != ["States.Timeout"]]
    assert others and all(c["Next"].startswith("Handle_w_") for c in others)

    capture = states["w__timed_out"]
    assert capture["Parameters"]["routed_to"] == "timed_out"
    assert capture["Parameters"]["output"]["data"]["timed_out"] is True
    assert capture["Parameters"]["output"]["data"]["timeout_seconds"] == 3600
    write = states["w__timed_out_write"]
    assert write["Resource"] == "arn:aws:states:::aws-sdk:s3:putObject"
    assert "nodes/w/output.json" in write["Parameters"]["Key.$"]
    assert write["ResultPath"] is None and write["Next"] == "w__timed_out_route"
    route = states["w__timed_out_route"]
    assert route["Result"] == {"routed_to": "timed_out"} and route["Next"] == "w__choice"

    choice = {c["StringEquals"]: c["Next"] for c in states["w__choice"]["Choices"]}
    assert choice == {"result": "ok", "timed_out": "late"}
    assert {"ok", "late"} <= _reachable(states, "a")


def test_timed_out_alone_ends_the_run_on_a_callback() -> None:
    nodes = [_node("a"), _wait(), _node("late")]
    edges = [_edge("a", "w"), _edge("w", "late", "timed_out")]
    states = _compile(nodes, edges)["States"]
    choice = states["w__choice"]
    assert {c["StringEquals"] for c in choice["Choices"]} == {"timed_out"}
    assert states[choice["Default"]]["Type"] == "Succeed"


def test_the_timeout_path_keeps_step_data_in_s3() -> None:
    # Imported here: test_s3_only_step_io imports this module for its shapes.
    from tests.pipelines.infra.test_s3_only_step_io import violations

    nodes, edges, _ = _routed(
        [_edge("a", "w"), _edge("w", "ok", "result"), _edge("w", "late", "timed_out")]
    )
    assert violations(_compile(nodes, edges), "timeout") == []


def test_save_accepts_routing_on_the_timeout() -> None:
    nodes, edges, _ = _routed(
        [_edge("a", "w"), _edge("w", "ok", "result"), _edge("w", "late", "timed_out")]
    )
    codes = {e.code for e in validate_graph(nodes, edges).errors}
    assert not codes & {"PIPE_031", "PIPE_032"}, codes


# ---------------------------------------------------------------------------
# invoke-pipeline 1.2.0: only "One per item, don't wait" compiles without a token
# ---------------------------------------------------------------------------


def _invoke(mode: str | None) -> NodeConfig:
    return NodeConfig(
        instance_id="w",
        node_type="invoke-pipeline",
        alias="w",
        category=NodeCategory.FLOW,
        execution_pattern=ExecutionPattern.TASK_TOKEN,
        configuration={} if mode is None else {"collection_mode": mode},
    )


@pytest.mark.parametrize("mode", [None, "single", "wait_all"])
def test_invoke_pipeline_waits_on_a_token(mode) -> None:
    state = _compile([_invoke(mode)], [])["States"]["w"]
    assert state["Resource"].endswith(".waitForTaskToken")


def test_invoke_pipeline_start_each_is_a_plain_task() -> None:
    state = _compile([_invoke("start_each")], [])["States"]["w"]
    assert state["Resource"] == "arn:aws:states:::lambda:invoke"
    assert "taskToken.$" not in state["Parameters"]["Payload"]
