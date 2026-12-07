"""Index segments worker — DynamoDB Streams processor for the tenant's segment documents.

Driven by the assets table's stream rather than EventBridge, because a lane's
production is one ``C#{chunk}`` item per chunk (live-source-read-efficiency): the
chunk write IS the publication event, so reacting to it re-projects exactly the chunk
that changed from the source of truth, and it covers windows, re-runs, promotes,
reverts, restores, redactions and TTL expiry in one trigger.

The ESM filters to the three SK families that matter (``C#``, ``STATE``, ``META#CORE``)
so the single-table noise never reaches this function, and
:func:`logic.classify_stream_record` is the second line of that decision.

Processed with Powertools' ``BatchProcessor`` and ``report_batch_item_failures`` so
one poison record fails alone rather than re-delivering — and, paired with the
ESM's ``on_failure`` DLQ, a record that keeps failing lands somewhere visible
instead of ageing out of the stream unnoticed.
"""

import json
from typing import Any

try:
    import logic  # Lambda runtime: the handler's directory is the import root
except ModuleNotFoundError:  # tests import as a package (backend/src/assets on path)
    from workers.index_segments import logic
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.dynamo_db_stream_event import (
    DynamoDBRecord,
)
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra import parked_writes

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.DynamoDBStreams)
entity_link_processor = BatchProcessor(event_type=EventType.SQS)
parked_processor = BatchProcessor(event_type=EventType.SQS)


def record_handler(record: DynamoDBRecord) -> None:
    """Process one DynamoDB stream record.

    The raw dict is used rather than the typed accessors because
    ``classify_stream_record`` reads the attribute-value shape directly, which is
    what a stream actually delivers and what the tests pin.
    """
    _process_or_park(record.raw_event, previous=None)


def _stream_tenant(raw: dict[str, Any]) -> str:
    """The tenant a stream record belongs to, from its image, for the parked envelope."""
    dynamodb = raw.get("dynamodb") or {}
    for image in (dynamodb.get("NewImage"), dynamodb.get("OldImage")):
        value = ((image or {}).get("tenant_id") or {}).get("S")
        if value:
            return str(value)
    return ""


def _process_or_park(raw: dict[str, Any], *, previous: Any) -> None:
    """Process one stream record; park it when the tenant's index is missing."""
    try:
        logic.process_stream_record(raw)
    except Exception as exc:  # noqa: BLE001 - on_write_failure re-raises all but a missing index
        parked_writes.on_write_failure(
            exc,
            {"stream_record": raw},
            tenant_id=_stream_tenant(raw),
            previous=previous,
            metrics=metrics,
        )


def parked_record_handler(record: SQSRecord) -> None:
    """One parked stream record, retried from the parked queue."""
    body, previous = parked_writes.unwrap(json.loads(record.body))
    raw = body.get("stream_record")
    if not isinstance(raw, dict):
        raise ValueError("Parked segment message carries no stream_record")
    _process_or_park(raw, previous=previous)


#: Direct-invoke REBUILD form. Segment documents are a pure
#: projection of alias rows, so after a mapping change the index is rebuilt by re-driving
#: the same ``reindex_asset`` the stream path uses, over the assets an operator names:
#:
#:     {"reindex": {"tenant_id": "...", "asset_ids": ["...", ...]}}
#:
#: Asset ids are explicit rather than discovered here: the assets table has no
#: tenant-wide asset index to walk, and the operator already has the list (the asset
#: listing API, or an asset search). Bounded per invocation so one call stays
#: inside the Lambda budget; the caller pages.
REINDEX_KEY = "reindex"
MAX_REINDEX_ASSETS_PER_INVOCATION = 200


def _rebuild(request: dict[str, Any]) -> dict[str, Any]:
    tenant_id = str(request.get("tenant_id") or "")
    asset_ids = request.get("asset_ids") or []
    if not tenant_id or not isinstance(asset_ids, list):
        raise ValueError("reindex needs tenant_id and a list of asset_ids")
    if len(asset_ids) > MAX_REINDEX_ASSETS_PER_INVOCATION:
        raise ValueError(
            f"reindex accepts at most {MAX_REINDEX_ASSETS_PER_INVOCATION} asset_ids per "
            f"invocation; received {len(asset_ids)} — page the request"
        )
    logic.begin_batch()
    documents = 0
    failed: list[str] = []
    for asset_id in asset_ids:
        try:
            documents += logic.reindex_asset(tenant_id, str(asset_id))
        except Exception:  # noqa: BLE001 — one asset must not stop the rebuild
            logger.exception("Segment reindex failed for one asset", extra={"asset_id": asset_id})
            failed.append(str(asset_id))
    return {
        "tenant_id": tenant_id,
        "assets": len(asset_ids),
        "documents": documents,
        "failed_asset_ids": failed,
    }


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Lambda handler for segment stream indexing, or a direct-invoke rebuild."""
    if isinstance(event, dict) and REINDEX_KEY in event and "Records" not in event:
        return _rebuild(event[REINDEX_KEY])  # type: ignore[return-value]
    records = event.get("Records") if isinstance(event, dict) else None
    if records and records[0].get("eventSource") == "aws:sqs":
        # The parked queue is the function's second event source.
        logic.begin_batch()
        return process_partial_response(
            event=event,
            record_handler=parked_record_handler,
            processor=parked_processor,
            context=context,
        )
    # Reset the per-invocation dedup memo: one commit writes the alias row twice
    # (candidate INSERT then production MODIFY) and both land in the same batch.
    logic.begin_batch()
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )


def entity_link_record_handler(record: SQSRecord) -> None:
    """One EventBridge envelope (via SQS) from the entity service."""
    envelope = json.loads(record.body)
    detail = envelope.get("detail") or {}
    tenant_id = detail.get("tenant_id")
    if not tenant_id:
        raise ValueError(f"Missing tenant identifier in event {envelope.get('id')}")
    logic.process_entity_link_event(tenant_id, envelope.get("detail-type", ""), detail)


@background_middleware(logger, tracer, metrics)
def entity_links_handler(
    event: dict[str, Any], context: LambdaContext
) -> PartialItemFailureResponse:
    """Lambda handler for the entity-link SQS source (0 freshness).

    A second entry point on the same function package rather than a second function: the
    work (`refresh_entity_links`) needs the segment gateway and the entities-table read the
    stream handler already has, and one DLQ/alarm covers both.
    """
    return process_partial_response(
        event=event,
        record_handler=entity_link_record_handler,
        processor=entity_link_processor,
        context=context,
    )
