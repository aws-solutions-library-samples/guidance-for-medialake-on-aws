"""DLQ escalator — records every dead-lettered message before it can expire.

This is the consumer that all 27 dead-letter queues in the platform did not have.
Without it, a message that exhausted its retries sat in a queue for 14 days and
then expired: no record it had existed, no payload to recover, no way for anyone to
learn that a unit of a customer's work had been dropped. The queue depth alarm
added earlier tells an operator *that* something is stuck; this tells them *what*,
and keeps it after SQS has forgotten.

Escalation on first arrival, not on a schedule
----------------------------------------------
The message is copied to DynamoDB the moment it lands, and there is no retry loop
here. That is a deliberate reversal of the two schedule-driven redrive workers this
replaces, and the reason is that retrying is SQS's job and it has already been
done: a message only reaches a dead-letter queue *because* ``maxReceiveCount``
deliveries have failed. A second retry loop in a Lambda re-litigates a decision
the queue already made, needs its own attempt bookkeeping in message attributes,
and — as the connectors implementation demonstrated — can be broken for its entire
life without anyone noticing, because a scheduled function that does nothing looks
exactly like a scheduled function with nothing to do.

Retry becomes an operator action with a payload in front of them, which is the
only point at which anyone can tell whether retrying will help.

What makes this idempotent
--------------------------
Escalation writes on a deterministic key derived from the failure, so the same
failure arriving twice converges onto one row with an incremented attempt count
rather than producing a second row. That matters because this function's own
failures are retried by SQS: if the batch partially fails, the successful records
are delivered again, and a non-idempotent write would double-count the backlog
every time the escalator itself had a bad minute.

Partial batch failure reporting is on, so one poisonous record does not force
redelivery of the nine that succeeded — those nine would be re-escalated (harmless,
by the paragraph above) but the poisonous one would block the queue behind it.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.escalation import extract_failure, is_own_escalation_event, parse_body
from domain.tenant_attribution import extract_tenant_id
from infra.dlq_events_repository import DlqEventsRepository
from infra.queue_metadata import QueueMetadata, QueueMetadataResolver

from shared_utilities import background_middleware
from shared_utilities.dlq_events import (
    PLATFORM_SCOPE,
    build_dlq_event_item,
)
from shared_utilities.dlq_events import event_id as stored_event_id
from shared_utilities.error_taxonomy import classify
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


@dataclass
class DlqEventEscalated:
    """A dead-lettered message was recorded in the failed-message store.

    Deliberately carries no payload. The detail names the failure so a subscriber
    can react, and anything that wants the message itself reads the store, where
    access is scope-gated. An EventBridge event is a wide fan-out surface and
    customer event bodies do not belong on one.

    Mirrors ``PlatformObservability.EVENT_TYPE_DLQ_ESCALATED``; the CDK constants
    package is not importable from a Lambda.
    """

    event_id: str
    tenant_id: str
    domain: str
    queue_name: str
    error_code: str
    retryability: str
    severity: str
    #: ``transport`` (EventBridge could not deliver to the target) or
    #: ``processing`` (the consumer could not apply it).
    failure_path: str = "processing"
    #: Always 0 on a published event: an escalation of an escalation is never
    #: announced (see ``is_own_escalation_event``). Carried so a consumer or a later
    #: guard can recognise one that slipped through any other way.
    escalation_depth: int = 0
    source: str = "media-lake.platform"
    detail_type: str = "DlqEventEscalated"


#: Emitted when a message carried no resolvable tenant and had to be filed under
#: the platform partition. This metric is the point of the whole tenant-stamping
#: convention: without it, the size of the attribution gap would be unknowable, and
#: an unknowable gap is always assumed to be small.
_METRIC_UNATTRIBUTED = "DlqEventUnattributed"
_METRIC_ESCALATED = "DlqEventEscalated"
#: Dimensioned twin of ``_METRIC_ESCALATED`` (Domain, Queue, FailurePath).
_METRIC_ESCALATED_BY_QUEUE = "DlqEventEscalatedByQueue"
_METRIC_TRUNCATED = "DlqEventPayloadTruncated"
#: Namespace for the raw-EMF per-queue series (matches the function's Powertools namespace).
_NAMESPACE = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")

_repository: DlqEventsRepository | None = None
_queue_metadata: QueueMetadataResolver | None = None


def _repo() -> DlqEventsRepository:
    """Lazily built so import succeeds without the environment configured."""
    global _repository
    if _repository is None:
        _repository = DlqEventsRepository(os.environ["DLQ_EVENTS_TABLE"])
    return _repository


def _metadata() -> QueueMetadataResolver:
    global _queue_metadata
    if _queue_metadata is None:
        _queue_metadata = QueueMetadataResolver()
    return _queue_metadata


def record_handler(record: SQSRecord) -> None:
    """Escalate one dead-lettered message into the failed-message store.

    Raises only when the DynamoDB write fails. Everything else degrades: an
    unparseable body, a missing error code, an untagged queue and an unresolvable
    replay target all still produce a stored record, because the failures hardest
    to understand are the ones most worth keeping. The write is the single step
    where failing loudly is correct — a swallowed write is a message we told SQS we
    had saved and did not.
    """
    queue_arn = _event_source_arn(record)
    queue = _metadata().resolve(queue_arn)
    raw_body = record.body

    failure = extract_failure(
        raw_body=raw_body,
        message_attributes=_raw_message_attributes(record),
    )
    # Parsed independently of ``failure``: ``extract_failure`` returns the *stored*
    # payload, which may be truncated and therefore no longer valid JSON, while
    # attribution has to read the whole body.
    tenant_id = extract_tenant_id(
        message_attributes=failure.message_attributes,
        body=parse_body(raw_body),
    )
    classification = classify(failure.error_code)

    item = build_dlq_event_item(
        tenant_id=tenant_id,
        domain=queue.domain,
        dedupe_key=failure.dedupe_key,
        failure_class=classification.failure_class.value,
        error_code=classification.code,
        retryability=classification.retryability.value,
        severity=classification.severity.value,
        queue_name=queue.queue_name,
        source_dlq_arn=queue_arn,
        replay_target_url=queue.replay_target_url,
        original_message=failure.payload,
        message_attributes=failure.message_attributes,
        taxonomy_version=classification.taxonomy_version,
    )
    # Recorded on the item rather than only logged: the inbox must be able to refuse
    # replay for a payload it knows is incomplete, and it only sees the item.
    item["payload_truncated"] = failure.payload_truncated
    item["dlq_kind"] = queue.dlq_kind
    # Transport vs processing. With the Durable Event Handoff, one DLQ serves both the EventBridge rule target and the
    # consumer's redrive, so the record must say which path it came down: a
    # transport failure never reached the consumer and is always safe to replay;
    # a processing failure was attempted and needs the handler/data looked at.
    item["failure_path"] = "transport" if failure.transport else "processing"
    if failure.rule_arn:
        item["rule_arn"] = failure.rule_arn
    if failure.target_arn:
        item["target_arn"] = failure.target_arn
    # FIFO: redrive keeps the message's group, so the DLQ record carries it. Kept so
    # a replay rejoins its group instead of being refused by SQS.
    group_id = (record.raw_event.get("attributes") or {}).get("MessageGroupId")
    if group_id:
        item["message_group_id"] = str(group_id)

    _repo().upsert(item)

    metrics.add_metric(name=_METRIC_ESCALATED, unit=MetricUnit.Count, value=1)
    # The same count, dimensioned, so an alarm can watch ONE consumer's queue
    # Emitted as RAW EMF, not through Powertools: ``single_metric`` appends a
    # ``service`` dimension from POWERTOOLS_SERVICE_NAME that no option
    # suppresses, and CloudWatch matches an alarm to a metric by its EXACT
    # dimension set, so a series published as (Domain, Queue, service) never
    # reaches the ManagedQueue alarm declared on (Domain, Queue). Two sets on
    # purpose: (Domain, Queue) for the alarm, plus FailurePath for dashboards.
    _emit_escalated_by_queue(
        domain=queue.domain or "unknown",
        queue_name=queue.queue_name or "unknown",
        failure_path=item["failure_path"],
    )
    if tenant_id is None:
        metrics.add_metric(name=_METRIC_UNATTRIBUTED, unit=MetricUnit.Count, value=1)
    if failure.payload_truncated:
        metrics.add_metric(name=_METRIC_TRUNCATED, unit=MetricUnit.Count, value=1)

    event_id = stored_event_id(item["PK"], item["SK"])
    logger.info(
        "Escalated dead-lettered message",
        extra={
            "event_id": event_id,
            "domain": queue.domain,
            "queue_name": queue.queue_name,
            "error_code": classification.code,
            "retryability": classification.retryability.value,
            "tenant_attributed": tenant_id is not None,
            "payload_truncated": failure.payload_truncated,
            "failure_path": item["failure_path"],
        },
    )
    if is_own_escalation_event(parse_body(raw_body)):
        # Stored above, never announced: announcing the failure of an announcement
        # re-enters the queue that failed it and loops without end.
        logger.warning(
            "Not announcing the failure of a DLQ notification event",
            extra={"event_id": event_id, "queue_name": queue.queue_name},
        )
        return
    _announce(
        event_id=event_id,
        tenant_id=tenant_id,
        queue=queue,
        classification=classification,
        failure_path=item["failure_path"],
    )


def _emit_escalated_by_queue(*, domain: str, queue_name: str, failure_path: str) -> None:
    """One EMF document, two dimension sets, exactly as declared — see the call site."""
    try:
        document = {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": _NAMESPACE,
                        "Dimensions": [["Domain", "Queue"], ["Domain", "Queue", "FailurePath"]],
                        "Metrics": [{"Name": _METRIC_ESCALATED_BY_QUEUE, "Unit": "Count"}],
                    }
                ],
            },
            "Domain": domain,
            "Queue": queue_name,
            "FailurePath": failure_path,
            _METRIC_ESCALATED_BY_QUEUE: 1,
        }
        sys.stdout.write(json.dumps(document, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except Exception:  # pragma: no cover - a metric must never break escalation
        logger.debug("Could not emit %s", _METRIC_ESCALATED_BY_QUEUE, exc_info=True)


def _announce(
    *,
    event_id: str,
    tenant_id: str | None,
    queue: QueueMetadata,
    classification: Any,
    failure_path: str = "processing",
) -> None:
    """Publish ``DlqEventEscalated``.

    ``publish_event`` suppresses its own failures and returns ``None``, which is the
    behaviour wanted here: the item is already durably stored by the time this runs,
    so raising would make SQS redeliver a message we successfully saved. The only
    effect would be an inflated attempt count on an item that is fine — the
    notification is strictly less important than the record.

    **An unattributed message escalates under the platform scope, not under an empty
    string.** This event is published to the platform bus, where the audit worker
    consumes every ``media-lake.*`` event and fail-closes on one it cannot attribute to
    a tenant. An empty ``tenant_id`` therefore made this event fail audit — which
    dead-lettered it, which escalated *that*, which published another unattributed
    escalation. A closed amplifying loop, and self-sustaining: once any tenant-less
    message dead-lettered anywhere, the escalator fed itself forever. It was found on a
    live deployment by the audit ingest queue's in-flight count climbing while every
    producer looked correct.

    ``PLATFORM_SCOPE`` is the same sentinel the store partitions these items under, so
    the event and the record now agree on what an unattributed failure is called. That
    agreement is the fix — an empty string was never a tenant, it was a missing value
    wearing a tenant's clothes.
    """
    publish_event(
        DlqEventEscalated(
            event_id=event_id,
            tenant_id=tenant_id or PLATFORM_SCOPE,
            domain=queue.domain,
            queue_name=queue.queue_name,
            error_code=classification.code,
            retryability=classification.retryability.value,
            severity=classification.severity.value,
            failure_path=failure_path,
        )
    )


def _event_source_arn(record: SQSRecord) -> str:
    """The dead-letter queue's ARN.

    Guarded rather than read directly: a record without ``eventSourceARN`` must
    degrade to an unknown-domain escalation, not raise a ``KeyError`` that drops the
    message the function exists to preserve.
    """
    try:
        return record.event_source_arn or ""
    except (KeyError, AttributeError):
        return ""


def _raw_message_attributes(record: SQSRecord) -> dict[str, Any]:
    """The record's message attributes in their raw wire shape.

    ``dict()`` on the Powertools wrapper yields the underlying ``stringValue``
    mappings rather than wrapper objects, which is what
    ``flatten_message_attributes`` expects.
    """
    try:
        attributes = record.message_attributes
    except (KeyError, AttributeError):
        return {}
    return dict(attributes) if attributes else {}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda entry point. SQS batch, partial failure reporting."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
