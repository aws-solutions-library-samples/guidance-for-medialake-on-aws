"""Handled failures: continue mode on failure outputs, and the StepFailureHandled event.

A failure the pipeline tolerates (a tolerant join policy, or a failure output with
``on_failure: continue``) ends the run SUCCEEDED, so ``execution.failed`` and the step
dead-letter queue never see it. The state machine publishes ``StepFailureHandled``
(``contracts/events/step-failure-handled.schema.json``) on the way instead.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from domain.models import PipelineSettings
from domain.validation import validate_graph
from infra.sfn_generator import AslGenerationError, SfnDefinitionGenerator

from tests.pipelines.infra.test_sfn_routing_characterization import (
    _all_states,
    _edge,
    _node,
    _unreachable,
)

BUS = "ml2-dev-workflows"


def _compile(nodes, edges, bus: str | None = BUS) -> dict[str, Any]:
    arns = {n.alias: f"arn:aws:lambda:us-east-1:0:function:{n.alias}" for n in nodes}
    return SfnDefinitionGenerator(event_bus_name=bus).generate(
        nodes, edges, PipelineSettings(), lambda_arns=arns
    )


def _cont(instance_id: str, **config):
    return _node(instance_id, config={"on_failure": "continue", **config})


def _pipe029(nodes, edges) -> list[str]:
    return [e.message for e in validate_graph(nodes, edges).errors if e.code == "PIPE_029"]


#: name → (nodes, edges, refused)
SHAPES: dict[str, tuple[list, list, bool]] = {
    "last_step": (
        [_node("a"), _cont("b"), _node("h")],
        [_edge("a", "b"), _edge("b", "h", "failure")],
        False,
    ),
    "into_a_tolerant_join": (
        [_cont("a"), _node("h"), _node("c"), _node("j", config={"join_policy": "all_done"})],
        [_edge("a", "j"), _edge("c", "j"), _edge("a", "h", "failure")],
        False,
    ),
    "into_a_strict_step": (
        [_cont("a"), _node("h"), _node("b")],
        [_edge("a", "b"), _edge("a", "h", "failure")],
        True,
    ),
    "without_a_failure_output": (
        [_cont("a"), _node("b", config={"join_policy": "all_done"})],
        [_edge("a", "b")],
        True,
    ),
    "routed_outcome": (
        [_node("t", "tmdb-lookup", config={"on_failure": "continue"}), _node("ok"), _node("h")],
        [_edge("t", "ok", "match"), _edge("t", "h", "failure")],
        True,
    ),
    "unknown_value": (
        [_node("a", config={"on_failure": "sometimes"}), _node("h")],
        [_edge("a", "h", "failure")],
        True,
    ),
}


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_validation_and_compiler_agree(name: str) -> None:
    nodes, edges, refused = SHAPES[name]
    assert bool(_pipe029(nodes, edges)) == refused, _pipe029(nodes, edges)
    if refused:
        with pytest.raises(AslGenerationError) as err:
            _compile(nodes, edges)
        assert err.value.code == "ASL_006"
    else:
        assert _unreachable(_compile(nodes, edges)) == []


def test_continue_mode_runs_the_handler_then_carries_on() -> None:
    nodes, edges, _ = SHAPES["into_a_tolerant_join"]
    states = _all_states(_compile(nodes, edges))
    assert states["h"]["Next"] == "a__handled"
    handled = states["a__handled"]
    assert handled["Resource"] == "arn:aws:states:::events:putEvents"
    # Onward to where `a` would have gone (the end of its wave branch), not to a Fail.
    assert states["a"].get("End") is True and handled.get("End") is True
    assert states["a__failed"]["Type"] == "Fail"  # only the error-write's own Catch reaches it
    assert states["a__failure_write"]["Catch"][0]["Next"] == "a__failed"


def test_handle_then_fail_is_unchanged() -> None:
    nodes = [_node("a"), _node("b"), _node("h")]
    edges = [_edge("a", "b"), _edge("b", "h", "failure")]
    states = _all_states(_compile(nodes, edges))
    assert states["h"]["Next"] == "b__failed"
    assert "b__handled" not in states


def test_the_event_shape() -> None:
    nodes, edges, _ = SHAPES["last_step"]
    states = _all_states(_compile(nodes, edges))
    entry = states["b__handled"]["Parameters"]["Entries"][0]
    assert entry["EventBusName"] == BUS
    assert (entry["Source"], entry["DetailType"]) == ("media-lake.pipelines", "StepFailureHandled")
    detail = entry["Detail"]
    assert detail["handling"] == "failure_output"
    assert (
        detail["error.$"] == "$.nodes.b.error.Error"
        and detail["cause.$"] == "$.nodes.b.error.Cause"
    )
    assert detail["step"] == "b" and detail["node_instance_id"] == "b"
    # Recording never fails the run: the last step ends in a Succeed on both paths.
    assert states["b__handled"]["End"] is True
    done = states["b__handled"]["Catch"][0]["Next"]
    assert states[done] == {"Type": "Succeed"}


def test_a_tolerated_join_input_publishes_too() -> None:
    nodes = [_node("a"), _node("b"), _node("c"), _node("j", config={"join_policy": "one_success"})]
    edges = [_edge("a", "b"), _edge("a", "c"), _edge("b", "j"), _edge("c", "j")]
    states = _all_states(_compile(nodes, edges))
    cont = states["b__continue"]
    assert cont["Parameters"]["Entries"][0]["Detail"]["handling"] == "join_tolerated"
    assert cont["Parameters"]["Entries"][0]["Detail"]["error.$"] == "$.handled_b.Error"


def test_without_a_bus_there_is_no_event() -> None:
    nodes, edges, _ = SHAPES["last_step"]
    states = _all_states(_compile(nodes, edges, bus=None))
    assert states["b__handled"]["Type"] == "Pass"
    assert "putEvents" not in json.dumps(states)


def test_messages() -> None:
    nodes, edges, _ = SHAPES["into_a_strict_step"]
    assert _pipe029(nodes, edges) == [
        "'a' continues after failing, but 'b' would then run without its output. Set 'b' to "
        "run when every input finished, or when at least one succeeded."
    ]


def test_the_compiled_detail_carries_every_field_the_contract_requires() -> None:
    from pathlib import Path

    schema = json.loads(
        (
            Path(__file__).resolve().parents[4]
            / "contracts/events/step-failure-handled.schema.json"
        ).read_text()
    )
    nodes, edges, _ = SHAPES["last_step"]
    entry = _all_states(_compile(nodes, edges))["b__handled"]["Parameters"]["Entries"][0]
    keys = {k.removesuffix(".$") for k in entry["Detail"]}
    assert set(schema["properties"]["detail"]["required"]) <= keys
    assert entry["DetailType"] == schema["properties"]["detail-type"]["const"]
    assert entry["Source"] == schema["properties"]["source"]["const"]
    assert (
        entry["Detail"]["handling"]
        in schema["properties"]["detail"]["properties"]["handling"]["enum"]
    )


# ---------------------------------------------------------------------------
# EventsV2: aws-sdk:eventbridgev2:putEvents (JSONata Task)
# ---------------------------------------------------------------------------

V2_ARN = (
    "arn:aws:events:us-east-1:111122223333:event-busv2/ml2-dev-events/abcdefghijklmnopqrstuvwxy"
)


def _compile_v2(nodes, edges, arn: str | None = V2_ARN) -> dict[str, Any]:
    arns = {n.alias: f"arn:aws:lambda:us-east-1:0:function:{n.alias}" for n in nodes}
    return SfnDefinitionGenerator(event_bus_name=BUS, event_bus_arn=arn).generate(
        nodes, edges, PipelineSettings(), lambda_arns=arns
    )


def test_on_eventsv2_the_sdk_integration_publishes_to_the_v2_bus() -> None:
    nodes, edges, _ = SHAPES["last_step"]
    state = _all_states(_compile_v2(nodes, edges))["b__handled"]
    assert state["Resource"] == "arn:aws:states:::aws-sdk:eventbridgev2:putEvents"
    assert state["QueryLanguage"] == "JSONata"
    assert state["Arguments"]["EventBusArn"] == V2_ARN
    (entry,) = state["Arguments"]["Entries"]
    assert (entry["Source"], entry["DetailType"]) == ("media-lake.pipelines", "StepFailureHandled")
    # The SDK takes Detail as a string; JSONata serialises it.
    assert entry["Detail"].startswith("{% $string(")
    meta = entry["SystemMetadata"]
    assert ":execution:" in meta["EventGroupId"]
    assert "$hash(" in meta["DeduplicationId"] and "'SHA-256'" in meta["DeduplicationId"]
    # JSONata states have no JSONPath fields.
    assert not {"Parameters", "ResultPath"} & set(state)


def test_on_eventsv2_the_event_carries_every_contract_field() -> None:
    from pathlib import Path

    schema = json.loads(
        (
            Path(__file__).resolve().parents[4]
            / "contracts/events/step-failure-handled.schema.json"
        ).read_text()
    )
    nodes, edges, _ = SHAPES["last_step"]
    detail = _all_states(_compile_v2(nodes, edges))["b__handled"]["Arguments"]["Entries"][0][
        "Detail"
    ]
    for key in schema["properties"]["detail"]["required"]:
        assert f'"{key}":' in detail, key
    assert '"handling": "failure_output"' in detail
    assert "$states.input.nodes.b.error.Error" in detail


def test_on_eventsv2_a_join_input_reads_its_caught_error() -> None:
    nodes = [_node("a"), _node("b"), _node("c"), _node("j", config={"join_policy": "one_success"})]
    edges = [_edge("a", "b"), _edge("a", "c"), _edge("b", "j"), _edge("c", "j")]
    cont = _all_states(_compile_v2(nodes, edges))["b__continue"]
    detail = cont["Arguments"]["Entries"][0]["Detail"]
    assert "$states.input.handled_b.Error" in detail
    assert '"handling": "join_tolerated"' in detail


def test_on_eventsv2_recording_still_never_fails_the_run() -> None:
    nodes, edges, _ = SHAPES["last_step"]
    states = _all_states(_compile_v2(nodes, edges))
    state = states["b__handled"]
    assert state["End"] is True
    (catch,) = state["Catch"]
    assert catch["ErrorEquals"] == ["States.ALL"] and states[catch["Next"]] == {"Type": "Succeed"}
    # A rejected entry (not DEDUPLICATED) raises so the Retry covers it, as the
    # optimized classic integration does on FailedEntryCount > 0.
    assert "$error(" in state["Output"] and "DEDUPLICATED" in state["Output"]


def test_a_classic_arn_keeps_the_optimized_integration() -> None:
    nodes, edges, _ = SHAPES["last_step"]
    classic = "arn:aws:events:us-east-1:1:event-bus/ml2-dev-events"
    state = _all_states(_compile_v2(nodes, edges, arn=classic))["b__handled"]
    assert state["Resource"] == "arn:aws:states:::events:putEvents"
