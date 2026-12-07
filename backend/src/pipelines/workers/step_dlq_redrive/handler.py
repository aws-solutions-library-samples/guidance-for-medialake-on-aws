"""Step-failure DLQ redrive worker.

Event-driven SQS consumer of the per-pipeline step-failure DLQs. The provisioner
wires each pipeline's ``…-pipe-{id}-step-dlq`` queue to THIS shared Lambda via a
per-pipeline event-source mapping at deploy (created/torn down with the
pipeline), so the worker is push-driven — never a table scan (the pipelines
table has no deployed-pipeline index; listing is an OpenSearch concern).

Acts on the class-based disposition the producer stamped:

* ``auto_redrive`` (throttled / transient) → after a cooldown and while still in
  the 14-day SFN redrive window, re-run the SAME execution from its failed step
  via native ``RedriveExecution`` (no new execution, no duplicate outputs),
  capped at :data:`domain.step_dlq.MAX_AUTO_REDRIVES` redrives of that
  execution IN TOTAL. The count and the cooldown both come from
  ``DescribeExecution``: ``redriveCount`` is the execution's own redrive count,
  and the exponential cooldown is measured from its latest ``stopDate``. The
  SQS receive count cannot be the counter, because every redrive that fails
  again dead-letters NEW messages whose receive count restarts at 1, and the
  message's ``failed_at`` is the first failure's time, which never moves. Not
  cooled down yet, or the execution is running again → raise so SQS redelivers
  after the visibility timeout. Exhausted / outside the window → human review.
* ``human_review`` → stamp a ``dead_letter`` marker on the step row (durable,
  per-pipeline-queryable human-review store) and ack the message.

Partial-batch responses (``reportBatchItemFailures``) so a WAIT/failed message
is redelivered without reprocessing the whole batch.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit, single_metric
from botocore.exceptions import ClientError
from domain.step_dlq import (
    MAX_AUTO_REDRIVES,
    AutoRedriveDecision,
    Disposition,
    decide_auto_redrive,
)

logger = Logger()
tracer = Tracer()
# Namespace fallback keeps unit tests (no env) from failing the flush; deployed
# Lambdas always carry POWERTOOLS_METRICS_NAMESPACE from the base construct.
_METRICS_NAMESPACE = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Pipelines")
metrics = Metrics(namespace=_METRICS_NAMESPACE)

EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")

# RedriveExecution error codes that are DEFINITIVE: the execution cannot be
# redriven now or ever (already past its failed step, gone, or malformed ARN).
# These go to human review. Everything else (throttling, ExecutionLimitExceeded,
# AccessDenied, 5xx) is transient and must be redelivered, not acked.
_NOT_REDRIVABLE_CODES = frozenset(
    {"ExecutionNotRedrivable", "ExecutionDoesNotExist", "InvalidArn", "ValidationException"}
)

# DescribeExecution error codes meaning the execution is gone for good.
_EXECUTION_GONE_CODES = frozenset({"ExecutionDoesNotExist", "InvalidArn"})

# SFN statuses of an execution that is running again (a redrive is in flight).
_IN_FLIGHT_STATUSES = frozenset({"RUNNING", "PENDING_REDRIVE"})

_sfn = None


def _sfn_client():
    global _sfn  # noqa: PLW0603
    if _sfn is None:
        import boto3

        _sfn = boto3.client("stepfunctions")
    return _sfn


def _iso_to_epoch(iso: str) -> float | None:
    """Parse an ISO-8601 timestamp; ``None`` when missing/unparsable.

    Never returns 0.0 for bad input: callers that fed epoch-0 into the
    SFN redrive-window check concluded the execution was ~56 years old and
    permanently downgraded an auto-redrivable failure to human review.
    """
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


class _WaitForCooldown(Exception):
    """Raised to make SQS redeliver a not-yet-cooled-down message."""


def _get_execution(tenant_id: str, execution_id: str):
    """Load the execution row. Propagates read errors.

    A DynamoDB throttle/5xx/IAM error used to be swallowed into ``None``, which
    the caller could not tell apart from "execution not found" — and then acked
    the message. Raising lets the handler report a batch-item failure so SQS
    redelivers once the read works.
    """
    if not execution_id:
        return None
    from infra.repositories import ExecutionRepository

    return ExecutionRepository(EXECUTIONS_TABLE).get_execution(tenant_id, execution_id)


def _client_error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", "") or "")
    return ""


def _ts_to_epoch(value: Any) -> float | None:
    """Epoch seconds from a boto3 ``datetime``, an epoch number or an ISO string."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.timestamp()
    if isinstance(value, int | float):
        return float(value)
    return _iso_to_epoch(str(value))


