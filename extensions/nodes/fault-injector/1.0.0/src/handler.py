"""fault-injector node handler (1.0.0) — allowlisted failure repertoire.

Ships permanently: retry policies, tolerance thresholds, redrive, playback
failure rendering, and map partial-success paths are only trustworthy if they
can be exercised on demand. The repertoire is FIXED and allowlisted — the six
contract error classes, succeed-on-attempt-N, fail-until-redriven, bounded
sleep-then-succeed, and long-sleep for abort testing. Sleep caps keep a misconfigured injector from
holding concurrency hostage; ``deterministic: false`` excludes it from reuse
caching so every run genuinely executes.
"""

from __future__ import annotations

import time

from medialake_node_core.errors import (
    NodeContractError,
    NodeCredentialError,
    NodePermanentError,
    NodeThrottledError,
    NodeTimeoutError,
    NodeTransientError,
)
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

_MAX_SLEEP_SECONDS = 110  # below the node's 120s timeout

_ERROR_BY_BEHAVIOR: dict[str, type[Exception]] = {
    "fail_throttled": NodeThrottledError,
    "fail_transient": NodeTransientError,
    "fail_permanent": NodePermanentError,
    "fail_timeout": NodeTimeoutError,
    "fail_contract": NodeContractError,
    "fail_credential": NodeCredentialError,
}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    behavior = str(ctx.config.get("behavior", "") or "")
    message = str(ctx.config.get("message", "Injected fault") or "Injected fault")[:500]
    sleep_seconds = min(
        max(int(ctx.config.get("sleep_seconds", 10) or 0), 0), _MAX_SLEEP_SECONDS
    )

    ctx.logger.info(
        "Fault injector activating",
        extra={"behavior": behavior, "retry_attempt": ctx.retry_attempt},
    )

    if behavior == "succeed":
        pass
    elif behavior in _ERROR_BY_BEHAVIOR:
        raise _ERROR_BY_BEHAVIOR[behavior](message)
    elif behavior == "succeed_on_attempt":
        target = int(ctx.config.get("succeed_on_attempt", 2) or 2)
        # retry_attempt is 0-based; the config is the 1-based attempt number.
        if ctx.retry_attempt + 1 < target:
            raise NodeTransientError(
                f"{message} (attempt {ctx.retry_attempt + 1}/{target})"
            )
    elif behavior == "succeed_after_redrive":
        # A run that genuinely FAILS first time and succeeds once redriven.
        # ``succeed_on_attempt`` cannot do this: its error is transient, so the
        # state machine's own retriers re-run the step inside the same execution
        # and the run SUCCEEDS without ever failing. A permanent error is not
        # retried, so epoch 0 fails the run; a Redrive bumps ``redrive_epoch``
        # (``$$.Execution.RedriveCount``) and the same step then passes.
        if ctx.redrive_epoch < 1:
            raise NodePermanentError(
                f"{message} (redrive epoch {ctx.redrive_epoch}, fails until redriven)"
            )
    elif behavior == "sleep_then_succeed":
        time.sleep(sleep_seconds)
    elif behavior == "sleep_forever":
        # Bounded "forever": idle past this node's own timeout so SFN observes
        # a genuine timeout/abort — the cap keeps the Lambda bill bounded.
        time.sleep(_MAX_SLEEP_SECONDS + 30)
    else:
        raise NodeContractError(
            f"behavior {behavior!r} is not in the allowlisted repertoire"
        )

    return NodeOutput(
        data={
            **dict(inputs.data),
            "fault_injection": {
                "behavior": behavior,
                "attempt": ctx.retry_attempt + 1,
                "slept_seconds": sleep_seconds
                if behavior == "sleep_then_succeed"
                else 0,
            },
        }
    )
