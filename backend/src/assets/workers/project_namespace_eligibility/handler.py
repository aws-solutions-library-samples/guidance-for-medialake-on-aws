"""Project namespace eligibility worker — the segment lanes' search eligibility rows.

Consumes the Schema Service's ``BlockVersionPublished`` (via EventBridge → SQS) and, for a
segment-plane block, writes the lane's eligibility row in the Asset table: whether the
namespace is indexed, which fields are text, and why not when it is not. The segment indexer
refuses a lane with no row (``NamespaceEligibilityUnknown``), so a block publish that never
reached this worker leaves the lane empty with the failure three hops from its cause.

Every asset-scope block is written, segment plane or asset plane. A segment lane's row is the
indexer's gate; an asset-plane row only carries the block's named fields, whether it is open and
its loose-blob switch, which the asset indexer reads to split a stored value into named and loose
keys. A per-file block (scope ``representation``, such as ``technical.video``) is written the same
way: the asset document carries its source file's values, shaped like any other namespace. A block
of another scope has no row. A ``BlockSettingsUpdated`` moves the switch in place.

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
_BLOCK_SETTINGS = EventTypes.BLOCK_SETTINGS_UPDATED

#: The block scopes whose values reach the asset document: the asset's own namespaces and the
#: per-file ones (``technical.*``, ``embedded.*``) read out of its source file.
_ROW_SCOPES = frozenset({"asset", "representation"})


def record_handler(record: SQSRecord) -> None:
    """Project one block publish into the segment lane's eligibility row.

    Raising propagates the record's messageId into ``batchItemFailures`` so SQS
    redelivers it; the conditional write makes redelivery safe.
    """
    envelope = json.loads(record.body)
    event_id = envelope.get("id", "unknown")
    detail_type = envelope.get("detail-type")
    detail = envelope.get("detail") or {}

    if detail_type == _BLOCK_SETTINGS:
        _project_block_settings(detail, event_id)
        return
    if detail_type != _BLOCK_PUBLISHED:
        # Defensive: the rule only routes block publishes and settings changes here.
        return
    _project_block_eligibility(detail, event_id)


def _project_block_settings(detail: dict, event_id: str) -> None:
    """Carry an in-place loose-blob switch change onto the namespace's stored row.

    Only an asset-scope or representation-scope block has a row. The row is written by the publish, so a settings event
    that outruns it raises and is redelivered; a stale one is a no-op.
    """
    if str(detail.get("scope") or "") not in _ROW_SCOPES or "loose_blob_index" not in detail:
        return
    tenant_id = detail.get("tenant_id")
    namespace = str(detail.get("namespace") or "")
    if not tenant_id or not namespace:
        raise ValueError(f"BlockSettingsUpdated {event_id} missing tenant_id/namespace")
    wrote = _repository.set_namespace_loose_blob_index(
        tenant_id,
        namespace,
        enabled=bool(detail.get("loose_blob_index")),
        revision=int(detail.get("publish_seq") or 0),
    )
    logger.info(
        "Projected the loose-blob switch" if wrote else "Skipped stale block settings event",
        extra={"event_id": event_id, "namespace": namespace, "wrote": wrote},
    )


def _project_block_eligibility(detail: dict, event_id: str) -> None:
    """Project an asset-scope or representation-scope block publish into the namespace's row.

    A segment-plane row is the lane's search eligibility, the gate the segment indexer reads: a
    lane with no row is refused as unknown, and the failure used to surface three hops from its
    cause. An asset-plane row carries no gate (an asset is one document and its namespaces are
    all the same row); it holds the named fields, whether the version is open and the loose-blob
    switch, which the asset indexer reads to split a stored value into named and loose keys.
    """
    tenant_id = detail.get("tenant_id")
    namespace = str(detail.get("namespace") or "")
    plane = str(detail.get("plane") or "")

    if not tenant_id or not namespace:
        raise ValueError(
            f"BlockVersionPublished {event_id} missing tenant_id/namespace, so no lane can "
            "be identified"
        )

    if str(detail.get("scope") or "asset") not in _ROW_SCOPES:
        return

    entry = eligibility_from_block_publish(
        namespace=namespace,
        plane=plane,
        # The block's publish counter: it rises on every publish, a minor included, so a
        # newer version always wins the conditional upsert and a redelivered older one loses.
        revision=int(detail.get("publish_seq") or 0),
        mapping=detail.get("mapping"),
        queryable_fields=detail.get("queryable_fields"),
        field_types=detail.get("field_types"),
        open=bool(detail.get("open")),
        loose_blob_index=bool(detail.get("loose_blob_index")),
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
            "version": detail.get("version"),
            "publish_seq": detail.get("publish_seq"),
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
