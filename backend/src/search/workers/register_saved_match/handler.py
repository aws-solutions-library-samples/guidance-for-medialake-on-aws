"""Keep the percolator index in step with the saved-match table.

    search-saved-matches table ──stream──► this worker ──► saved-matches_{tenant}

A new or changed row is validated again, compiled and written to the tenant's percolator index
(created on first use). A removed row removes its document. The stream preserves the order of
one row's changes, and the writes are versioned by ``saved_match_version`` with external-gte, so
a replayed record is harmless and an older version never replaces a newer one.

Failures are retried per record (partial batch response) and then land in the stream's DLQ. A
rule that no longer validates (a field it tests left the rule field catalog) is not a failure of
this worker: the row is marked failed, ``SavedMatchFailed`` is emitted and one warning is logged,
all once, and the percolator document is removed. The change that marks the row comes back on the
stream and is skipped quietly. The reconcile worker re-checks every row on each content-index
reconcile, which repairs a registration the stream gave up on.
"""

from __future__ import annotations

from typing import Any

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
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.rule_document import RuleDocumentError, RuleTarget, validate_rule_document
from infra import saved_match_failure, saved_match_index, saved_match_store
from infra.rule_catalog import rule_catalog

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.DynamoDBStreams)


def _client() -> Any:
    from infra.search_gateway import _client as search_client

    return search_client()


def _document(record):
    """The validated rule document, or the validation error."""
    try:
        return validate_rule_document(record.rule(), rule_catalog(RuleTarget(record.target))), None
    except (RuleDocumentError, ValueError) as exc:
        return None, exc


def apply_change(event_name: str, keys: dict[str, Any], new: dict | None, old: dict | None) -> str:
    """Apply one stream record: ``registered``, ``removed``, ``failed`` or ``skipped``."""
    sort_key = str((keys.get("SK") or {}).get("S", ""))
    if not sort_key.startswith(saved_match_store.SK_PREFIX):
        return "skipped"
    if event_name == "REMOVE":
        if not old:
            return "skipped"
        removed = saved_match_store.to_record(saved_match_store.from_stream_image(old))
        saved_match_index.deregister(
            _client(), removed.tenant_id, removed.saved_match_id, removed.saved_match_version
        )
        return "removed"
    if not new:
        return "skipped"
    record = saved_match_store.to_record(saved_match_store.from_stream_image(new))
    if record.failure_reason is None:
        document, error = _document(record)
        if document is not None:
            saved_match_index.register(_client(), record, document)
            return "registered"
        saved_match_failure.fail(record, error)
    # A failed saved match is not registered, and any document it had is removed.
    saved_match_index.deregister(
        _client(), record.tenant_id, record.saved_match_id, record.saved_match_version
    )
    return "failed"


def record_handler(record: DynamoDBRecord) -> None:
    """Handle one stream record."""
    raw = record.raw_event
    ddb = raw.get("dynamodb") or {}
    outcome = apply_change(
        str(raw.get("eventName", "")),
        ddb.get("Keys") or {},
        ddb.get("NewImage"),
        ddb.get("OldImage"),
    )
    logger.debug("Saved match stream record", extra={"outcome": outcome})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Register or deregister saved matches from the table stream."""
    return process_partial_response(
        event=event, record_handler=record_handler, processor=processor, context=context
    )
