"""Health and DLQ summary routes.

Both read only what the connector has: queue attributes only for a provisioned queue,
and — for a connector that declares ``sources`` — its watched sources' state rows
(:func:`domain.sources.source_health`), which are the only record of whether a polling
worker runs and what its store answers. ``last24hFailed`` is the worker's failure metric
summed over 24 h (:func:`metrics_gateway.failure_metrics_for`).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import boto3
from aws_lambda_powertools.metrics import MetricUnit
from domain.breaker_state import breaker_view
from domain.naming import ConnectorResourceNames
from domain.sources import source_health
from domain.webhook_lifecycle import HOOKS_DLQ_URL_FIELD
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError
from shared_utilities.health import (
    LIFECYCLE_HEALTH_APPLIES,
    HealthBand,
    HealthIssue,
    HealthSignals,
    compute_health,
    resolve_lifecycle,
    worst_band,
)

from handler import (
    app,
    declaration_for,
    logger,
    metrics,
    repository,
    tracer,
)
from metrics_gateway import MetricsGateway, failure_metrics_for
from models import DlqSummary

_metrics_gateway = MetricsGateway()

#: ``kind`` of a ``queues`` entry: the dead-letter queue behind the webhook ingress queue
#: of a webhook-mode connector, and the one behind a declared worker function's queue.
QUEUE_KIND_HOOKS_DLQ = "hooks_dlq"
QUEUE_KIND_FUNCTION_DLQ = "function_dlq"
#: The issue type a non-empty queue in ``queues`` raises.
QUEUE_BACKLOG_ISSUE = "queue_dlq_backlog"
_QUEUE_KIND_LABELS = {
    QUEUE_KIND_HOOKS_DLQ: "webhook dead-letter queue",
    QUEUE_KIND_FUNCTION_DLQ: "worker function dead-letter queue",
}


def _seconds_since(iso_timestamp: str | None) -> float | None:
    """Seconds elapsed since an ISO-8601 timestamp, or None if absent/unparseable."""
    if not iso_timestamp:
        return None
    try:
        parsed = datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return max(0.0, (datetime.now(UTC) - parsed).total_seconds())
    except (ValueError, TypeError):
        return None


@app.get("/connectors/<connector_id>/health")
@tracer.capture_method
def get_connector_health(connector_id: str):
    """Get connector health metrics."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetConnectorHealth", unit=MetricUnit.Count, value=1)

    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")

    # Live realtime-origin signals. oldestMessageAge is now populated (BUG-7a) and the
    # realtime Human Review backlog is included (BUG-7b) — both previously omitted.
    sqs_metrics = _get_sqs_health_metrics(item)
    hr_backlog = repository.get_human_review_count(tenant_id, connector_id)
    error_rate = _metrics_gateway.get_realtime_error_rate(connector_id)
    last_ingest = item.get("last_successful_ingest")
    last_check = item.get("health_check", {}).get("last_check")

    # A connector that watches sources is scored by its sources' state rows: its worker
    # answers failures as results, so none of the queue or Lambda signals above move.
    reported = True
    extra_issues: tuple[HealthIssue, ...] = ()
    if declaration_for(item).supports("sources"):
        sources = source_health(
            repository.list_sources(tenant_id, connector_id), now=datetime.now(UTC)
        )
        reported = sources.reported
        extra_issues = sources.issues
        last_check = sources.last_observed_at or last_check

    # Scored by the canonical vocabulary (shared_utilities.health), not a connector-local
    # copy. The local enum this replaces had three bands and no ``unknown``, and ranked
    # them 0-2 against the contract's 0-3 — so a connector could never report "we have no
    # evidence", and its ranks could not be compared with any other surface's.
    lifecycle = resolve_lifecycle(item.get("status"))
    signals = HealthSignals(
        reported=reported,
        queue_depth=sqs_metrics["messagesVisible"],
        oldest_message_age_seconds=sqs_metrics["oldestMessageAge"],
        dlq_depth=sqs_metrics["dlqMessagesVisible"],
        backlog=hr_backlog,
        error_rate=error_rate,
        seconds_since_last_success=_seconds_since(last_ingest),
        # Written by the scheduled liveness probe: a broken delivery config flags
        # degraded even while the bucket is quiet (config failure, not mere event silence).
        config_verification_failed=bool(item.get("config_verification_failed")),
        lifecycle=lifecycle,
        extra_issues=extra_issues,
    )
    result = compute_health(signals)
    band = result.band
    issues = [issue.to_dict() for issue in result.issues]

    # A message on a declared dead-letter queue (the webhook queue's, or a worker
    # function's) is stuck work, whatever the type. Not scored while the lifecycle says
    # health does not apply (paused), like every other queue signal.
    queues = _queue_list(item)
    if LIFECYCLE_HEALTH_APPLIES[lifecycle]:
        queue_issues = _queue_issues(queues)
        if queue_issues:
            band = worst_band([band, *(i.band for i in queue_issues)])
            issues.extend(i.to_dict() for i in queue_issues)

    # An explicit error status on the connector record (alarm/manual override) is at least
    # an error band. Applied AFTER compute_health rather than as an extra issue: a paused
    # connector suppresses its computed band by design, and an operator-visible error must
    # not be suppressed along with it.
    if item.get("status") == "error":
        band = worst_band([band, HealthBand.ERROR])
        issues.append(
            HealthIssue(
                type="connector_error",
                message=item.get("status_message", "Connector in error state"),
                band=HealthBand.ERROR,
            ).to_dict()
        )

    # An integration the settings name needs a new sign-in: the connector cannot keep
    # authenticating, whatever its queues say. Applied after compute_health, like the
    # error status above, so an unreported connector does not hide it as "unknown".
    authorization = item.get("authorization") or {}
    if authorization.get("state") == "lost":
        band = worst_band([band, HealthBand.ERROR])
        issues.append(
            HealthIssue(
                type="integration_authorization_lost",
                message="An integration this connector uses needs a new sign-in: reconnect it",
                band=HealthBand.ERROR,
                since=authorization.get("at"),
            ).to_dict()
        )

    # Asset Service circuit-breaker state — for the Debug Console header + gating.
    breaker = breaker_view(repository.get_breaker_state(tenant_id, connector_id), time.time())

    return json_response(
        {
            "connectorId": connector_id,
            # ``band`` is the canonical field name; ``lifecycle`` is the orthogonal
            # "is this supposed to be running" axis the contract keeps separate, so a
            # paused connector reads as paused rather than as a fabricated band.
            "band": band.value,
            "lifecycle": lifecycle.value,
            "connectorStatus": item.get("status", "active"),
            "metrics": {
                **sqs_metrics,
                "humanReviewPending": hr_backlog,
                "realtimeErrorRate": round(error_rate, 4),
            },
            "issues": issues,
            #: Declared dead-letter queues beyond Tier 1/2: ``queueName``, ``kind``
            #: (``hooks_dlq`` | ``function_dlq``) and ``depth`` (``null`` when unreadable).
            "queues": queues,
            "breaker": {
                "state": breaker.state,
                "waiting": breaker.waiting,
                "replayAllowed": breaker.replay_allowed,
                "label": breaker.label,
            },
            "lastHealthCheck": last_check,
            "lastSuccessfulIngest": last_ingest,
        }
    )


