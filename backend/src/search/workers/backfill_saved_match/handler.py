"""Backfill a saved match: stream the documents that already match it to its owner.

    PUT /search/saved-matches/{ownerRef}  ─┐
    POST .../{ownerRef}/backfill          ─┴─► job row + queue message ──► this worker
                                                                              │
                          scan the tenant's content index with the compiled rule
                                                                              │
                   SavedMatchHit per document, then SavedMatchBackfillCompleted{hitCount}

The job is checkpointed in the saved-match table and driven by its queue: a message runs a
bounded slice and sends the next one, so no run depends on a Lambda lasting the whole scan.
A worker killed mid-slice leaves its message to reappear, and the next one resumes from the
checkpoint. The logic and its failure rules are in ``logic.py`` and the domain module.

Retries. A transient error (OpenSearch, DynamoDB, the bus) fails the message, which is
delivered again until ``MAX_ATTEMPTS``. After that the job is marked ``failed`` with the error
as its reason, and the message is dropped: the owner retries through
``POST /search/saved-matches/{ownerRef}/backfill``, which starts a new job.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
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
from domain.rule_document import RuleDocumentError, RuleTarget, validate_rule_document
from domain.rule_query import compile_rule
from domain.saved_match import SavedMatchRecord
from domain.saved_match_backfill import PAGE_SIZE, BackfillJob, BackfillState
from infra import saved_match_backfill_store, saved_match_state, saved_match_store
from infra.backfill_scan import OpenSearchContentScan
from infra.rule_catalog import rule_catalog

try:  # Lambda loads handler.py as a top-level module; the suite imports the package.
    from logic import PAGES_PER_SLICE, InvalidRule, Outcome, PublishFailed, run_slice
except ImportError:
    from workers.backfill_saved_match.logic import (
        PAGES_PER_SLICE,
        InvalidRule,
        Outcome,
        PublishFailed,
        run_slice,
    )

from shared_utilities import background_middleware
from shared_utilities.events import publish_events

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)

#: Deliveries of one message before its job is failed. Matches the queue's redrive count.
MAX_ATTEMPTS = 5
#: A slice stops reading when this little time is left, then sends the next message.
_STOP_WITH_MS_LEFT = 90_000


def _now() -> str:
    return datetime.now(UTC).isoformat()


class _Ports:
    """The production ports of :func:`workers.backfill_saved_match.logic.run_slice`."""

    def __init__(self) -> None:
        self.store = saved_match_backfill_store.DynamoBackfillStore(_now)
        self.scan = OpenSearchContentScan()

    def saved_match(self, tenant_id: str, owner_ref: str) -> SavedMatchRecord | None:
        return saved_match_store.get(tenant_id, owner_ref)

    def compile(self, record: SavedMatchRecord) -> dict[str, Any]:
        try:
            document = validate_rule_document(
                record.rule(), rule_catalog(RuleTarget(record.target))
            )
        except (RuleDocumentError, ValueError) as exc:
            raise InvalidRule(str(exc)[:300]) from exc
        return compile_rule(document)

    def publish(self, events: Sequence[Any]) -> None:
        results = publish_events(list(events))
        rejected = sum(1 for event_id in results if event_id is None)
        if rejected:
            raise PublishFailed(f"{rejected} of {len(results)} events were not accepted")

    def record_matches(self, job: BackfillJob, documents: Sequence[tuple[str, int]]) -> None:
        entry = saved_match_state.MatchedSavedMatch(job.owner_ref, job.saved_match_version)
        now = _now()
        for document_id, doc_seq in documents:
            saved_match_state.record_match(
                job.tenant_id, job.target, document_id, job.saved_match_id, entry, doc_seq, now
            )

    def enqueue(self, job: BackfillJob) -> None:
        saved_match_backfill_store.enqueue(job)


def process_message(
    body: dict[str, Any], *, receive_count: int, context: LambdaContext | None = None
) -> Outcome | None:
    """Run one slice of the job a message names. ``None`` when the message is malformed."""
    tenant_id = str(body.get("tenant_id") or "")
    owner_ref = str(body.get("owner_ref") or "")
    backfill_id = str(body.get("backfill_id") or "")
    if not (tenant_id and owner_ref and backfill_id):
        logger.error("Backfill message without tenant_id, owner_ref or backfill_id")
        return None
    ports = _Ports()

    def time_left() -> bool:
        if context is None:
            return True
        return context.get_remaining_time_in_millis() > _STOP_WITH_MS_LEFT

    try:
        result = run_slice(
            ports,
            tenant_id,
            owner_ref,
            backfill_id,
            max_pages=PAGES_PER_SLICE,
            page_size=PAGE_SIZE,
            time_left=time_left,
        )
    except Exception as exc:
        if receive_count < MAX_ATTEMPTS:
            raise
        logger.exception(
            "Backfill gave up", extra={"tenant_id": tenant_id, "backfill_id": backfill_id}
        )
        job = ports.store.get(tenant_id, owner_ref)
        if job is not None and job.backfill_id == backfill_id and job.active:
            ports.store.transition(job, BackfillState.FAILED, reason=f"{type(exc).__name__}: {exc}")
        metrics.add_metric(name="SavedMatchBackfillFailed", unit=MetricUnit.Count, value=1)
        return Outcome.FAILED
    if result.outcome is Outcome.COMPLETED and result.job is not None:
        metrics.add_metric(name="SavedMatchBackfillCompleted", unit=MetricUnit.Count, value=1)
        logger.info(
            "Backfill completed",
            extra={
                "tenant_id": tenant_id,
                "backfill_id": backfill_id,
                "hit_count": result.job.hit_count,
            },
        )
    else:
        logger.info(
            "Backfill slice",
            extra={"tenant_id": tenant_id, "backfill_id": backfill_id, "outcome": result.outcome},
        )
    return result.outcome


def record_handler(record: SQSRecord, context: LambdaContext | None = None) -> None:
    """Handle one SQS message."""
    process_message(
        json.loads(record.body),
        receive_count=int(record.attributes.approximate_receive_count or 1),
        context=context,
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Run a slice of each backfill a message names."""
    return process_partial_response(
        event=event,
        record_handler=lambda record: record_handler(record, context),
        processor=processor,
        context=context,
    )
