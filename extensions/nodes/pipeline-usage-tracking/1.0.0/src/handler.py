"""Price one pipeline execution, per state — m2cv6's ``StateUsageTracking``.

The last state of a diarization run. Reads its OWN Step Functions execution history,
resolves each invoked function's memory and architecture, and writes one
``usage_tracking.json`` with per-state invocation counts, billed seconds and estimated
cost, plus the run's wall time and total.

## What this adds that the platform did not already have

Media Lake already emits ``NodeExecutionDuration`` and ``NodeExecutionCount`` per node to
CloudWatch, and the Models Service already prices every model invocation. What was missing
is the AGGREGATE: one artifact that adds up a whole run, which is the thing an operator
compares between the native diarization subgraph and the external m2cv6 state machine it
replaces. Per-node metrics cannot answer "what did that run cost" without a query per
node and a price table nobody has.

## Three honesty properties, because a cost figure invites over-trust

* **Billed duration is APPROXIMATED** — succeeded-minus-scheduled from the history,
  m2cv6's own choice, which includes Step Functions' scheduling overhead and so runs
  slightly high. Published as ``billed_sec_source`` rather than presented as the invoice.
* **Memory and architecture are read NOW**, from the live function configuration, so a
  function reconfigured since the run reprices history it did not run under. Published
  per row as ``config_resolved``.
* **The pricing table is us-east-1's.** Published as ``pricing_region``; a deployment
  elsewhere pays slightly differently and the document says so instead of implying a
  universal number.

## It never fails the pipeline

Cost accounting is bookkeeping about a run that has already done its work. A missing IAM
grant, a throttled ``GetExecutionHistory`` or a truncated history must not turn a
successful diarization into a failed execution — so every failure path returns a document
with ``status: "unavailable"`` and a reason, and the node still succeeds. That is the
opposite of the runtime-resource registry's contract (where a bookkeeping failure hides a
resource that will keep costing money); here the resources are Lambda invocations that
have already been billed whether or not this node describes them.

"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

import usage  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
)

log = logging.getLogger(__name__)

__all__ = ["USAGE_DOCUMENT_NAME", "handler", "resolve_function_configs"]

#: The artifact name, matching m2cv6's ``usage_tracking.json`` so a reader comparing the
#: two runs looks for the same file.
USAGE_DOCUMENT_NAME = "usage_tracking.json"

#: Hard cap on history pages. A redriven execution with a wide Map can produce a very long
#: history, and this node is bookkeeping — it must not spend the wall clock paging. On
#: hitting the cap the document reports `history_truncated: true` rather than quietly
#: pricing a prefix of the run as though it were the whole thing.
MAX_HISTORY_PAGES = 20


def resolve_function_configs(
    lambda_client: Any, arns: set[str]
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """``({arn: {memory_mb, architecture}}, unresolved_arns)``.

    Cached per invocation by the caller passing a de-duplicated set: a Map state schedules
    the same function many times and one ``GetFunctionConfiguration`` answers for all of
    them.

    An ARN that cannot be read is RETURNED as unresolved rather than defaulted silently.
    ``summarise`` then prices it at 128 MB / x86_64 and flags the row, so the total is a
    lower bound with the gap named instead of a number that looks complete.
    """
    configs: dict[str, dict[str, Any]] = {}
    unresolved: list[str] = []
    for arn in sorted(arns):
        if not arn:
            continue
        try:
            response = lambda_client.get_function_configuration(FunctionName=arn)
        except Exception as exc:  # noqa: BLE001 — any failure is "unresolved", not fatal
            log.warning(
                "USAGE_TRACKING_CONFIG_UNRESOLVED",
                extra={
                    "journal_event": "USAGE_TRACKING_CONFIG_UNRESOLVED",
                    "lambda_arn": arn,
                    "error": str(exc),
                },
            )
            unresolved.append(arn)
            continue
        architectures = response.get("Architectures") or [usage.X86_64]
        configs[arn] = {
            "memory_mb": int(response.get("MemorySize") or 128),
            "architecture": str(architectures[0]),
        }
    return configs, unresolved


def _read_history(sfn_client: Any, execution_arn: str) -> tuple[list[dict[str, Any]], bool]:
    """``(events, truncated)`` — the execution history, oldest first.

    ``includeExecutionData=False``: this node needs event TYPES and TIMESTAMPS, never
    payloads, and execution data on a diarization run contains transcript text. Asking for
    it would put that text in this Lambda's memory and its logs for no purpose.
    """
    events: list[dict[str, Any]] = []
    token: str | None = None
    for _ in range(MAX_HISTORY_PAGES):
        kwargs: dict[str, Any] = {
            "executionArn": execution_arn,
            "maxResults": 1000,
            "reverseOrder": False,
            "includeExecutionData": False,
        }
        if token:
            kwargs["nextToken"] = token
        page = sfn_client.get_execution_history(**kwargs)
        events.extend(page.get("events") or [])
        token = page.get("nextToken")
        if not token:
            return events, False
    return events, True


def _unavailable(reason: str, detail: str) -> NodeOutput:
    """A successful node run reporting that the accounting could not be produced.

    Cost accounting is bookkeeping about work that already happened; failing the execution
    here would turn a completed diarization into a failed pipeline over a number nobody is
    waiting on.
    """
    log.warning(
        "USAGE_TRACKING_UNAVAILABLE",
        extra={
            "journal_event": "USAGE_TRACKING_UNAVAILABLE",
            "reason": reason,
            "detail": detail,
        },
    )
    return NodeOutput(
        data={
            "usage": {
                "status": "unavailable",
                "reason": reason,
                "detail": detail,
                "states": [],
                "total_estimated_cost": 0.0,
            },
            "usage_key": None,
        }
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    started = time.monotonic()
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    execution_arn = str(getattr(ctx, "execution_arn", "") or "").strip()
    if not execution_arn:
        # A direct/manual invocation with no ASL context. There is no execution to read,
        # which is a fact about the invocation rather than a fault.
        return _unavailable(
            "no_execution_arn",
            "ctx.execution_arn is empty, so there is no execution history to read. This "
            "node prices a Step Functions run and has nothing to describe outside one.",
        )

    import boto3  # noqa: PLC0415 — absent from the unit-test environment by design

    try:
        events, truncated = _read_history(boto3.client("stepfunctions"), execution_arn)
    except Exception as exc:  # noqa: BLE001
        return _unavailable("history_unreadable", str(exc))

    attempts = usage.fold_history(events)
    if not attempts:
        return _unavailable(
            "no_lambda_attempts",
            f"{len(events)} history event(s) carried no LambdaFunctionScheduled attributable "
            "to a state. Nothing to price.",
        )

    arns = {str(r.get("resource") or "") for records in attempts.values() for r in records}
    configs, unresolved = resolve_function_configs(boto3.client("lambda"), arns)

    rows = usage.summarise(
        attempts,
        configs,
        self_state=ctx.step_name or None,
        self_elapsed_sec=time.monotonic() - started,
    )

    # Wall time from the execution's own first and last event, not from summing states:
    # states overlap inside a Map, and a sum would exceed the run's real duration.
    timestamps = [usage._epoch(e["timestamp"]) for e in events if e.get("timestamp")]
    wall_sec = round(max(timestamps) - min(timestamps), 3) if len(timestamps) >= 2 else 0.0

    document: dict[str, Any] = {
        "status": "complete",
        "execution_arn": execution_arn,
        "pipeline_id": ctx.pipeline_id,
        "execution_id": ctx.execution_id,
        "tenant_id": ctx.tenant_id,
        "pipeline_wall_sec": wall_sec,
        "total_estimated_cost": round(sum(r["estimated_cost"] for r in rows), 8),
        "num_states": len(rows),
        "num_invocations": sum(r["invocations"] for r in rows),
        # The three honesty fields. A cost figure invites over-trust, so how it was
        # obtained travels with it.
        "billed_sec_source": usage.BILLED_SEC_SOURCE,
        "pricing_region": usage.PRICING_REGION,
        "unresolved_configs": unresolved,
        "history_truncated": truncated,
        "history_events": len(events),
        "states": rows,
    }

    usage_uri = ctx.s3.node_artifact_uri(ctx.instance_id, f"usage/{USAGE_DOCUMENT_NAME}")
    ctx.s3.put_json(usage_uri, document)

    log.info(
        "USAGE_TRACKING_COMPLETE",
        extra={
            "journal_event": "USAGE_TRACKING_COMPLETE",
            "execution_arn": execution_arn,
            "num_states": len(rows),
            "num_invocations": document["num_invocations"],
            "total_estimated_cost": document["total_estimated_cost"],
            "pipeline_wall_sec": wall_sec,
            "unresolved_configs": len(unresolved),
            "history_truncated": truncated,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # The pointer, plus the summary inline. The summary is a few hundred bytes for
            # a 13-state run, so a consumer does not need a second read to answer "what
            # did it cost"; the per-state rows live in the artifact.
            "usage": {
                "status": "complete",
                "total_estimated_cost": document["total_estimated_cost"],
                "pipeline_wall_sec": wall_sec,
                "num_states": len(rows),
                "num_invocations": document["num_invocations"],
                "history_truncated": truncated,
            },
            "usage_uri": usage_uri,
            "asset_id": data.get("asset_id"),
        }
    )