def _declared_dlq_urls(item: dict) -> list[tuple[str, str]]:
    """``(kind, url)`` of each dead-letter queue the record declares beyond Tier 1/2.

    The hooks dead-letter queue is the recorded ``hooks_dlq_url``. A declared function's
    is found among the recorded ``worker_function_queue_urls`` by the name
    :meth:`ConnectorResourceNames.worker_function_dlq` gives it. Nothing here depends on
    the connector's type: only on what its record and its declaration hold.
    """
    found: list[tuple[str, str]] = []
    hooks_url = item.get(HOOKS_DLQ_URL_FIELD)
    if hooks_url:
        found.append((QUEUE_KIND_HOOKS_DLQ, str(hooks_url)))
    recorded = [u for u in str(item.get("worker_function_queue_urls") or "").split(",") if u]
    if not recorded:
        return found
    try:
        functions = declaration_for(item).functions
        names = ConnectorResourceNames.from_env()
    except Exception as e:  # noqa: BLE001 — an unresolved declaration must not fail health
        logger.warning(
            "Function dead-letter queues not resolved",
            extra={"connector_id": item.get("connector_id"), "error": str(e)},
        )
        return found
    by_name = {url.rsplit("/", 1)[-1]: url for url in recorded}
    for function in functions:
        url = by_name.get(names.worker_function_dlq(str(item["connector_id"]), function.name))
        if url:
            found.append((QUEUE_KIND_FUNCTION_DLQ, url))
    return found


def _queue_list(item: dict) -> list[dict]:
    """The ``queues`` list: each declared dead-letter queue's name, kind and depth.

    ``depth`` is ``None`` for a queue that could not be read (it is not scored: no
    reading is not an empty queue, and not a failure of the connector either).
    """
    urls = _declared_dlq_urls(item)
    if not urls:
        return []
    sqs_client = boto3.client("sqs")
    queues: list[dict] = []
    for kind, url in urls:
        depth: int | None
        try:
            attrs = sqs_client.get_queue_attributes(
                QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages"]
            )["Attributes"]
            depth = int(attrs.get("ApproximateNumberOfMessages", 0))
        except Exception as e:  # noqa: BLE001 — one unreadable queue must not fail health
            logger.warning(
                "Failed to read a dead-letter queue", extra={"kind": kind, "error": str(e)}
            )
            depth = None
        queues.append({"queueName": url.rsplit("/", 1)[-1], "kind": kind, "depth": depth})
    return queues


