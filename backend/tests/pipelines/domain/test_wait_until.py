"""``delay`` 1.1.0 waits until a fixed date and time: parsing, PIPE_026 and the Wait state."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from domain.models import NodeCategory, NodeConfig
from domain.validation import ValidationResult, _validate_wait_until, validate_graph
from domain.wait_until import parse_wait_timestamp, wait_until_problem
from infra.sfn_generator import AslGenerationError

from tests.pipelines.infra.test_sfn_routing_characterization import _compile, _edge, _node

NOW = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)


def _until(value: object, instance_id: str = "d") -> NodeConfig:
    return _node(
        instance_id,
        "delay",
        NodeCategory.FLOW,
        {"flow_type": "wait", "mode": "until", "until": value, "seconds": 10},
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2027-01-15T09:00:00Z", datetime(2027, 1, 15, 9, tzinfo=UTC)),
        ("2027-01-15T10:00:00+01:00", datetime(2027, 1, 15, 9, tzinfo=UTC)),
        ("2027-01-15T09:00:00.123456789Z", datetime(2027, 1, 15, 9, 0, 0, 123456, tzinfo=UTC)),
    ],
)
def test_parses_rfc3339(text: str, expected: datetime) -> None:
    assert parse_wait_timestamp(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "2027-01-15 09:00:00Z",  # Step Functions needs the T
        "2027-01-15T09:00:00",  # no zone
        "2027-01-15t09:00:00z",  # lower case
        "2027-01-15",
        "2027-02-30T09:00:00Z",  # not a real date
        "",
        None,
    ],
)
def test_refuses_what_step_functions_refuses(text: object) -> None:
    with pytest.raises(ValueError):
        parse_wait_timestamp(text)


def test_problem_bounds() -> None:
    assert wait_until_problem("2026-01-01T00:00:00Z", NOW) is None  # past: continues at once
    assert wait_until_problem((NOW + timedelta(days=365)).isoformat(), NOW) is None
    late = (NOW + timedelta(days=366)).isoformat().replace("+00:00", "Z")
    assert "more than a year away" in (wait_until_problem(late, NOW) or "")


def _pipe026(nodes, now=NOW) -> list[str]:
    result = ValidationResult()
    _validate_wait_until(nodes, result, now)
    return [e.message for e in result.errors if e.code == "PIPE_026"]


def test_validation_messages() -> None:
    assert _pipe026([_until("2027-01-15T09:00:00Z")]) == []
    assert _pipe026([_until("")]) == ["'d' waits until a date and time, but none is set."]
    assert _pipe026([_until("tomorrow")]) == [
        "'d': 'tomorrow' is not a date and time in RFC 3339 form, such as 2027-01-15T09:00:00Z."
    ]
    # A duration delay is unaffected, whatever `until` holds.
    duration = _node("d", "delay", NodeCategory.FLOW, {"flow_type": "wait", "until": "x"})
    assert _pipe026([duration]) == []


def test_validate_graph_runs_it() -> None:
    codes = [e.code for e in validate_graph([_node("a"), _until("nope")], []).errors]
    assert "PIPE_026" in codes


def test_compiles_to_a_timestamp_wait() -> None:
    asl = _compile(
        [_node("a"), _until("2027-01-15T09:00:00Z"), _node("b")], [_edge("a", "d"), _edge("d", "b")]
    )
    assert asl["States"]["d"] == {"Type": "Wait", "Timestamp": "2027-01-15T09:00:00Z", "Next": "b"}


def test_duration_mode_is_unchanged() -> None:
    node = _node(
        "d", "delay", NodeCategory.FLOW, {"flow_type": "wait", "mode": "duration", "seconds": 30}
    )
    asl = _compile([node], [])
    assert asl["States"]["d"] == {"Type": "Wait", "Seconds": 30, "End": True}


def test_compiler_refuses_an_unvalidated_timestamp() -> None:
    with pytest.raises(AslGenerationError) as err:
        _compile([_until("next week")], [])
    assert err.value.code == "ASL_007"


# ---------------------------------------------------------------------------
# delay 1.2.0 — the time comes from an earlier step's output
# ---------------------------------------------------------------------------

from domain.wait_until import parse_until_reference  # noqa: E402

from tests.pipelines.infra.test_sfn_routing_characterization import (  # noqa: E402
    _all_states,
    _branch,
    _delay,
    _unreachable,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{{nodes.plan.output.publish_at}}", ("plan", "publish_at")),
        ("{{ nodes.plan.output.slots[0].start }}", ("plan", "slots[0].start")),
        ("{{nodes.plan.output.slots[-1].start}}", None),
        ('{{nodes.plan.output.at ?? "2027-01-01T00:00:00Z"}}', None),
        ("at {{nodes.plan.output.at}}", None),
        ("2027-01-15T09:00:00Z", None),
    ],
)
def test_reference_grammar(text, expected) -> None:
    ref = parse_until_reference(text)
    assert (tuple(ref) if ref else None) == expected


def _until_ref(value: str, instance_id: str = "d") -> NodeConfig:
    return _node(
        instance_id,
        "delay",
        NodeCategory.FLOW,
        {"flow_type": "wait", "mode": "until", "until": value},
    )


def _pipe026_graph(nodes, edges) -> list[str]:
    return [e.message for e in validate_graph(nodes, edges).errors if e.code == "PIPE_026"]


def test_reference_validation() -> None:
    ok = [_node("plan"), _until_ref("{{nodes.plan.output.publish_at}}"), _node("b")]
    edges = [_edge("plan", "d"), _edge("d", "b")]
    assert _pipe026_graph(ok, edges) == []
    # not upstream
    assert (
        "does not run before it"
        in _pipe026_graph([_node("plan"), _until_ref("{{nodes.b.output.at}}"), _node("b")], edges)[
            0
        ]
    )
    # unknown alias
    assert (
        "not a step here"
        in _pipe026_graph(
            [_node("plan"), _until_ref("{{nodes.ghost.output.at}}"), _node("b")], edges
        )[0]
    )
    # a control step writes no output
    assert (
        "writes no output"
        in _pipe026_graph(
            [_node("plan"), _delay("w"), _until_ref("{{nodes.w.output.at}}")],
            [_edge("plan", "w"), _edge("w", "d")],
        )[0]
    )
    # malformed reference
    assert (
        "not one reference"
        in _pipe026_graph(
            [_node("plan"), _until_ref("{{nodes.plan.output.at[-1]}}")], [_edge("plan", "d")]
        )[0]
    )


def test_reference_compiles_to_read_keep_wait() -> None:
    asl = _compile(
        [_node("plan"), _until_ref("{{nodes.plan.output.slots[0].start}}"), _node("b")],
        [_edge("plan", "d"), _edge("d", "b")],
    )
    states = asl["States"]
    assert states["plan"]["Next"] == "d"
    read = states["d"]
    assert read["Resource"] == "arn:aws:states:::aws-sdk:s3:getObject"
    assert read["Parameters"]["Key.$"] == (
        "States.Format('{}nodes/plan/output.json', $.context.execution_prefix)"
    )
    assert read["ResultSelector"] == {"doc.$": "States.StringToJson($.Body)"}
    keep = states[read["Next"]]
    assert keep["Parameters"] == {"until.$": "$.until_plan_d.doc.data.slots[0].start"}
    wait = states[keep["Next"]]
    assert wait == {"Type": "Wait", "TimestampPath": "$.until_plan_d.until", "Next": "b"}
    assert _unreachable(asl) == []
    assert "__until_read" not in json.dumps(asl)


def test_reference_inside_a_wave_and_a_branch() -> None:
    import json as _json

    wave = _compile(
        [_node("a"), _until_ref("{{nodes.a.output.at}}"), _node("x"), _node("j")],
        [_edge("a", "d"), _edge("a", "x"), _edge("d", "j"), _edge("x", "j")],
    )
    assert _unreachable(wave) == [] and "d__wait" in _all_states(wave)
    branch = _compile(
        [_node("a"), _branch(), _until_ref("{{nodes.a.output.at}}"), _node("ok")],
        [_edge("a", "cb"), _edge("cb", "d", "true"), _edge("cb", "ok", "false")],
    )
    assert _unreachable(branch) == [] and "__until_read" not in _json.dumps(branch)


def test_a_trigger_reference_reads_the_trigger_output() -> None:
    from domain.models import PipelineSettings
    from infra.sfn_generator import SfnDefinitionGenerator

    nodes = [_until_ref("{{nodes.manual.output.params.publish_at}}"), _node("b")]
    asl = SfnDefinitionGenerator().generate(
        nodes,
        [_edge("d", "b")],
        PipelineSettings(),
        lambda_arns={"b": "arn:aws:lambda:us-east-1:0:function:b"},
        trigger_aliases={"manual": "n_trig"},
    )
    assert "nodes/n_trig/output.json" in asl["States"]["d"]["Parameters"]["Key.$"]