def _describe_execution(arn: str) -> dict[str, Any] | None:
    """``DescribeExecution`` for the redrive decision; ``None`` when it is gone.

    ``ExecutionDoesNotExist`` / ``InvalidArn`` are definitive (``None``); any
    other error (throttle, AccessDenied, 5xx) propagates so SQS redelivers.
    """
    try:
        return _sfn_client().describe_execution(executionArn=arn)
    except ClientError as exc:
        if _client_error_code(exc) in _EXECUTION_GONE_CODES:
            return None
        logger.warning(
            "DescribeExecution failed; redelivering",
            extra={"execution_arn": arn, "error_code": _client_error_code(exc)},
        )
        raise


def _emit_pipeline_redrive_metric(pipeline_id: str) -> None:
    """``StepDlqAutoRedrivenByPipeline`` with a ``pipeline_id`` dimension.

    Pipelines are created at runtime, so CDK cannot define one alarm per
    pipeline; the stack alarms on a Metrics Insights query over this metric
    grouped by ``pipeline_id`` instead. Best-effort: a metrics failure must not
    turn a completed redrive into a redelivery (which would redrive again).
    """
    try:
        with single_metric(
            name="StepDlqAutoRedrivenByPipeline",
            unit=MetricUnit.Count,
            value=1,
            namespace=_METRICS_NAMESPACE,
        ) as metric:
            metric.add_dimension(name="pipeline_id", value=pipeline_id or "unknown")
    except Exception:  # noqa: BLE001 — observability must not fail the record
        logger.exception("Failed to emit per-pipeline redrive metric")


def _process_record(record: dict[str, Any]) -> None:
    """Handle one SQS record. Raises to force redelivery (WAIT / transient error)."""
    body = json.loads(record.get("body") or "{}")
    disposition = Disposition(body.get("disposition", Disposition.HUMAN_REVIEW.value))
    tenant_id = body.get("tenant_id", "")
    execution_id = body.get("execution_id", "")
    pipeline_id = body.get("pipeline_id", "") or ""

    if disposition != Disposition.AUTO_REDRIVE:
        # HUMAN_REVIEW — durable marker on the step row, then ack.
        _mark_human_review(tenant_id, execution_id, body)
        return

    now = time.time()
    execution = _get_execution(tenant_id, execution_id)
    if execution is None:
        # Nothing to redrive against: the execution row is genuinely absent (the
        # read itself would have raised). Durable marker, then ack.
        logger.warning(
            "Auto-redrive impossible: execution row not found; routing to human review",
            extra={"execution_id": execution_id, "tenant_id": tenant_id},
        )
        metrics.add_metric(name="StepDlqRedriveUnavailable", unit=MetricUnit.Count, value=1)
        _mark_human_review(tenant_id, execution_id, body)
        return

    arn = getattr(execution, "execution_arn", "") or ""
    if not arn:
        logger.warning(
            "Auto-redrive impossible: execution has no ARN; routing to human review",
            extra={"execution_id": execution_id},
        )
        metrics.add_metric(name="StepDlqRedriveUnavailable", unit=MetricUnit.Count, value=1)
        _mark_human_review(tenant_id, execution_id, body)
        return

    # The execution itself is the authority for the redrive decision: its own
    # redrive count (the cap) and its latest stop time (the cooldown). Neither
    # can come from the message: new messages restart the receive count, and
    # ``failed_at`` is frozen at the first failure.
    described = _describe_execution(arn)
    if described is None:
        logger.warning(
            "Auto-redrive not possible: execution no longer exists; routing to human review",
            extra={"execution_id": execution_id},
        )
        metrics.add_metric(name="StepDlqRedriveNotRedrivable", unit=MetricUnit.Count, value=1)
        _mark_human_review(tenant_id, execution_id, body)
        return

    sfn_status = str(described.get("status") or "")
    if sfn_status in _IN_FLIGHT_STATUSES:
        # Another message (or a user's Resume) already redrove it. Look again
        # after the visibility timeout: by then it has either succeeded (ack) or
        # failed again with a higher redriveCount and a fresh stopDate.
        logger.info(
            "Auto-redrive deferred: execution is running again; redelivering",
            extra={"execution_id": execution_id, "status": sfn_status},
        )
        raise _WaitForCooldown(execution_id)
    if sfn_status == "SUCCEEDED":
        logger.info(
            "Auto-redrive skipped: execution already succeeded",
            extra={"execution_id": execution_id},
        )
        metrics.add_metric(name="StepDlqRedriveSkipped", unit=MetricUnit.Count, value=1)
        return

    try:
        redrive_count = int(described.get("redriveCount") or 0)
    except (TypeError, ValueError):
        redrive_count = 0

    last_failure = _ts_to_epoch(described.get("stopDate"))
    if last_failure is None:
        last_failure = _iso_to_epoch(body.get("failed_at", ""))
    # Unknown failure time → treat as cooled down; the redriveCount cap bounds it.
    seconds_since_failure = (now - last_failure) if last_failure is not None else float("inf")

    start_time = _ts_to_epoch(described.get("startDate"))
    if start_time is None:
        start_time = _iso_to_epoch(getattr(execution, "start_time", "") or "")
    if start_time is None:
        # Age unknown → we cannot evaluate the 14-day window. Redeliver rather than
        # pretend the execution is expired; SQS retention (14 days) bounds this.
        logger.warning(
            "Auto-redrive deferred: execution start_time unknown; redelivering",
            extra={"execution_id": execution_id},
        )
        raise _WaitForCooldown(execution_id)
    execution_age = now - start_time

    decision = decide_auto_redrive(
        disposition=disposition,
        redrive_count=redrive_count,
        seconds_since_failure=seconds_since_failure,
        execution_age_seconds=execution_age,
    )

    if decision == AutoRedriveDecision.WAIT:
        # Not cooled down — redeliver after the visibility timeout.
        raise _WaitForCooldown(execution_id)

    if decision == AutoRedriveDecision.HUMAN_REVIEW:
        logger.warning(
            "Auto-redrive cap or redrive window reached; routing to human review",
            extra={
                "execution_id": execution_id,
                "pipeline_id": pipeline_id,
                "redrive_count": redrive_count,
                "max_auto_redrives": MAX_AUTO_REDRIVES,
            },
        )
        metrics.add_metric(name="StepDlqRedriveExhausted", unit=MetricUnit.Count, value=1)
        _mark_human_review(tenant_id, execution_id, body)
        return

    try:
        _sfn_client().redrive_execution(executionArn=arn)
    except ClientError as exc:
        code = _client_error_code(exc)
        if code in _NOT_REDRIVABLE_CODES:
            # Definitive: already running / past the step / gone. Leave a
            # durable trace instead of a silent drop, then ack.
            logger.warning(
                "Auto-redrive not possible; routing to human review",
                extra={"execution_id": execution_id, "error_code": code},
            )
            metrics.add_metric(name="StepDlqRedriveNotRedrivable", unit=MetricUnit.Count, value=1)
            _mark_human_review(tenant_id, execution_id, body)
            return
        # Transient (ThrottlingException, ExecutionLimitExceeded, AccessDenied,
        # ServiceUnavailable...): redeliver, never ack.
        logger.warning(
            "Auto-redrive hit a transient SFN error; redelivering",
            extra={"execution_id": execution_id, "error_code": code},
        )
        raise
    logger.info(
        "Auto-redrove throttled/transient execution",
        extra={
            "execution_id": execution_id,
            "pipeline_id": pipeline_id,
            "redrive_count": redrive_count + 1,
        },
    )
    metrics.add_metric(name="StepDlqAutoRedriven", unit=MetricUnit.Count, value=1)
    _emit_pipeline_redrive_metric(pipeline_id)
    # Ack. A fresh failure dead-letters new messages; they read the execution's
    # now-higher redriveCount, so the cap holds across messages.


