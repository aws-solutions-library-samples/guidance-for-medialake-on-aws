"""Invocations projector — DynamoDB Streams → conformed fact → buffer queue.

The first hop of the durability path. It reads the Models domain's own invocation
rows and republishes them in the platform-wide shape
(``shared_utilities.invocation.InvocationFact``) onto an SQS queue, which the
archiver drains in batches.

WHY THE QUEUE IS BETWEEN THE STREAM AND THE LAKE
------------------------------------------------
DynamoDB Streams retain **24 hours**. SQS retains up to **14 days**. Putting the
queue in the middle turns "the lake writer was broken over a long weekend" from data
loss into a backlog, and gives the write path a DLQ of its own that is independent
of the stream's own retry.

It also decouples cadence: the stream delivers continuously in small batches, while
the lake wants few, large commits. The queue is what lets those two rates differ.

WHY THIS PROJECTS RATHER THAN FORWARDING THE RAW IMAGE
------------------------------------------------------
The archiver could have read the domain's own record shape directly, and then the
cold export would be shaped by whatever the Models table happens to store. Every
other surface would then need its own archiver, its own schema and its own place
for the same idea, which is precisely the divergence this design exists to remove.
Projecting here means the conformed contract is enforced at the boundary, by the
domain that owns the data, and everything downstream is domain-agnostic.

WHY ONLY ``INV#`` ROWS
----------------------
The table also holds ``JOB#`` rows for async jobs. A job is the *mechanism* by which
an invocation runs, not a second invocation, and the invocation row is already
written for a queued call (``executeInvocation`` writes it before the job reaches a
terminal state). Archiving both would double-count every async call.
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer

from shared_utilities import background_middleware
from shared_utilities.invocation import (
    InvocationDomain,
    InvocationFact,
    InvocationStatus,
    LogRef,
    conformed_cost,
    normalise_timestamp,
    normalise_usage_keys,
)
from shared_utilities.sqs_send import send_message_batch

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()
_sqs: Any = None

#: Only invocation rows are projected. See the module docstring for why jobs are not.
INVOCATION_SK_PREFIX = "INV#"

#: The Models domain records a terminal outcome as ``success`` | ``error``. There is
#: no in-progress invocation row: ``writeInvocationRecord`` is called after the
#: provider call returns, so a row exists only once the work has finished.
_STATUS = {
    "success": InvocationStatus.SUCCEEDED,
    "error": InvocationStatus.FAILED,
}

#: Attribution keys the shared contract accepts. Anything else the domain carries
#: goes into ``attributes`` instead of being dropped, because a rejected key would
#: fail the whole record.
_CALLER_CONTEXT_PASSTHROUGH = (
    "agent_id",
    "session_id",
    "turn_id",
    "pipeline_id",
    "node_id",
    "execution_id",
    "prompt_id",
)

#: Domain-specific fields worth keeping, but which no cross-domain reader needs — so
#: they belong in ``attributes`` rather than in a conformed column.
_ATTRIBUTE_FIELDS = (
    "aliasId",
    "provider",
    "providerModelId",
    "region",
    "invocationType",
    "mode",
    "routeIndex",
    "retryCount",
    "promptId",
    "promptVersion",
    "passCount",
    "enforcementApplied",
)


def sqs_client() -> Any:
    global _sqs
    if _sqs is None:
        import boto3

        _sqs = boto3.client("sqs")
    return _sqs


def _deserialize(image: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def _sk_of(record: dict[str, Any]) -> str:
    keys = record.get("dynamodb", {}).get("Keys", {})
    sk = keys.get("SK", {})
    return sk.get("S", "") if isinstance(sk, dict) else str(sk)


def _jsonable(value: Any) -> Any:
    """Coerce a deserialised DynamoDB value into something JSON keeps as-is.

    ``TypeDeserializer`` turns every ``N`` into a ``Decimal``, and ``json.dumps``
    with ``default=str`` would render that as a STRING. A usage count arriving in
    the lake as ``"100"`` instead of ``100`` cannot be summed by Athena without
    casting at every read, and silently breaks any aggregation that forgets to —
    so numbers are normalised here, once, at the boundary.

    Integral decimals become ``int`` and the rest ``float``. Cost amounts do NOT
    come through this path: they stay in their own JSON blob where the exact
    decimal string is what matters, per ``shared_utilities.cost``'s rule that
    money never touches a float.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


def _timings(item: dict[str, Any]) -> tuple[str, str]:
    """Derive ``(started_at, completed_at)`` from ``executedAt`` and ``latencyMs``.

    The Models record stores when the call was *recorded* plus how long it took, not
    a start and an end. The start is therefore derived by subtracting the latency,
    which is more truthful than reporting the same instant for both and leaves
    ``duration_ms`` consistent with the pair — the contract derives duration from
    the timestamps, so a fabricated equal pair would report every call as
    instantaneous.
    """
    from datetime import datetime, timedelta

    completed = normalise_timestamp(str(item["executedAt"]))
    latency_ms = int(item.get("latencyMs") or 0)
    started = datetime.fromisoformat(completed) - timedelta(milliseconds=latency_ms)
    return normalise_timestamp(started), completed


