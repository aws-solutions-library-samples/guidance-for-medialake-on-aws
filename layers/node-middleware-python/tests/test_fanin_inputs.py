"""Tests for wave-based fan-in input assembly + ``ctx.node_output``.

Verifies the additive, backward-compatible middleware capability that lets a
node read ANY upstream node's output from its deterministic S3 key:

* ``context.input_sources`` assembles ``NodeInput.inputs`` keyed by upstream
  alias, with the PRIMARY source (index 0) also driving ``NodeInput.data``.
* ``ctx.node_output(alias|instance_id)`` reads ``nodes/{id}/output.json`` data.
* Legacy single-input pipelines (no ``input_sources``) are unaffected.
"""

from __future__ import annotations

import json
from typing import Any

from node_middleware import NodeContext, NodeInput, node_handler

from .conftest import DATA_BUCKET, INSTANCE_ID, seed_input


def _seed_output(s3_client: Any, instance_id: str, data: dict, prefix: str) -> None:
    """Write a node's canonical ``output.json`` envelope to S3."""
    key = f"{prefix}nodes/{instance_id}/output.json"
    s3_client.put_object(
        Bucket=DATA_BUCKET,
        Key=key,
        Body=json.dumps(
            {
                "data": data,
                "source_instance_id": instance_id,
                "source_handle": "out",
                "artifacts": {},
            }
        ),
    )


def test_fanin_inputs_keyed_by_alias(
    s3_client: Any,
    base_context: dict[str, Any],
    execution_prefix: str,
    lambda_context,
) -> None:
    _seed_output(s3_client, "inst-A", {"a": 1}, execution_prefix)
    _seed_output(s3_client, "inst-B", {"b": 2}, execution_prefix)

    ctx_block = dict(base_context)
    ctx_block["input_sources"] = [
        {"instance_id": "inst-A", "alias": "node_a", "handle": "out"},
        {"instance_id": "inst-B", "alias": "node_b", "handle": "out"},
    ]
    ctx_block["alias_map"] = {"node_a": "inst-A", "node_b": "inst-B"}
    event = {"payload_uri": "", "context": ctx_block}

    captured: dict[str, Any] = {}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict:
        captured["inputs"] = inputs
        captured["via_helper"] = ctx.node_output("node_b")
        return {}

    result = execute(event, lambda_context)
    assert result["status"] == "completed"

    inputs = captured["inputs"]
    # Fan-in: both upstreams present, keyed by alias.
    assert set(inputs.inputs.keys()) == {"node_a", "node_b"}
    assert inputs.inputs["node_a"].data == {"a": 1}
    assert inputs.inputs["node_b"].data == {"b": 2}
    # Primary (index 0) drives inputs.data so {{prev.*}} / single-input keeps working.
    assert inputs.data == {"a": 1}
    assert inputs.source_instance_id == "inst-A"
    # ctx.node_output resolves alias -> reads that node's output.json data.
    assert captured["via_helper"] == {"b": 2}


def test_node_output_by_raw_instance_id(
    s3_client: Any,
    base_context: dict[str, Any],
    execution_prefix: str,
    lambda_context,
) -> None:
    _seed_output(s3_client, "inst-X", {"x": 9}, execution_prefix)
    event = {"payload_uri": "", "context": dict(base_context)}

    captured: dict[str, Any] = {}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict:
        # No alias_map entry -> ref is treated as a raw instance_id.
        captured["out"] = ctx.node_output("inst-X")
        return {}

    execute(event, lambda_context)
    assert captured["out"] == {"x": 9}


def test_node_output_resolves_a_non_adjacent_alias_from_the_full_map(
    s3_client: Any,
    base_context: dict[str, Any],
    execution_prefix: str,
    lambda_context,
) -> None:
    """An alias two hops upstream is not in the inbound-edge ``alias_map`` but is in the
    full ``aliases`` map the generator bakes; ``node_output`` must resolve it there."""
    _seed_output(s3_client, "n_evidence", {"frames": [1]}, execution_prefix)
    ctx_block = dict(base_context)
    ctx_block["alias_map"] = {"routing_transcript": "n_transcript"}
    ctx_block["aliases"] = {"routing_evidence": "n_evidence", "routing_transcript": "n_transcript"}
    captured: dict[str, Any] = {}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict:
        captured["out"] = ctx.node_output("routing_evidence")
        return {}

    execute({"payload_uri": "", "context": ctx_block}, lambda_context)
    assert captured["out"] == {"frames": [1]}


def test_legacy_single_input_unaffected(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
) -> None:
    """No ``input_sources`` -> inputs.inputs empty, data from own input.json."""
    seed_input(s3_client)  # writes this node's input.json {body: hello}

    captured: dict[str, Any] = {}

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict:
        captured["inputs"] = inputs
        return {}

    execute(base_event, lambda_context)
    inputs = captured["inputs"]
    assert inputs.inputs == {}
    assert inputs.data == {"body": "hello"}
    assert inputs.source_instance_id == "trigger"
    assert INSTANCE_ID  # sanity: constant imported
