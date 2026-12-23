"""Agent invocations projector — Streams → conformed fact → buffer queue.

The Agents counterpart of the Models projector. What is shared lives in
``shared_utilities`` (the contract, and the cold drain the archiver uses); what is here
is the one genuinely domain-specific thing: how an Agents ``InvocationRecord`` maps
onto the conformed contract.

WHY AGENTS NEEDS ITS OWN MAPPING
--------------------------------
The record shapes differ in ways no shared code could guess:

* Agents carries BOTH a lifecycle ``status`` (``in_progress`` … ``cancelled``) and a
  separate ``outcome`` (``success`` | ``error`` | ``timeout`` | ``cancelled``), where
  Models has only a terminal ``success``/``error``. The two can disagree — a
  ``completed`` invocation whose outcome is ``error`` is a real state — and the
  conformed status has to be derived from both rather than copied from either.
* Agent invocations are genuinely long-lived and observable mid-flight, so
  ``IN_PROGRESS`` is a state that reaches the export. Models only ever writes a
  terminal row.
* Cost lives in flat ``cost_amount`` / ``cost_currency`` fields plus ``cost_fact_ids``
  pointing at the separate cost-fact export, rather than in a nested object.

WHY ONLY RUN ROWS
-----------------
One Fabric run is one invocation, keyed by the run id.
The agents table also holds agents, versions, sessions, events and actions; only
the run row (``SK = META``, ``record_type = fabric_run``) describes something that
RAN. A run with no agent (a direct external MCP call) is not an agent invocation.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from domain.run_facts import RUN_RECORD_TYPE, RUN_SK, is_run_row, run_to_fact
from domain.run_facts import jsonable as _jsonable

from shared_utilities import background_middleware
from shared_utilities.invocation import (
    InvocationDomain,
    InvocationFact,
    InvocationStatus,
    conformed_cost,
    derive_status,
    normalise_timestamp,
    normalise_usage_keys,
)
from shared_utilities.sqs_send import send_message_batch

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()
_sqs: Any = None

#: Legacy invocation rows. Nothing writes them since the Agent Fabric (decided
#: 2026-11-07, A): one run is one invocation. Kept only as a name for readers.
INVOCATION_SK_PREFIX = "INV#"

#: Agents' terminal ``outcome`` → the conformed status.
#:
#: ``timeout`` maps to FAILED because a timed-out invocation did not do what it was
#: asked; keeping it distinct would mean a fourth conformed status that only one domain
#: emits, and every cross-domain reader would have to learn it. The original value is
#: preserved in ``attributes.outcome``, so nothing is lost.
_OUTCOME = {
    "success": InvocationStatus.SUCCEEDED,
    "error": InvocationStatus.FAILED,
    "timeout": InvocationStatus.FAILED,
    "cancelled": InvocationStatus.CANCELLED,
}

#: Agents' lifecycle ``status``, used when no outcome has been recorded yet.
_LIFECYCLE = {
    "in_progress": InvocationStatus.IN_PROGRESS,
    "completed": InvocationStatus.SUCCEEDED,
    "failed": InvocationStatus.FAILED,
    "timeout": InvocationStatus.FAILED,
    "cancelled": InvocationStatus.CANCELLED,
}

#: Attribution keys the shared contract accepts, filtered rather than forwarded
#: blindly: an unknown key would fail the whole record.
_CALLER_CONTEXT = ("agent_id", "session_id", "turn_id", "invocation_id")

#: Domain-specific fields worth keeping but which no cross-domain reader needs.
_ATTRIBUTE_FIELDS = (
    "revision_id",
    "kind",
    "principal_id",
    "model_id",
    "outcome",
    "tools_allowed",
    "tools_attempted",
    "parent_invocation_id",
    "cost_fact_ids",
    "cost_unpriced_count",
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


def _status_of(item: dict[str, Any]) -> InvocationStatus:
    """Derive the conformed status from the outcome, falling back to the lifecycle.

    Outcome wins when present, because it is the more specific statement: a record can
    be ``completed`` with an ``error`` outcome, and reporting that as SUCCEEDED would
    make a failure invisible to every reader that filters on status.
    """
    # Delegates to the shared derivation, so the projector and the API's hot-tier
    # conformance cannot disagree about what a record means.
    return derive_status(
        lifecycle=str(item.get("status") or ""),
        outcome=str(item.get("outcome") or ""),
    )


def to_fact(item: dict[str, Any]) -> InvocationFact:
    """Map one stored row onto the conformed contract: a Fabric run, or a legacy
    invocation row (read paths only; nothing writes those any more)."""
    if item.get("record_type") == RUN_RECORD_TYPE:
        return run_to_fact(item)
    return _legacy_to_fact(item)


def _legacy_to_fact(item: dict[str, Any]) -> InvocationFact:
    """Map one legacy Agents invocation row onto the conformed contract."""
    status = _status_of(item)

    caller_context = {
        key: str(item[key])
        for key in _CALLER_CONTEXT
        if item.get(key) not in (None, "") and key != "invocation_id"
    }
    if item.get("agent_id"):
        caller_context["agent_id"] = str(item["agent_id"])

    attributes = {
        key: _jsonable(item[key]) for key in _ATTRIBUTE_FIELDS if item.get(key) not in (None, "")
    }

    # Token counts are the measured quantity here. Absent is NOT zero, so a field the
    # record does not carry is omitted rather than defaulted — a run that reported no
    # token count is not a run that consumed none.
    # Normalised even though this domain already uses the conformed spelling: the
    # normaliser is where "which spelling is canonical" is decided, and a domain that
    # skips it is a domain that silently diverges the day it adds a quantity.
    usage = normalise_usage_keys(
        {
            name: _jsonable(item[name])
            for name in ("input_tokens", "output_tokens")
            if item.get(name) is not None
        }
    )

    # Cost is flat here rather than nested, and the amount is kept as an exact decimal
    # STRING: shared_utilities.cost's first rule is that money never goes through a
    # float, since one domain doing binary-float arithmetic makes cross-domain sums
    # disagree by amounts nobody can explain.
    # A run whose ledger has unpriced facts has an amount that is a LOWER BOUND, so it is
    # marked rather than presented as complete.
    cost = conformed_cost(
        item.get("cost_amount"),
        item.get("cost_currency"),
        unpriced_reason="PARTIALLY_PRICED" if int(item.get("cost_unpriced_count") or 0) else "",
    )

    fact = InvocationFact.started(
        tenant_id=str(item["tenant_id"]),
        domain=InvocationDomain.AGENTS,
        # The agent, because "last X for this thing" on the Agents page means per
        # agent. The revision goes to attributes: it identifies which version ran, not
        # what ran.
        scope_id=str(item["agent_id"]),
        source_service=str(item.get("source_service") or "agents"),
        invocation_id=str(item["invocation_id"]),
        started_at=normalise_timestamp(str(item["started_at"])),
        correlation_id=str(item.get("correlation_id") or ""),
        caller_context=caller_context,
        usage=usage,
        attributes=attributes,
        cost=cost,
    )

    if not status.is_terminal:
        # Agent invocations are genuinely observable mid-flight, unlike the Models
        # ones, so an in-progress row reaches the export as-is.
        return fact

    completed_at = item.get("completed_at")
    return fact.completed(
        status=status,
        # A terminal record with no completion time still needs one, and the start is
        # the only defensible value: inventing "now" would report a duration that
        # depends on when the archiver happened to run.
        completed_at=normalise_timestamp(str(completed_at)) if completed_at else fact.started_at,
        error_code=(
            str(item.get("outcome") or "ERROR").upper() if status is InvocationStatus.FAILED else ""
        ),
        error_message=str(item.get("error_message") or ""),
    )


def stream_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The stream records of one batch, from the dispatcher's SQS messages.

    The stream dispatcher forwards each run write unchanged as an SQS message body
    (the stream keeps two readers per shard). A message's ``messageId`` becomes the
    record's sequence number, so a failure is reported by the id SQS expects. A
    record that is already a stream record (a direct stream source) passes through.
    """
    out: list[dict[str, Any]] = []
    for record in records:
        if "body" not in record:
            out.append(record)
            continue
        inner = json.loads(record["body"])
        inner.setdefault("dynamodb", {})["SequenceNumber"] = record.get("messageId", "")
        out.append(inner)
    return out