def to_fact(item: dict[str, Any]) -> InvocationFact:
    """Map one stored Models invocation row onto the conformed contract.

    ``scope_id`` is the logical model id, because "last X for this thing" on the
    Models page means per model. The alias — which is a pointer to a model, not the
    thing that ran — goes to ``attributes``.
    """
    started_at, completed_at = _timings(item)
    status = _STATUS.get(str(item.get("status") or ""), InvocationStatus.FAILED)

    caller_context = {
        key: str(value)
        for key, value in (item.get("callerContext") or {}).items()
        if key in _CALLER_CONTEXT_PASSTHROUGH and value not in (None, "")
    }
    attributes = {
        key: _jsonable(item[key]) for key in _ATTRIBUTE_FIELDS if item.get(key) not in (None, "")
    }

    # Normalised onto the conformed vocabulary. This domain names its quantities
    # inputTokens/outputTokens; the index mapping is dynamic:strict and declares
    # input_tokens/output_tokens, so an un-normalised key is a REJECTED write rather than
    # a mis-mapped field - the fast tier would silently stop receiving invocations.
    usage = normalise_usage_keys(
        {k: _jsonable(v) for k, v in (item.get("usage") or {}).items() if v is not None}
    )
    # The conformed cost column, so recent and archived rows are priced exactly like the
    # hot row. It used to ride in ``attributes.cost`` as every key stringified - nested
    # ``appliedRates`` included, as a Python repr - which neither deeper tier read.
    # The amount stays a decimal STRING: money never goes through a float.
    stored_cost = item.get("cost") or {}
    cost = conformed_cost(
        stored_cost.get("totalCost"),
        stored_cost.get("currency"),
        unpriced_reason=str(stored_cost.get("reason") or ""),
    )
    # Which rate table priced it is provenance, not a conformed column.
    if stored_cost.get("pricingSource"):
        attributes["pricingSource"] = str(stored_cost["pricingSource"])

    log_ref = None
    ref = item.get("resultRef") or item.get("requestRef")
    if ref and ref.get("bucket") and ref.get("key"):
        log_ref = LogRef(
            bucket=str(ref["bucket"]),
            key=str(ref["key"]),
            size_bytes=int(ref.get("sizeBytes") or 0),
            content_type=str(ref.get("contentType") or "application/json"),
        )

    fact = InvocationFact.started(
        tenant_id=str(item["tenantId"]),
        domain=InvocationDomain.MODELS,
        scope_id=str(item.get("logicalModelId") or item.get("providerModelId") or "unknown"),
        source_service=str(item.get("sourceService") or "models"),
        invocation_id=str(item["invocationId"]),
        started_at=started_at,
        correlation_id=str(item.get("correlationId") or ""),
        caller_context=caller_context,
        usage=usage,
        attributes=attributes,
        log_ref=log_ref,
    )
    return fact.completed(
        status=status,
        completed_at=completed_at,
        # error_code is required for FAILED and refused otherwise, so it is only
        # ever passed for the failing branch.
        error_code=(
            str(item.get("errorCode") or "UNKNOWN") if status is InvocationStatus.FAILED else ""
        ),
        cost=cost,
    )


def _entries(records: list[dict[str, Any]]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Build SQS entries, isolating records that cannot be projected."""
    entries: list[dict[str, str]] = []
    failures: list[dict[str, str]] = []
    for record in records:
        sequence = record.get("dynamodb", {}).get("SequenceNumber", "")
        if record.get("eventName") not in ("INSERT", "MODIFY"):
            continue
        if not _sk_of(record).startswith(INVOCATION_SK_PREFIX):
            continue
        image = record.get("dynamodb", {}).get("NewImage")
        if not image:
            continue
        try:
            fact = to_fact(_deserialize(image))
            entries.append(
                {"body": json.dumps(fact.as_row(), default=str), "tenant_id": fact.tenant_id}
            )
        except Exception:  # noqa: BLE001 — one bad row must not block the stream
            logger.exception(
                "Could not project invocation row; isolating it",
                extra={"sequence_number": sequence},
            )
            failures.append({"itemIdentifier": sequence})
    return entries, failures


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Project one Streams batch onto the buffer queue."""
    entries, failures = _entries(event.get("Records", []))
    if not entries:
        return {"batchItemFailures": failures}

    queue_url = os.environ["INVOCATIONS_QUEUE_URL"]
    client = sqs_client()
    # Each message carries its tenant, so a Streams batch spanning tenants is sent as
    # one batch call per tenant; the helper chunks each at the SQS limit of 10.
    by_tenant: dict[str, list[dict[str, str]]] = {}
    for entry in entries:
        by_tenant.setdefault(entry["tenant_id"], []).append({"body": entry["body"]})
    for tenant_id, messages in by_tenant.items():
        responses = send_message_batch(queue_url, messages, tenant_id=tenant_id, client=client)
        failed = [f for r in responses for f in r.get("Failed") or []]
        if failed:
            # Fail the whole Streams batch rather than the individual records: the
            # stream is replayable and the archiver's MERGE is idempotent, so a
            # redelivery is a no-op, whereas partially-enqueued work with no record
            # of which entries landed is not recoverable.
            logger.error(
                "SQS rejected part of the batch; redelivering the Streams batch",
                extra={"failed": len(failed)},
            )
            raise RuntimeError(f"send_message_batch rejected {len(failed)} entries")

    logger.info("Projected invocations", extra={"enqueued": len(entries)})
    return {"batchItemFailures": failures}
