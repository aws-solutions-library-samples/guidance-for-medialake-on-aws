"""revalidate_views — the drift plane's event-driven half.

Consumes two event families off one queue, because they answer the same question about the
same documents:

* **Schema lifecycle** (`media-lake.schema`) — BOTH vocabularies: ``SchemaVersionPublished``
  / ``SchemaDeprecated`` / ``SchemaArchived`` (V1) and ``BlockVersionPublished`` /
  ``BlockDeprecated`` / ``BlockArchived`` (V2). A schema change can retire a field a
  published view binds, deprecate the type it is written for, or move the asset predicate
  set a saved filter names. Affected views are re-checked and their FLAGS row rewritten.
  The V2 half was missing here and in the rule in front of it, so a view bound to an
  imported block was never re-judged — the drift plane reported CLEAN by not looking.
* **Workflow lifecycle** (`media-lake.pipelines`: the create / update / deploy / delete
  family) — maintains the local workflow-existence projection three consumers depend on,
  and re-checks the partition's views when a workflow is DELETED, because that is the one
  transition that can invalidate a published action slot.

## Why this is not a branch inside `project_schema_types`

That worker consumes the same schema events and is the obvious place to bolt this on. It
would be wrong twice over. Its job is a fast id-keyed projection write; this one fans out
to N views and makes 1+N schema resolutions each, so sharing a queue would put a
multi-second job behind the projection every publish. And a poison view — one definition
this plane cannot read — would DLQ the *type catalog*, taking down link-time endpoint
enforcement and ``GET /entities/types`` to report a drift finding.

## Ordering: what it costs, and in which direction

The two workers consume the same events on separate queues with no ordering guarantee, so
this one may run before or after the projections it reads. The type-state question is
insulated (the *event* supplies what an absent row means — see ``absent_type_state``), but
the relationship-type and asset-predicate catalogs are read as they are found, and losing
the race has a real consequence: an archived relationship type whose ``RELTYPE#`` row is
still present is read as live, so the view is written CLEAN with a fresh ``checked_at``.

That is a **missed flag, not a false one**, and the asymmetry is load-bearing. The
catalogs are written as per-row idempotent puts rather than a delete-and-rebuild, so a row
never transiently disappears; a concurrent reader sees a stale catalog, never a partial
one. Nothing this plane concludes from a stale catalog accuses a binding that is fine — it
only fails to accuse one that is not, and the scheduled sweep re-checks on its cadence and
corrects it. A design that raced in the other direction would flag correct views during
ordinary schema traffic, which is the one failure this plane must never produce.

## Per-record isolation, and what deliberately is NOT isolated

One record's failure returns only that record to the queue (``report_batch_item_failures``).
Inside a record the per-view loop isolates each view, because a definition this plane
cannot read is a property of that one document and must not stop the other nine from being
checked. The failing view keeps its PREVIOUS flags row — stale, but honestly timestamped,
which beats a row asserting a check that did not happen.

Isolation stops at the view. An **infrastructure** failure (the FLAGS write itself, or an
AWS call underneath the resolution) is not a property of one document: every other view in
the batch will hit it too, and swallowing it would let the batch report success, delete the
events, and leave the drift plane silently not updating. Those are re-raised so the record
returns to the queue and eventually the DLQ — see ``is_infrastructure_failure``.

"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.schema_events import normalise_publish_detail
from domain.view_definitions import scope_for_partition
from domain.view_drift import (
    SCHEMA_DETAIL_TYPES,
    TRIGGER_ENTITY_TYPE,
    TRIGGER_NONE,
    plan_revalidation,
    type_state_for_detail_type,
)
from domain.workflow_projection import (
    DETAIL_PIPELINE_DELETED,
    PIPELINE_DETAIL_TYPES,
    WORKFLOW_DELETE,
    WORKFLOW_NOOP,
    build_workflow_row,
    plan_workflow_delta,
)
from infra.repositories import EntityRepository
from infra.views_repository import ViewsRepository

try:
    # When deployed as a package the core lives next to this handler.
    from .revalidate import is_infrastructure_failure, revalidate_view
except ImportError:  # pragma: no cover - exercised only outside the package
    from revalidate import (  # type: ignore[no-redef]
        is_infrastructure_failure,
        revalidate_view,
    )

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
#: `revalidate.py` holds its OWN `Metrics()` and both are the same store: Powertools
#: states that metrics "are shared across all its instances", so the middleware here
#: flushes what the core added. Two instances exist because the core is also imported by
#: `sweep.py`, which has its own middleware; one flush per invocation either way.
metrics = Metrics()
processor = BatchProcessor(event_type=EventType.SQS)

#: A single view this plane could not re-check, isolated so the rest of the partition still
#: gets checked. Emitted because isolation without a signal is indistinguishable from
#: success: the batch reports fine, the view keeps a stale row, and nobody learns that one
#: document has stopped being governed.
METRIC_VIEW_REVALIDATION_FAILURES = "EntityViewRevalidationFailures"

_views = ViewsRepository()
_entities = EntityRepository()


def record_handler(record: SQSRecord) -> None:
    """Route one event: a schema change, or a workflow lifecycle transition."""
    envelope = json.loads(record.body)
    event_id = envelope.get("id", "unknown")
    detail_type = envelope.get("detail-type")
    detail = envelope.get("detail") or {}

    if detail_type in SCHEMA_DETAIL_TYPES:
        # Normalised first: a V2 publish names its type by `namespace`, and the planner
        # below reads the `name` slug to target ONE view instead of re-checking the whole
        # partition. Without this a V2 entity publish would still be handled, just
        # bluntly — every published view in the tenant re-checked on every publish.
        _handle_schema_event(detail_type, normalise_publish_detail(detail_type, detail), event_id)
        return
    if detail_type in PIPELINE_DETAIL_TYPES:
        _handle_workflow_event(detail_type, detail, event_id)
        return
    # Not an event this plane models. Not an error either — a rule that raised here
    # would fill a DLQ with events that will never become interesting.
    logger.debug("Ignoring unmodelled event", extra={"detail_type": detail_type})


# ---------------------------------------------------------------------------
# Schema lifecycle → revalidation
# ---------------------------------------------------------------------------


def _handle_schema_event(detail_type: Any, detail: dict[str, Any], event_id: str) -> None:
    trigger = plan_revalidation(detail_type, detail)
    # TRIGGER_NONE is checked BEFORE the tenant_id assertion, and the order is the point:
    # a `collection`-scoped publish invalidates nothing a view binds, and some of those
    # events legitimately carry no tenant. Asserting first would DLQ a stream of records
    # this plane has already decided it does not care about.
    if trigger.kind == TRIGGER_NONE:
        return
    if not trigger.tenant_id:
        raise ValueError(f"Missing tenant_id in event {event_id}")

    partition = trigger.tenant_id
    # What an ABSENT type row MEANS for this event. The projection cannot tell deprecated
    # from archived (`project_schema_types` deletes the row for both); the event can. It is
    # safe to carry across a partition fan-out because presence wins — a type whose row
    # still exists reads `present` regardless of what this asserts.
    absent_type_state = type_state_for_detail_type(detail_type)

    if trigger.kind == TRIGGER_ENTITY_TYPE and trigger.entity_type_id:
        rows = [
            row
            for row in _views.list_active_views(partition)
            if row.get("entity_type_id") == trigger.entity_type_id
        ]
    else:
        rows = _views.list_active_views(partition)

    logger.info(
        "Revalidating after schema event",
        extra={
            "detail_type": detail_type,
            "partition": partition,
            "trigger_kind": trigger.kind,
            "entity_type_id": trigger.entity_type_id,
            "schema_id": trigger.schema_id,
            "views": len(rows),
        },
    )
    _revalidate_all(
        rows,
        partition_tenant_id=partition,
        trigger=str(detail_type),
        checked_by=f"event:{event_id}",
        absent_type_state=absent_type_state,
    )


# ---------------------------------------------------------------------------
# Workflow lifecycle → projection, and one revalidation trigger
# ---------------------------------------------------------------------------


def _handle_workflow_event(detail_type: Any, detail: dict[str, Any], event_id: str) -> None:
    delta = plan_workflow_delta(detail_type, detail)
    if delta.action == WORKFLOW_NOOP:
        logger.debug("Workflow event carried no usable ids", extra={"detail_type": detail_type})
        return

    workflow_id = str(delta.workflow_id)
    now = datetime.now(UTC).isoformat()
    if delta.action == WORKFLOW_DELETE:
        # A TOMBSTONE, not just a row delete. The tombstone is the positive evidence the
        # drift plane needs to say "this bound workflow is gone" on a projection that was
        # never backfilled; deleting the live row alone would make "deleted" and "never
        # heard of it" the same observation.
        _entities.tombstone_workflow(delta.tenant_id, workflow_id, now=now)
    else:
        _entities.upsert_workflow(
            delta.tenant_id,
            build_workflow_row(
                workflow_id=workflow_id,
                name=delta.name,
                deployed=delta.deployed,
                now=now,
            ),
        )
    logger.info(
        "Projected workflow",
        extra={
            "detail_type": detail_type,
            "tenant_id": delta.tenant_id,
            "workflow_id": workflow_id,
            "action": delta.action,
        },
    )

    if detail_type != DETAIL_PIPELINE_DELETED:
        # A created / updated / deployed workflow can only ever RESOLVE a missing-workflow
        # flag, and the sweep will clear it. Re-checking every view in the partition on
        # every pipeline save would make the busiest event in the platform the most
        # expensive one here, to remove a flag nobody is looking at yet.
        return

    rows = _views.list_active_views(delta.tenant_id)
    logger.info(
        "Revalidating after workflow deletion",
        extra={"tenant_id": delta.tenant_id, "workflow_id": workflow_id, "views": len(rows)},
    )
    _revalidate_all(
        rows,
        partition_tenant_id=delta.tenant_id,
        trigger=str(detail_type),
        checked_by=f"event:{event_id}",
        # A pipeline event says nothing about any entity type, so absence keeps its
        # default meaning (removed) and the observation does the work.
        absent_type_state=None,
    )


# ---------------------------------------------------------------------------
# The fan-out loop
# ---------------------------------------------------------------------------


def _revalidate_all(
    rows: list[dict[str, Any]],
    *,
    partition_tenant_id: str,
    trigger: str,
    checked_by: str,
    absent_type_state: str | None,
) -> None:
    """Re-check each view, isolating per-view failures and re-raising infrastructure ones.

    Per-view isolation rather than per-record: a definition this plane cannot read is a
    property of that one document, and letting it fail the batch would leave every other
    view in the partition unchecked for as long as the poison row exists. The failing view
    keeps its previous FLAGS row — stale, but honestly timestamped, which is strictly
    better than a row claiming a check that did not happen.

    An infrastructure failure is re-raised instead, because it is NOT a property of one
    document: the next view will fail the same way, and swallowing it would let the batch
    report success and delete the events while the plane quietly stopped updating. That is
    the one failure mode a DLQ exists for.
    """
    for row in rows:
        entity_type_id = row.get("entity_type_id")
        try:
            revalidate_view(
                row,
                partition_tenant_id=partition_tenant_id,
                trigger=trigger,
                checked_by=checked_by,
                absent_type_state=absent_type_state,
            )
        except Exception as exc:
            if is_infrastructure_failure(exc):
                logger.exception(
                    "Revalidation hit an infrastructure failure; returning the record",
                    extra={"entity_type_id": entity_type_id, "partition": partition_tenant_id},
                )
                raise
            metrics.add_metric(
                name=METRIC_VIEW_REVALIDATION_FAILURES, unit=MetricUnit.Count, value=1
            )
            logger.exception(
                "Revalidation failed for one view; its previous flags stand",
                extra={
                    "entity_type_id": entity_type_id,
                    "partition": partition_tenant_id,
                    "scope": scope_for_partition(partition_tenant_id),
                },
            )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext):
    """Lambda handler — schema + workflow lifecycle events into the drift plane."""
    return process_partial_response(
        event=event, record_handler=record_handler, processor=processor, context=context
    )