def _entries(records: list[dict[str, Any]]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    entries: list[dict[str, str]] = []
    failures: list[dict[str, str]] = []
    for record in records:
        sequence = record.get("dynamodb", {}).get("SequenceNumber", "")
        if record.get("eventName") not in ("INSERT", "MODIFY"):
            continue
        if _sk_of(record) != RUN_SK:
            continue
        image = record.get("dynamodb", {}).get("NewImage")
        if not image:
            continue
        try:
            item = _deserialize(image)
            if not is_run_row(item):
                continue
            fact = to_fact(item)
            entries.append(
                {"body": json.dumps(fact.as_row(), default=str), "tenant_id": fact.tenant_id}
            )
        except Exception:  # noqa: BLE001 — one bad row must not block the stream
            logger.exception(
                "Could not project agent invocation row; isolating it",
                extra={"sequence_number": sequence},
            )
            failures.append({"itemIdentifier": sequence})
    return entries, failures


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Project one Streams batch onto the buffer queue."""
    entries, failures = _entries(stream_records(event.get("Records", [])))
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
            # Fail the whole Streams batch rather than individual records: the stream
            # is replayable and the archiver's MERGE is idempotent, so a redelivery is
            # a no-op — whereas partially-enqueued work with no record of which
            # entries landed is not recoverable.
            raise RuntimeError(f"send_message_batch rejected {len(failed)} entries")

    logger.info("Projected agent invocations", extra={"enqueued": len(entries)})
    return {"batchItemFailures": failures}
