"""Collection ids worker — the asset's local copy of the collections that hold it.

Consumes ``CollectionItemAdded`` and ``CollectionItemRemoved`` (EventBridge → SQS), keeps the
item's version and presence on the asset's ``META#CORE`` row, and asks the asset indexer to
rebuild the document, which then carries ``collection_ids``. The design keeps this copy in the
owning domain so Search stays read-only on the content indexes and the indexer never reads the
Collections table (collections redesign, "Search within a collection").

A segment item counts for its owning asset: the event names the asset in ``asset_id``, and the
asset's ``collection_ids`` holds a collection while any of the asset's items (the asset or any
of its segments) is present in it. Segment documents pick the change up from the core row's
stream record (``index_segments``), so they are not touched here.

Idempotent and order-safe: the row write is conditional on the event's ``itemVersion`` being
newer than the stored one, so a redelivered or late event changes nothing. The rebuild request
is sent whether or not the row changed, because a record that failed after the write is
redelivered and its rebuild must not be lost.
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
from infra.repositories import AssetRepository

from shared_utilities import background_middleware
from shared_utilities.collection_membership import ASSET_KINDS, parse_change
from shared_utilities.sqs_send import send_message

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: The detail-type of the rebuild request. ``index_assets`` treats any event that names an
#: ``asset_id`` as "rebuild this asset from its row", so no routing change is needed there.
REBUILD_DETAIL_TYPE = "CollectionIdsChanged"

_sqs: Any | None = None


def _client() -> Any:
    global _sqs
    if _sqs is None:
        import boto3

        _sqs = boto3.client("sqs", region_name=os.environ.get("AWS_REGION"))
    return _sqs


def request_rebuild(event_id: str, tenant_id: str, asset_id: str) -> None:
    """Queue a rebuild of the asset's search document on the asset indexer's queue.

    Raises on a send failure, so the record is redelivered.
    """
    envelope = {
        "id": f"collection-ids-{event_id}",
        "source": "media-lake.assets",
        "detail-type": REBUILD_DETAIL_TYPE,
        "detail": {"tenant_id": tenant_id, "asset_id": asset_id},
    }
    send_message(os.environ["INDEX_QUEUE_URL"], envelope, tenant_id=tenant_id, client=_client())


def record_handler(record: SQSRecord) -> None:
    """Apply one item event to the asset row, then request the rebuild."""
    envelope = json.loads(record.body)
    detail = envelope.get("detail") or {}
    event_id = str(detail.get("event_id") or envelope.get("id") or record.message_id)
    change = parse_change(str(envelope.get("detail-type") or ""), detail, kinds=ASSET_KINDS)
    if change is None:
        return
    applied = _repository.apply_collection_item(
        change.tenant_id, change.owner_id, change.key, change.entry
    )
    logger.info(
        "Collection item event",
        extra={
            "event_id": event_id,
            "asset_id": change.owner_id,
            "collection_id": change.collection_id,
            "item_version": change.version,
            "present": change.present,
            "applied": applied,
        },
    )
    request_rebuild(event_id, change.tenant_id, change.owner_id)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler for collection item events."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
