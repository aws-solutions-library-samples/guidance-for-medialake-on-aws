"""Saved-match consumer — what Search reports about a collection rule becomes item inclusions.

    Search ──SavedMatchHit / Miss / BackfillCompleted──► EventBridge ──► SQS ──► this worker
    this worker / the API ──CollectionRuleJob (sweep, delete)──────────► the same queue

The rules are in :mod:`domain.rules_consumer`: hits and misses are applied last-writer-wins on
``docSeq`` and fenced by the rule's ``rule_version``; a completed backfill makes the rule ``ready``
and sweeps the inclusions of older versions; a rule delete releases the items (``keep`` or
``remove``). Sweeps and deletes are checkpointed on the rule row and queue their own continuation
when the invocation runs out of time.

Failures follow the partial-batch contract. A record that fails (a table error, a row that kept
changing, a completion that arrived before its registration was saved, a malformed event) is
reported in ``batchItemFailures``, redelivered, then dead-lettered where the alarm makes it
visible. A malformed event is reported rather than dropped: acknowledging it would lose it.

Metrics (namespace and service set by the stack): ``RuleHits``, ``RuleMisses``,
``BackfillsCompleted``, ``SweepRemoved``, ``RuleDriftCount`` (what the last backfill reported minus
the rule inclusions found, absolute), ``RulesDeleted``, ``RuleEventsIgnored`` (stale, unknown rule
or deleting rule) and ``SavedMatchEventFailed``.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.rules_consumer import InvalidEvent, RetryLater, SavedMatchConsumer

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Time kept back from the Lambda's limit to save a checkpoint and report the batch.
DEADLINE_MARGIN_SECONDS = 30.0

_cache: dict[str, Any] = {}


class _PowertoolsMetrics:
    def count(self, name: str, value: int = 1) -> None:
        metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


def _dynamodb() -> Any:
    if "dynamodb" not in _cache:
        import boto3

        _cache["dynamodb"] = boto3.resource("dynamodb")
    return _cache["dynamodb"]


def _size_watch() -> Any:
    """The large-collection watch, one per warm container. ``None`` when no index is set."""
    if "size_watch" not in _cache:
        if not os.environ.get("OPENSEARCH_COLLECTION_INDEX"):
            return None
        from domain.size_watch import LargeCollectionWatch
        from infra.counts import CountsProvider
        from infra.metrics import record
        from opensearch_client import get_client

        counts = CountsProvider(
            get_client(),
            os.environ["OPENSEARCH_COLLECTION_INDEX"],
            os.environ["OPENSEARCH_COLLECTION_ITEMS_INDEX"],
        )

        class _Items:
            def item_count(self, tenant: str, collection_id: str) -> int:
                return counts.item_count(tenant, collection_id)

        _cache["size_watch"] = LargeCollectionWatch(_Items(), record)
    return _cache["size_watch"]


def build_consumer(
    tenant_id: str, queue_arn: str | None, deadline: float | None
) -> SavedMatchConsumer:
    """The consumer of one tenant. Replaced in tests."""
    from infra.aux_repositories import RuleRepository
    from infra.item_repository import ItemRepository
    from infra.rule_job_queue import SqsJobQueue, queue_url_from_arn

    table = os.environ["COLLECTIONS_TABLE_NAME"]
    resource = _dynamodb()
    queue = SqsJobQueue(
        queue_url_from_arn(queue_arn) if queue_arn else None,
    )
    return SavedMatchConsumer(
        tenant_id,
        RuleRepository(table, tenant_id, dynamodb=resource),
        ItemRepository(table, tenant_id, dynamodb=resource),
        queue,
        metrics=_PowertoolsMetrics(),
        deadline=deadline,
        size_watch=_size_watch(),
    )


#: ``(tenant_id, queue_arn, deadline) -> SavedMatchConsumer``.
consumer_factory: Callable[[str, str | None, float | None], SavedMatchConsumer] = build_consumer


def parse_record(record: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """``(tenant_id, detail_type, detail)`` of an SQS record holding an EventBridge envelope.

    Raises :class:`InvalidEvent` when the body is not one (retrying cannot fix it).
    """
    try:
        envelope = json.loads(record["body"])
        detail_type = envelope["detail-type"]
        detail = envelope["detail"]
    except (KeyError, TypeError, ValueError) as error:
        raise InvalidEvent(f"not an event envelope: {error!r}") from error
    if not isinstance(detail_type, str) or not isinstance(detail, dict):
        raise InvalidEvent("detail-type must be a string and detail an object")
    tenant_id = detail.get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id:
        raise InvalidEvent("detail.tenant_id must be a non-empty string")
    return tenant_id, detail_type, detail


@logger.inject_lambda_context
@tracer.capture_lambda_handler(capture_response=False)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Apply each record. Returns ``batchItemFailures``."""
    failures: list[dict[str, str]] = []
    remaining_ms = getattr(context, "get_remaining_time_in_millis", None)
    deadline = (
        time.monotonic() + max(remaining_ms() / 1000.0 - DEADLINE_MARGIN_SECONDS, 1.0)
        if callable(remaining_ms)
        else None
    )
    consumers: dict[str, SavedMatchConsumer] = {}
    for record in event.get("Records", []):
        message_id = record.get("messageId")
        try:
            tenant_id, detail_type, detail = parse_record(record)
            if tenant_id not in consumers:
                consumers[tenant_id] = consumer_factory(
                    tenant_id, record.get("eventSourceARN"), deadline
                )
            consumers[tenant_id].handle(detail_type, detail)
        except RetryLater as reason:
            logger.info(
                "Not applicable yet; retrying", extra={"message_id": message_id, "why": str(reason)}
            )
            _fail(failures, message_id)
        except InvalidEvent:
            logger.exception("Unprocessable event", extra={"message_id": message_id})
            _fail(failures, message_id)
        except Exception:  # noqa: BLE001 - the record retries, then waits in the DLQ
            logger.exception("Event failed", extra={"message_id": message_id})
            _fail(failures, message_id)
    if failures:
        metrics.add_metric(name="SavedMatchEventFailed", unit=MetricUnit.Count, value=len(failures))
    return {"batchItemFailures": failures}


def _fail(failures: list[dict[str, str]], message_id: str | None) -> None:
    if message_id:
        failures.append({"itemIdentifier": message_id})
