"""Re-register a tenant's saved matches after a content-index reconcile.

    indexes: content_index_reconcile ──ContentIndexReconciled──► this worker
                                                                      │
                          read every saved match of the tenant from Search's own table
                                                                      │
                   bring the tenant's percolator index in line with the current mapping

A percolator document is a compiled copy of a rule: the query depends on the compiler and on the
mapping, both of which change with a deploy, and a stored query is parsed against the mapping
when it is indexed. A reconcile run is the signal that the content indexes (and the baselines
they are built from) may have moved, so every saved match is rebuilt from the rule document in
Search's table. No call to Collections is involved.

A reconcile emits on every run, including the 15-minute sweep, so the rebuild skips a document
whose ``registration_hash`` already equals the hash of its query and the mapping: an unchanged
run writes nothing. It also removes percolator documents that have no row (a delete the stream
missed), never one registered after the snapshot it read.

Only an ``active`` run of the ``assets`` or ``entities`` family counts. Vectors have no
percolator and a run that is still ``pending-schemas`` has not settled.
"""

from __future__ import annotations

import json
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
from domain.rule_document import RuleDocumentError, RuleTarget, validate_rule_document
from infra import saved_match_failure, saved_match_index, saved_match_store
from infra.rule_catalog import rule_catalog

from shared_utilities import EventTypes, background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)

_FAMILIES = frozenset({"assets", "entities"})
_ACTIVE = "active"


def _client() -> Any:
    from infra.search_gateway import _client as search_client

    return search_client()


def _registrable(records):
    """``(record, document)`` of each saved match that still validates.

    A failed saved match is left out, so the sweep removes any document it still has. One that
    stops validating now is marked failed here (logged and announced once) and left out too.
    """
    pairs = []
    for record in records:
        if record.failure_reason is not None:
            continue
        try:
            document = validate_rule_document(
                record.rule(), rule_catalog(RuleTarget(record.target))
            )
        except (RuleDocumentError, ValueError) as exc:
            saved_match_failure.fail(record, exc)
            continue
        pairs.append((record, document))
    return pairs


def process_event(detail_type: str, detail: dict[str, Any]) -> dict[str, int] | None:
    """Re-register one tenant's saved matches. ``None`` when the event does not apply."""
    if detail_type != EventTypes.CONTENT_INDEX_RECONCILED:
        logger.debug("Ignoring %s", detail_type)
        return None
    tenant_id = str(detail.get("tenant_id") or "")
    family = str(detail.get("family") or "")
    if not tenant_id or not family:
        raise ValueError("ContentIndexReconciled without tenant_id or family")
    if family not in _FAMILIES or detail.get("state") != _ACTIVE:
        return None
    # Taken before the read: a percolator document registered after this instant belongs to a
    # row the read may not have seen, and the sweep leaves it alone.
    snapshot_at = saved_match_index.now_iso()
    records = saved_match_store.list_for_tenant(tenant_id)
    client = _client()
    if not records and not saved_match_index.index_exists(client, tenant_id):
        # No saved matches and no index: do not create an index for a tenant that has none.
        return {"registered": 0, "unchanged": 0, "removed": 0}
    counts = saved_match_index.reregister(
        client,
        tenant_id,
        _registrable(records),
        snapshot_at=snapshot_at,
    )
    logger.info(
        "Re-registered saved matches", extra={"tenant_id": tenant_id, "family": family, **counts}
    )
    return counts


def record_handler(record: SQSRecord) -> None:
    """Handle one SQS-wrapped EventBridge message."""
    body = json.loads(record.body)
    process_event(body.get("detail-type", ""), body.get("detail") or {})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Re-register saved matches on content-index reconcile runs."""
    return process_partial_response(
        event=event, record_handler=record_handler, processor=processor, context=context
    )
