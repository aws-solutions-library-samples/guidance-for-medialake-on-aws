"""Review Decision Worker — publishes the lane versions an approved review reviewed.

``ReviewDecisionSubmitted`` (``media-lake.reviews``) → SQS → this worker. When the
review's resulting ``status`` is ``approved`` it reads the review's pins from the Reviews table and promotes every
lane still held for that review (:func:`domain.review_promote.promote_held_lanes`).
Any other decision changes nothing: a rejected review keeps its hold, so the lane cannot be
published around the reviewer.

The event is a trigger, never the source of truth: the decision is re-read from the review
item, so a replayed or forged message cannot promote a lane its review did not approve.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.review_promote import promote_held_lanes
from infra.lane_repository import (
    LaneRepository,
    LaneTransactionTooLarge,
    NotPending,
    PendingConflict,
)
from infra.repositories import AssetRepository
from infra.review_reader import ReviewReader

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
# No split-commit finisher: promote never takes the split path (only write_range does).
_lanes = LaneRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_reviews = ReviewReader()


def _process(detail: dict[str, Any]) -> int:
    tenant_id = str(detail.get("tenant_id") or detail.get("tenantId") or "")
    review_id = str(detail.get("review_id") or detail.get("reviewId") or "")
    if not tenant_id or not review_id:
        logger.warning("Decision event without tenant_id or review_id", extra={"detail": detail})
        return 0
    # ``decision`` is the reviewer's verb (``approve``); ``status`` is what the review
    # became. Only an approved REVIEW publishes, and the review table decides that below.
    if str(detail.get("status") or "") != "approved":
        return 0
    pin = _reviews.get(tenant_id, review_id)
    if pin is None or pin.status != "approved" or not pin.versions:
        return 0
    promoted = promote_held_lanes(
        lanes=_lanes,
        repository=_repository,
        tenant_id=tenant_id,
        review_id=review_id,
        asset_ids=pin.asset_ids,
        namespaces=pin.versions,
        decided_by=str(detail.get("decided_by") or ""),
        now=utc_iso(),
        publish=publish_event,
        keep_hold_errors=(PendingConflict, LaneTransactionTooLarge),
        already_applied_errors=(NotPending,),
    )
    for lane in promoted:
        logger.info(
            "Promoted the reviewed version",
            extra={
                "review_id": review_id,
                "asset_id": lane.asset_id,
                "namespace": lane.namespace,
                "version": lane.version,
            },
        )
    return len(promoted)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Process SQS records carrying ReviewDecisionSubmitted EventBridge events."""
    failures: list[dict[str, str]] = []
    total = 0
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            body = json.loads(record.get("body") or "{}")
            total += _process(body.get("detail", body))
        except Exception:
            logger.exception("Review decision record failed", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
    metrics.add_metric(name="ReviewedLanesPromoted", unit=MetricUnit.Count, value=total)
    return {"batchItemFailures": failures}
