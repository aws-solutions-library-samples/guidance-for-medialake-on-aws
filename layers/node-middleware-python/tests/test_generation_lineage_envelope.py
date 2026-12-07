"""Generation contributions carried on the node-IO envelope (``generation``).

The middleware stamps each node's own model calls on its ``output.json`` as
contract-shaped contributions and passes its inputs' on one hop further. A
writer then records EVERY contribution that reached it — along the path the
data took, not every graph ancestor, and never collapsed to one guess. These
tests drive the real decorator across a chain on moto S3.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

from medialake_node_core.context import NodeInput
from medialake_node_core.generation_attribution import resolve_generated_by
from medialake_node_core.provenance import (
    MAX_ENVELOPE_GENERATION,
    output_generation,
    resolve_contributions,
)
from node_middleware import NodeContext, node_handler

from .conftest import DATA_BUCKET

#: What the Models service returns on an invoke (its ``generation`` snapshot).
RESULT = {
    "output": {"messages": []},
    "provider": {"id": "twelvelabs", "modelId": "pegasus1.5", "region": "us-east-1"},
    "diagnostics": {"invocationId": "inv-1"},
    "generation": {
        "invocationId": "inv-1",
        "invokedAt": "2026-10-02T21:20:10.000Z",
        "model": {
            "kind": "model",
            "id": "mdl_pegasus",
            "coordinate": "twelvelabs/pegasus1.5",
            "nameAtWrite": "Pegasus 1.5",
        },
        "prompt": {
            "kind": "prompt",
            "id": "01M3DPF5QVE85DQ512P6KMSZPW",
            "version": 4,
            "coordinate": "news-segment-metadata",
            "nameAtWrite": "News Segment Metadata",
        },
    },
}


def _contribution(invocation_id: str, *, prompt_id: str = "p1", hops: int = 0) -> dict:
    return {
        "role": "segmentation",
        "invocationId": invocation_id,
        "model": {"kind": "model", "id": "m", "coordinate": "prov/m", "nameAtWrite": "M"},
        "prompt": {"kind": "prompt", "id": prompt_id, "version": 1, "nameAtWrite": "P"},
        "assurance": "asserted",
        "hops": hops,
    }


def _read_envelope(s3_client: Any, prefix: str, instance_id: str) -> dict:
    body = s3_client.get_object(Bucket=DATA_BUCKET, Key=f"{prefix}nodes/{instance_id}/output.json")
    return json.loads(body["Body"].read())


def _run(base_context, lambda_context, *, instance, step, sources, handler_fn):
    ctx_block = {**base_context, "instance_id": instance, "step_name": step}
    if sources:
        ctx_block["input_sources"] = [
            {"instance_id": s, "alias": s, "handle": "out"} for s in sources
        ]
    result = node_handler(handler_fn)({"payload_uri": "", "context": ctx_block}, lambda_context)
    assert result["status"] == "completed", result


def test_contribution_survives_two_pass_through_hops(
    s3_client: Any, base_context: dict, execution_prefix: str, lambda_context
) -> None:
    def analyze(ctx: NodeContext, inputs: NodeInput) -> dict:
        ctx.record_model_invocation_from_result(RESULT, role="segmentation")
        return {"summary": "x"}

    def reshape(ctx: NodeContext, inputs: NodeInput) -> dict:
        # A transform that drops every attribution field from the payload.
        return {"items": [inputs.data.get("summary")]}

    captured: dict[str, Any] = {}

    def writer(ctx: NodeContext, inputs: NodeInput) -> dict:
        captured["contributions"], captured["truncated"] = resolve_contributions(
            inputs.data, inputs=inputs, ctx=ctx
        )
        captured["legacy"] = resolve_generated_by(inputs.data, inputs=inputs, ctx=ctx)
        return {}

    for instance, step, sources, fn in (
        ("n_analyze", "analyze", None, analyze),
        ("n_shape1", "shape1", ["n_analyze"], reshape),
        ("n_shape2", "shape2", ["n_shape1"], reshape),
        ("n_write", "write", ["n_shape2"], writer),
    ):
        _run(
            base_context,
            lambda_context,
            instance=instance,
            step=step,
            sources=sources,
            handler_fn=fn,
        )

    first = _read_envelope(s3_client, execution_prefix, "n_analyze")["generation"]
    assert first[0]["hops"] == 0 and first[0]["sourceStep"] == "analyze"
    assert first[0]["sourceNodeRunId"]
    assert first[0]["prompt"]["nameAtWrite"] == "News Segment Metadata"
    assert first[0]["model"]["coordinate"] == "twelvelabs/pegasus1.5"
    assert first[0]["assurance"] == "asserted"
    assert _read_envelope(s3_client, execution_prefix, "n_shape2")["generation"][0]["hops"] == 2
    # The writer records the contribution exactly, three steps back.
    [contribution] = captured["contributions"]
    assert not captured["truncated"]
    assert contribution["invocationId"] == "inv-1"
    assert contribution["prompt"]["id"] == "01M3DPF5QVE85DQ512P6KMSZPW"
    assert contribution["hops"] == 3 and contribution["sourceStep"] == "analyze"
    # The legacy single-block view agrees.
    assert captured["legacy"]["promptId"] == "01M3DPF5QVE85DQ512P6KMSZPW"
    assert captured["legacy"]["modelId"] == "pegasus1.5"
    assert captured["legacy"]["hops"] == 3


def test_a_node_with_no_lineage_writes_no_generation_key(
    s3_client: Any, base_context: dict, execution_prefix: str, lambda_context
) -> None:
    _run(
        base_context,
        lambda_context,
        instance="n_plain",
        step="plain",
        sources=None,
        handler_fn=lambda ctx, inputs: {"a": 1},
    )
    assert "generation" not in _read_envelope(s3_client, execution_prefix, "n_plain")


class TestOutputGeneration:
    def test_auto_own_calls_replace_inherited(self):
        inputs = NodeInput(generation=[_contribution("old")])
        records, truncated = output_generation(
            model_invocations=[_contribution("mine")],
            inputs=inputs,
            step_name="s",
            node_run_id="nr",
        )
        assert [r["invocationId"] for r in records] == ["mine"]
        assert records[0]["hops"] == 0 and records[0]["sourceStep"] == "s" and not truncated

    def test_auto_without_own_calls_inherits_one_hop_further(self):
        inputs = NodeInput(generation=[_contribution("old", hops=1)])
        records, _ = output_generation(
            model_invocations=[], inputs=inputs, step_name=None, node_run_id=None
        )
        assert [(r["invocationId"], r["hops"]) for r in records] == [("old", 2)]

    def test_append_carries_own_and_inherited(self):
        inputs = NodeInput(generation=[_contribution("old")])
        records, _ = output_generation(
            model_invocations=[_contribution("mine")],
            inputs=inputs,
            step_name="s",
            node_run_id="nr",
            policy="append",
        )
        assert [(r["invocationId"], r["hops"]) for r in records] == [("mine", 0), ("old", 1)]

    def test_pass_through_ignores_own_calls(self):
        inputs = NodeInput(generation=[_contribution("old")])
        records, _ = output_generation(
            model_invocations=[_contribution("mine")],
            inputs=inputs,
            step_name="s",
            node_run_id="nr",
            policy="pass_through",
        )
        assert [r["invocationId"] for r in records] == ["old"]

    def test_none_carries_nothing(self):
        inputs = NodeInput(generation=[_contribution("old")])
        records, truncated = output_generation(
            model_invocations=[_contribution("mine")],
            inputs=inputs,
            step_name="s",
            node_run_id="nr",
            policy="none",
        )
        assert records == [] and not truncated

    def test_diamond_reaches_one_call_once(self):
        a = NodeInput(generation=[_contribution("inv", hops=1)])
        b = NodeInput(generation=[_contribution("inv", hops=2)])
        inputs = NodeInput(generation=a.generation, inputs={"a": a, "b": b})
        records, _ = output_generation(
            model_invocations=[], inputs=inputs, step_name=None, node_run_id=None
        )
        assert len(records) == 1

    def test_overflow_is_marked_truncated(self):
        many = [_contribution(f"i{n}") for n in range(MAX_ENVELOPE_GENERATION + 1)]
        records, truncated = output_generation(
            model_invocations=[],
            inputs=NodeInput(generation=many),
            step_name=None,
            node_run_id=None,
        )
        assert truncated and len(records) == MAX_ENVELOPE_GENERATION


class TestResolveContributions:
    def test_join_of_two_prompts_records_both(self):
        """The lower-thirds case: an interview record merges a transcript prompt and a
        vision prompt. Both are recorded; nothing is guessed away."""
        a = NodeInput(generation=[_contribution("inv-1", prompt_id="dialogue")])
        b = NodeInput(generation=[_contribution("inv-2", prompt_id="lower-third")])
        inputs = NodeInput(generation=a.generation, inputs={"a": a, "b": b})
        records, truncated = resolve_contributions({}, inputs=inputs)
        assert not truncated
        assert sorted(r["prompt"]["id"] for r in records) == ["dialogue", "lower-third"]
        assert all(r["hops"] == 1 for r in records)
        # The legacy single-block view refuses to pick one.
        assert resolve_generated_by({}, inputs=inputs) is None

    def test_writer_own_call_is_hop_zero_and_joins_inherited(self):
        inputs = NodeInput(generation=[_contribution("inv-1")])

        class Ctx:
            model_invocations: ClassVar[list[dict]] = [_contribution("inv-2")]
            step_name = "write"
            node_run_id = "nr-w"

        records, _ = resolve_contributions({}, inputs=inputs, ctx=Ctx())
        by_id = {r["invocationId"]: r for r in records}
        assert by_id["inv-1"]["hops"] == 1
        assert by_id["inv-2"]["hops"] == 0 and by_id["inv-2"]["sourceNodeRunId"] == "nr-w"

    def test_truncated_input_is_reported(self):
        inputs = NodeInput(generation=[_contribution("inv-1")], generation_truncated=True)
        records, truncated = resolve_contributions({}, inputs=inputs)
        assert truncated and len(records) == 1

    def test_a_forwarded_models_response_counts_one_hop_away(self):
        records, _ = resolve_contributions(RESULT, inputs=NodeInput())
        assert [(r["invocationId"], r["hops"]) for r in records] == [("inv-1", 1)]

    def test_nothing_reaches_an_unwrapped_chain(self):
        assert resolve_contributions({"prompt_id": "guess"}, inputs=NodeInput()) == ([], False)
