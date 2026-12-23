"""Storage root projection — connector lifecycle events → assets-owned roots.

EventBridge (``media-lake.connectors``, the five lifecycle detail types) → SQS → this
worker. Each event carries the connector's whole state and its ``config_rev``
(``contracts/events/connector-*.schema.json``); :func:`domain.storage_roots.project`
decides what changes and the repository write is conditioned on the revision, so
duplicates and out-of-order deliveries are harmless.

A malformed event is logged and acknowledged: retrying it cannot fix it, and a poison
message would otherwise hold up the queue. A storage failure is reported as a batch item
failure so SQS redelivers only that record.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.storage_roots import RootEventRejected
from infra.root_projection import apply_lifecycle
from infra.storage_root_repository import StorageRootRepository

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_repository = StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _metric(name: str) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=1)


@tracer.capture_method
def apply_event(detail_type: str, detail: dict[str, Any]) -> list[str]:
    """Apply one lifecycle event; returns one outcome per root it describes (see
    ``Projection.outcome``), or ``["no_storage"]`` when it describes none."""
    outcomes: list[str] = []
    for applied in apply_lifecycle(_repository, detail_type, detail):
        root_id = applied.root.root_id if applied.root else detail.get("connector_id")
        if applied.locator_kept:
            # The connectors domain refuses storage changes; reaching here means a bug there.
            logger.error(
                "Connector event tried to change a root's immutable storage; kept the original",
                extra={"root_id": root_id, "config_rev": detail.get("config_rev")},
            )
            _metric("RootLocatorChangeRefused")
        if applied.written and applied.root is not None:
            logger.info(
                "Storage root projected",
                extra={
                    "root_id": applied.root.root_id,
                    "tenant_id": applied.root.tenant_id,
                    "config_rev": applied.root.config_rev,
                    "ingest_state": applied.root.ingest_state.value,
                    "outcome": applied.outcome,
                },
            )
        outcomes.append(applied.outcome)
    return outcomes or ["no_storage"]


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            body = json.loads(record.get("body") or "{}")
        except ValueError:
            logger.error("Unparseable root projection message", extra={"message_id": message_id})
            _metric("RootEventRejected")
            continue
        detail_type = str(body.get("detail-type") or "")
        try:
            outcomes = apply_event(detail_type, body.get("detail") or {})
        except RootEventRejected as exc:
            logger.error(
                "Connector event rejected by the root projection",
                extra={"message_id": message_id, "detail_type": detail_type, "reason": str(exc)},
            )
            _metric("RootEventRejected")
            continue
        except Exception:
            logger.exception("Root projection failed", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
            continue
        for outcome in outcomes:
            _metric(f"RootProjection_{outcome}")
    return {"batchItemFailures": failures}
