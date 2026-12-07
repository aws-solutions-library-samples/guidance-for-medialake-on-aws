"""Project namespace eligibility worker — the segment lanes' search eligibility rows.

Consumes the Schema Service's ``BlockVersionPublished`` (via EventBridge → SQS) and, for a
segment-plane block, writes the lane's eligibility row in the Asset table: whether the
namespace is indexed, which fields are text, and why not when it is not. The segment indexer
refuses a lane with no row (``NamespaceEligibilityUnknown``), so a block publish that never
reached this worker leaves the lane empty with the failure three hops from its cause.

Only the segment plane is written. An asset-plane block's fields land on the asset document,
which the asset indexer writes unconditionally; a row for one would be a record nothing reads.

Out-of-order / duplicate SQS redeliveries are harmless: the row's conditional write orders on
the publish's major and a stale or equal one is swallowed as a no-op.

"""

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.namespace_eligibility import eligibility_from_block_publish, eligibility_row
from infra.repositories import AssetRepository

from shared_utilities import background_middleware
from shared_utilities.event_constants import EventTypes

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)
_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

_BLOCK_PUBLISHED = EventTypes.BLOCK_VERSION_PUBLISHED


def record_handler(record: SQSRecord) -> None:
    """Project one block publish into the segment lane's eligibility row.

    Raising propagates the record's messageId into ``batchItemFailures`` so SQS
    redelivers it; the conditional write makes redelivery safe.
    """
    envelope = json.loads(record.body)
    event_id = envelope.get("id", "unknown")
    detail_type = envelope.get("detail-type")
    detail = envelope.get("detail") or {}

    if detail_type != _BLOCK_PUBLISHED:
        # Defensive: the rule only routes block publishes here.
        return
    _project_block_eligibility(detail, event_id)


#: Packing radix of the eligibility ordering key, kept from when the key packed three
#: version components. A block publish orders by major alone, as ``major * radix**2``, so the
#: key's scale is unchanged for rows already written.
_REVISION_RADIX = 1000


def _project_block_eligibility(detail: dict, event_id: str) -> None:
    """Project a segment-plane block publish into the lane's search eligibility.

    **Only the segment plane is written.** An asset-plane block's fields land on the asset
    document, which the asset indexer writes unconditionally — it has no per-namespace
    eligibility gate to consult, because an asset is one document whose namespaces are all
    the same row. Writing an asset-plane row would put a record in the table that nothing
    reads, and a reader would reasonably infer the gate applies to assets too.

    Before this existed a block published a segment namespace, the mapping was applied, a
    profile bound and enabled its fields — and the segment indexer then refused every row for
    that namespace with ``NamespaceEligibilityUnknown``. Every piece was in place and the
    lane was still empty, with the failure surfacing three hops from its cause.
    """
    tenant_id = detail.get("tenant_id")
    namespace = str(detail.get("namespace") or "")
    plane = str(detail.get("plane") or "")

    if not tenant_id or not namespace:
        raise ValueError(
            f"BlockVersionPublished {event_id} missing tenant_id/namespace, so no lane can "
            "be identified"
        )

    if plane != "segment":
        logger.debug(
            "Block publish is not segment-plane; no eligibility row written",
            extra={"event_id": event_id, "namespace": namespace, "plane": plane},
        )
        return

    entry = eligibility_from_block_publish(
        namespace=namespace,
        plane=plane,
        # Packed as `major.0.0` so the key keeps the scale of rows written before.
        revision=int(detail.get("major") or 0) * _REVISION_RADIX**2,
        mapping=detail.get("mapping"),
        queryable_fields=detail.get("queryable_fields"),
    )
    wrote = _repository.put_namespace_eligibility(tenant_id, eligibility_row(entry))
    logger.info(
        "Projected namespace eligibility from block publish"
        if wrote
        else "Skipped stale block eligibility event",
        extra={
            "event_id": event_id,
            "tenant_id": tenant_id,
            "namespace": namespace,
            "major": detail.get("major"),
            "indexed": entry.is_indexed,
            "eligible": entry.is_eligible,
            "text_fields": list(entry.text_fields),
            "reason": entry.why_not_indexed(),
            "wrote": wrote,
        },
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler: project block publishes into segment-lane eligibility rows."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