def _queue_issues(queues: list[dict]) -> list[HealthIssue]:
    return [
        HealthIssue(
            type=QUEUE_BACKLOG_ISSUE,
            message=(
                f"{q['depth']} message(s) in the {_QUEUE_KIND_LABELS[q['kind']]} {q['queueName']}"
            ),
            band=HealthBand.DEGRADED,
        )
        for q in queues
        if q["depth"]
    ]


def _get_sqs_health_metrics(item: dict) -> dict[str, int]:
    """Fetch live SQS signals: ingestion depth/in-flight/oldest-age + Tier-1 DLQ depth.

    ``oldestMessageAge`` is requested for the ingestion queue (BUG-7a) — it was previously
    never queried, so health always read it as 0.
    """
    result: dict[str, int] = {
        "messagesVisible": 0,
        "messagesInFlight": 0,
        "dlqMessagesVisible": 0,
        "oldestMessageAge": 0,
    }
    sqs_client = boto3.client("sqs")

    ingestion_url = item.get("sqs_queue_url")
    if ingestion_url:
        try:
            attrs = sqs_client.get_queue_attributes(
                QueueUrl=ingestion_url,
                AttributeNames=[
                    "ApproximateNumberOfMessages",
                    "ApproximateNumberOfMessagesNotVisible",
                    "ApproximateAgeOfOldestMessage",
                ],
            )["Attributes"]
            result["messagesVisible"] = int(attrs.get("ApproximateNumberOfMessages", 0))
            result["messagesInFlight"] = int(attrs.get("ApproximateNumberOfMessagesNotVisible", 0))
            result["oldestMessageAge"] = int(attrs.get("ApproximateAgeOfOldestMessage", 0))
        except Exception as e:
            logger.warning("Failed to get ingestion SQS metrics", extra={"error": str(e)})

    dlq_url = item.get("dlq_tier1_url")
    if dlq_url:
        try:
            attrs = sqs_client.get_queue_attributes(
                QueueUrl=dlq_url,
                AttributeNames=["ApproximateNumberOfMessages"],
            )["Attributes"]
            result["dlqMessagesVisible"] = int(attrs.get("ApproximateNumberOfMessages", 0))
        except Exception as e:
            logger.warning("Failed to get DLQ SQS metrics", extra={"error": str(e)})

    return result


@app.get("/connectors/<connector_id>/dlq/summary")
@tracer.capture_method
def get_dlq_summary(connector_id: str):
    """Get DLQ depth and health status for a connector."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    item = repository.get_connector(connector_id, tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")

    hr_count = repository.get_human_review_count(tenant_id, connector_id)

    # Fetch actual SQS DLQ depths
    sqs_dlq_depth = 0
    lambda_dlq_depth = 0
    sqs_client = boto3.client("sqs")

    for queue_key, is_lambda_dlq in [("dlq_tier1_url", False), ("dlq_tier2_url", True)]:
        url = item.get(queue_key)
        if not url:
            continue
        try:
            attrs = sqs_client.get_queue_attributes(
                QueueUrl=url,
                AttributeNames=["ApproximateNumberOfMessages"],
            )["Attributes"]
            depth = int(attrs.get("ApproximateNumberOfMessages", 0))
            if is_lambda_dlq:
                lambda_dlq_depth = depth
            else:
                sqs_dlq_depth = depth
        except Exception:
            pass

    # Scored by the canonical vocabulary. The rule this replaces called any dead-letter
    # backlog over ten messages ``red`` and one-to-ten ``yellow`` — an invented severity
    # step with nothing behind it. A message on a dead-letter queue is stuck whether there
    # is one or fifty, so it is ``degraded``; escalating on count would say the eleventh
    # failure is categorically worse than the tenth.
    result = compute_health(
        HealthSignals(
            dlq_depth=sqs_dlq_depth + lambda_dlq_depth,
            backlog=hr_count,
            lifecycle=resolve_lifecycle(item.get("status")),
        )
    )

    return json_response(
        data=DlqSummary(
            sqsDlqDepth=sqs_dlq_depth,
            lambdaDlqDepth=lambda_dlq_depth,
            humanReviewPending=hr_count,
            last24hFailed=_metrics_gateway.get_failure_count(
                connector_id, failure_metrics_for(declaration_for(item).capabilities)
            ),
            band=result.band.value,
        ).model_dump(mode="json", by_alias=True)
    )
