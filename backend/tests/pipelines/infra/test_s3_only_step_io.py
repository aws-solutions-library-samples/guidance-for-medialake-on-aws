"""Guard: data passes between steps through S3, never through Step Functions state.

Each node writes ``nodes/{instance_id}/output.json`` and the next one reads it
(``layers/node-middleware-python/.../decorator.py``). The state machine
carries only references and control scalars. This walks every compiled shape the
characterization suites build (branching, waves, Map, failure outputs, continue mode,
joins, exclusive routing, Fail Execution, Delay from a referenced time, Wait for
Callback) and checks the rules that keep it that way:

1. A Lambda Task selects only control keys from its result (``payload_uri``, ``status``,
   ``routed_to``, the Map prepare block) — or keeps nothing (``ResultPath: null``).
2. A Lambda payload reads from state only the run context (``$.context.*``,
   ``$$.*``), a Map iteration's chunk reference, or the Map prepare block — never a
   step's data.
3. Native S3 reads exist only to make a control decision (a join's key count, a
   Delay's timestamp), and keep only that value in state.
4. Nothing else reaches out of the machine: every Task resource is one of a known set.

The middleware half (a handler's return value goes to S3, not into the Lambda
response) is ``layers/node-middleware-python/tests/test_s3_only_io.py``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from domain.models import NodeCategory

from tests.pipelines.domain import test_wait_until as WU
from tests.pipelines.infra import test_map_items_coexists_with_fanout as MI
from tests.pipelines.infra import test_sfn_fail_execution as FE
from tests.pipelines.infra import test_sfn_handled_failures as HF
from tests.pipelines.infra import test_sfn_join_policies as JP
from tests.pipelines.infra import test_sfn_routing_characterization as R
from tests.pipelines.infra.test_sfn_wait_for_callback import _wait

#: Keys a Lambda Task may lift from its result into state.
CONTROL_KEYS = frozenset(
    {
        "payload_uri",
        "status",
        "routed_to",
        "chunk_indexes",
        "chunk_count",
        "map_run_id",
        "manifest_uri",
        "decision",
    }
)
#: State paths a Lambda payload may read: the run context, Context Object, a Map
#: iteration's chunk reference, and the Map prepare control block.
ALLOWED_PAYLOAD_READ = re.compile(
    r"^(\$\$\..+|\$\.context(\..+)?|\$\.chunk_index|\$\.map(\..+)?|\$\.nodes\.[A-Za-z0-9_]+)$"
)
ALLOWED_RESOURCES = frozenset(
    {
        "arn:aws:states:::lambda:invoke",
        "arn:aws:states:::lambda:invoke.waitForTaskToken",
        "arn:aws:states:::aws-sdk:s3:putObject",  # failure output: write the error to S3
        "arn:aws:states:::aws-sdk:s3:listObjectsV2",  # join: did an input write output?
        "arn:aws:states:::aws-sdk:s3:getObject",  # Delay: read the time to wait until
        "arn:aws:states:::events:putEvents",  # StepFailureHandled
    }
)


def _walk(states: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], dict[str, Any]]]:
    for name, state in states.items():
        yield name, state, states
        for branch in state.get("Branches", []) or []:
            yield from _walk(branch["States"])
        processor = state.get("ItemProcessor") or state.get("Iterator")
        if processor:
            yield from _walk(processor["States"])


def _reads(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, inner in value.items():
            if key.endswith(".$") and isinstance(inner, str):
                yield inner
            else:
                yield from _reads(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _reads(inner)


def _invoke_processor(mode: str | None = None):
    """invoke-pipeline 1.2.0 as a step (or a map-items processor): a waiting Task."""
    from domain.models import ExecutionPattern, NodeConfig

    return NodeConfig(
        instance_id="n_proc",
        node_type="invoke-pipeline",
        alias="proc",
        category=NodeCategory.FLOW,
        execution_pattern=ExecutionPattern.TASK_TOKEN,
        version="1.2.0",
        configuration={"collection_mode": mode} if mode else {},
    )


def _shapes() -> Iterator[tuple[str, list, list]]:
    for name, build in R._SHAPES.items():
        if name in R._REFUSED:
            continue
        nodes, edges = build()[:2]
        yield f"routing/{name}", nodes, edges
    for prefix, shapes in (("fail", FE.SHAPES), ("join", JP.SHAPES), ("handled", HF.SHAPES)):
        for name, (nodes, edges, refused) in shapes.items():
            if not refused:
                yield f"{prefix}/{name}", nodes, edges
    yield "callback", [R._node("a"), _wait(), R._node("b")], [R._edge("a", "w"), R._edge("w", "b")]
    yield (
        "map_over_invoke_pipeline",
        [R._node("a"), MI._map_node(), _invoke_processor()],
        [MI._edge("a", "n_map")],
    )
    yield (
        "invoke_start_each",
        [R._node("a"), _invoke_processor("start_each"), R._node("b")],
        [R._edge("a", "n_proc"), R._edge("n_proc", "b")],
    )
    yield (
        "callback_timed_out",
        [R._node("a"), _wait(), R._node("ok"), R._node("late")],
        [R._edge("a", "w"), R._edge("w", "ok", "result"), R._edge("w", "late", "timed_out")],
    )
    yield (
        "delay_until_reference",
        [R._node("plan"), WU._until_ref("{{nodes.plan.output.slots[0].start}}"), R._node("b")],
        [R._edge("plan", "d"), R._edge("d", "b")],
    )
    yield (
        "http_routed",
        [
            R._node("h", "http-request", NodeCategory.FLOW),
            R._node("ok"),
            R._node("bad"),
        ],
        [R._edge("h", "ok", "success"), R._edge("h", "bad", "client_error")],
    )


SHAPES = list(_shapes())


def _compile(nodes, edges) -> dict[str, Any]:
    # With a bus, so continue-mode and tolerated-join states compile to putEvents.
    return HF._compile(nodes, edges)


def violations(asl: dict[str, Any], label: str = "") -> list[str]:
    """Every way ``asl`` moves step data through state. Empty means S3-only."""
    found: list[str] = []
    for name, state, scope in _walk(asl["States"]):
        if state.get("Type") != "Task":
            continue
        resource = str(state["Resource"])
        if resource not in ALLOWED_RESOURCES:
            found.append(f"{label}: {name} calls {resource}")
            continue
        if resource.startswith("arn:aws:states:::lambda:invoke"):
            keys = {k.removesuffix(".$") for k in (state.get("ResultSelector") or {})}
            if "ResultSelector" not in state and state.get("ResultPath", "$") is not None:
                found.append(f"{label}: {name} keeps its whole result in state")
            if keys - CONTROL_KEYS:
                found.append(f"{label}: {name} selects {sorted(keys - CONTROL_KEYS)}")
            if "OutputPath" in state:
                found.append(f"{label}: {name} narrows output to its result")
            for path in _reads(state["Parameters"]["Payload"]):
                if not ALLOWED_PAYLOAD_READ.match(path):
                    found.append(f"{label}: {name} reads {path}")
        elif resource.endswith("s3:getObject"):
            keep = scope.get(state.get("Next", ""), {})
            if not (
                keep.get("Type") == "Pass"
                and list(keep.get("Parameters", {})) == ["until.$"]
                and keep.get("ResultPath") == state.get("ResultPath")
            ):
                found.append(f"{label}: {name}'s object is kept in state")
        elif resource.endswith("s3:listObjectsV2"):
            if state.get("ResultSelector") != {"count.$": "$.KeyCount"}:
                found.append(f"{label}: {name} keeps more than a key count")
        elif resource.endswith("s3:putObject"):
            # The Body must be the object (written as JSON). States.JsonToString stores a
            # quoted JSON string that no node can read as its input.
            body = str(state["Parameters"].get("Body.$", ""))
            if "JsonToString" in body or not body.startswith("$."):
                found.append(f"{label}: {name} writes its Body as a string, not a JSON object")
            key = str(state["Parameters"].get("Key.$", ""))
            if not key.endswith("/output.json', $.context.execution_prefix)") or (
                state.get("ResultPath", "$") is not None
            ):
                found.append(f"{label}: {name} writes outside a step output")
    return found


@pytest.mark.parametrize(("label", "nodes", "edges"), SHAPES, ids=[s[0] for s in SHAPES])
def test_steps_exchange_data_only_through_s3(label: str, nodes, edges) -> None:
    assert violations(_compile(nodes, edges), label) == []


def _mutated(mutate) -> dict[str, Any]:
    asl = _compile([R._node("a"), R._node("b")], [R._edge("a", "b")])
    mutate(asl["States"])
    return asl


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda st: st["a"]["ResultSelector"].update({"data.$": "$.Payload.data"}),
            "selects ['data']",
        ),
        (lambda st: st["a"].pop("ResultSelector"), "keeps its whole result"),
        (
            lambda st: st["b"]["Parameters"]["Payload"].update({"prev.$": "$.nodes.a.data"}),
            "reads $.nodes.a.data",
        ),
        (
            lambda st: st["a"].update({"Resource": "arn:aws:states:::dynamodb:getItem"}),
            "calls arn:aws:states:::dynamodb",
        ),
        (lambda st: st["a"].update({"OutputPath": "$.Payload"}), "narrows output"),
    ],
)
def test_the_guard_catches_state_borne_data(mutate, expected: str) -> None:
    found = violations(_mutated(mutate))
    assert any(expected in f for f in found), found


def test_the_shape_list_covers_every_task_resource() -> None:
    seen = {
        str(state["Resource"])
        for _, nodes, edges in SHAPES
        for _, state, _ in _walk(_compile(nodes, edges)["States"])
        if state.get("Type") == "Task"
    }
    assert seen == ALLOWED_RESOURCES, ALLOWED_RESOURCES - seen


def test_the_map_finalize_reads_only_the_prepare_block() -> None:
    """The one `$.nodes.<id>` read a payload makes: the Map prepare control block."""
    nodes, edges = R._SHAPES["branch_with_map_processor"]()[:2]
    asl = _compile(nodes, edges)
    reads = {
        (name, path)
        for name, state, _ in _walk(asl["States"])
        if state.get("Type") == "Task" and "lambda" in str(state["Resource"])
        for path in _reads(state["Parameters"]["Payload"])
        if path.startswith("$.nodes.")
    }
    assert {name for name, _ in reads} == {"map__finalize"}
    # The prepare Task carries the node's own state name (``{name}`` → ``{name}__map``).
    prepare = next(s for n, s, _ in _walk(asl["States"]) if n == "map")
    assert set(prepare["ResultSelector"]) <= {f"{k}.$" for k in CONTROL_KEYS}
    assert json.dumps(prepare["ResultSelector"]).count("$.Payload.") == len(
        prepare["ResultSelector"]
    )