def _mark_human_review(tenant_id: str, execution_id: str, body: dict[str, Any]) -> None:
    """Stamp a ``dead_letter`` marker on the failed step row (human-review store).

    Durable + per-pipeline-queryable (the executions table), so the human-review
    view is a query, not a queue scan. Raises on write failure: this
    marker is the ONLY durable trace of a dead-lettered step, so a failed write
    must redeliver the message rather than lose it.
    """
    if not execution_id or not body.get("step_name"):
        logger.error(
            "Cannot mark step for human review: message lacks execution_id/step_name",
            extra={"execution_id": execution_id, "has_step_name": bool(body.get("step_name"))},
        )
        metrics.add_metric(name="StepDlqRedriveDropped", unit=MetricUnit.Count, value=1)
        return
    from infra.repositories import ExecutionRepository

    ExecutionRepository(EXECUTIONS_TABLE).set_step_dead_letter(
        tenant_id,
        execution_id,
        body["step_name"],
        int(body.get("attempt", 0) or 0),
        dead_letter={
            "error_class": body.get("error_class", ""),
            "error_type": body.get("error_type", ""),
            "disposition": Disposition.HUMAN_REVIEW.value,
            "dead_lettered_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "error_json_uri": body.get("error_json_uri", ""),
        },
    )
    metrics.add_metric(name="StepDlqHumanReview", unit=MetricUnit.Count, value=1)


@metrics.log_metrics(capture_cold_start_metric=False)
@tracer.capture_lambda_handler
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001
    """SQS batch entry point with partial-batch failure reporting."""
    records = event.get("Records", []) or []
    failures: list[dict[str, str]] = []
    for record in records:
        try:
            _process_record(record)
        except _WaitForCooldown:
            failures.append({"itemIdentifier": record.get("messageId", "")})
        except Exception:  # noqa: BLE001 — redeliver on any unexpected error
            logger.exception(
                "step-DLQ record failed; will redeliver",
                extra={"message_id": record.get("messageId")},
            )
            failures.append({"itemIdentifier": record.get("messageId", "")})
    return {"batchItemFailures": failures}
