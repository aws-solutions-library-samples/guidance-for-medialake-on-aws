"""delay node handler (1.2.0) — compile-target stub.

The delay node compiles to a NATIVE Step Functions Wait state
(``flow_type: wait``): no Lambda executes during the pause. This handler
exists only so the node participates uniformly in provisioning and direct
invocation tooling — if it ever runs, it passes the input through unchanged
and reports that the wait happens in the state machine, not here.
"""

from __future__ import annotations

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    ctx.logger.info(
        "delay node invoked directly — the compiled pipeline uses a native "
        "Wait state and never calls this Lambda",
        extra={"configured_seconds": ctx.config.get("seconds")},
    )
    return NodeOutput(data=dict(inputs.data))
