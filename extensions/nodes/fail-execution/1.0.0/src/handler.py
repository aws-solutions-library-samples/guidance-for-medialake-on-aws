"""fail-execution node handler (1.0.0) — compile-target stub.

The node compiles to a NATIVE Step Functions ``Fail`` state (``flow_type: fail``,
``infra.sfn_generator._build_fail_state``): no Lambda runs when a pipeline stops.
This handler exists only so the node participates uniformly in provisioning and
direct-invocation tooling. If it is ever invoked it does what the node means: it
fails, permanently, with the configured code and message.
"""

from __future__ import annotations

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    code = str(ctx.config.get("code") or "STOPPED")
    message = str(ctx.config.get("message") or "").strip()
    ctx.logger.info(
        "fail-execution invoked directly — the compiled pipeline uses a native "
        "Fail state and never calls this Lambda",
        extra={"code": code},
    )
    raise ValueError(f"{code}: {message}" if message else code)
