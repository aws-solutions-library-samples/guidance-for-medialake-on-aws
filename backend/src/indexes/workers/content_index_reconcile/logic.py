"""One reconcile message: the nine-step run of design 7.4, or a tombstone (7.7).

The loop is ``shared_utilities.tenant_index.reconcile``, which the three families share. What
is here is what only the owner can say: which body, which kinds, which rows, and the two
events the run publishes.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit
from domain.content_index_events import (
    ContentIndexReconciled,
    TenantDataErased,
    detail_bytes,
)
from infra.content_index_baselines import BASELINE_REVISION

from shared_utilities.events import publish_event
from shared_utilities.exceptions import MediaLakeError
from shared_utilities.tenant_index import (
    MAX_EVENT_DETAIL_BYTES,
    ReconcileMessage,
    ReconcileResult,
    erase_tenant,
    reconcile,
)
from shared_utilities.time_utils import from_iso, to_iso, utc_now

try:  # Lambda runtime: the handler's directory is the import root
    import wiring
except ModuleNotFoundError:  # tests import the worker as a package
    from workers.content_index_reconcile import wiring

__all__ = [
    "CAPACITY_REFUSED_METRIC",
    "MAPPED_FIELDS_METRIC",
    "PENDING_SCHEMAS_AGE_METRIC",
    "TOTAL_FIELDS_REFUSED_METRIC",
    "PendingSchemasError",
    "process_message",
    "run_reconcile",
    "run_tombstone",
]

logger = Logger(child=True)

#: The series the plane's alarms watch. Each must equal the matching ``ContentIndex.METRIC_*``
#: in ``infra/constants/_services/content_index.py``; an infra test asserts the parity.
CAPACITY_REFUSED_METRIC = "ContentIndexRefusedCapacity"
TOTAL_FIELDS_REFUSED_METRIC = "ContentIndexTotalFieldsRefused"
PENDING_SCHEMAS_AGE_METRIC = "ContentIndexPendingSchemasAgeSeconds"
MAPPED_FIELDS_METRIC = "ContentIndexMappedFields"


class PendingSchemasError(MediaLakeError):
    """The catalog read failed, so the message is returned for retry.

    Not a failure of the reconcile: the index exists with its baseline and accepts writes,
    and the row says ``pending-schemas``. The message comes back so the block mappings are
    applied as soon as Schema answers again.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="CONTENT_INDEX_PENDING_SCHEMAS", status_code=503)
        self.retryable = True


def run_reconcile(message: ReconcileMessage, *, client: Any | None = None) -> ReconcileResult:
    """Steps 1 to 9 for one (family, tenant)."""
    family = wiring.family()
    return reconcile(
        client or wiring.opensearch(),
        family,
        message.tenant,
        index_body=wiring.index_body_of_record(family),
        kinds=wiring.kinds(family),
        store=wiring.row_store(family),
        read_catalog=wiring.catalog_reader(message.tenant, family),
        hold_token=wiring.hold_mapping_token,
        creates_row=message.creates_row,
        baseline_revision=BASELINE_REVISION,
    )


def _fail(message: str, code: str) -> MediaLakeError:
    return MediaLakeError(message, error_code=code, status_code=500)


def _publish_reconciled(message: ReconcileMessage, result: ReconcileResult) -> None:
    """Emit ``ContentIndexReconciled``; an oversize or unpublished event fails the run."""
    row = result.row
    if row is None:  # pragma: no cover - ``reconciled`` already established it
        raise _fail(f"A run for {message.tenant} completed with no row.", "CONTENT_INDEX_NO_ROW")
    event = ContentIndexReconciled(
        tenant_id=message.tenant,
        family=wiring.family().value,
        state=row.state.value,
        revision=row.revision,
        mapped_fields=result.mapped_fields,
        paths_added=list(result.added_paths),
        paths_ready=list(result.ready_paths),
        flagged_paths=dict(result.flagged_paths),
    )
    size = detail_bytes(event)
    if size > MAX_EVENT_DETAIL_BYTES:
        raise _fail(
            f"ContentIndexReconciled for {message.tenant} is {size} bytes, over the "
            f"{MAX_EVENT_DETAIL_BYTES}-byte entry limit; the run is retried.",
            "CONTENT_INDEX_EVENT_TOO_LARGE",
        )
    # ``publish_event`` reports a refused publish by returning None, not by raising.
    if publish_event(event) is None:
        raise _fail(
            f"ContentIndexReconciled for {message.tenant} was not published.",
            "CONTENT_INDEX_EVENT_NOT_PUBLISHED",
        )


def run_tombstone(message: ReconcileMessage, *, client: Any | None = None) -> list[str]:
    """Tombstone the row, delete the family's indexes and acknowledge the erasure (7.7).

    The ack is published last and a failed publish fails the run: an unacknowledged erasure
    is indistinguishable from one that never ran. The run is idempotent, so a retry is free.
    """
    family = wiring.family()
    erased = erase_tenant(
        client or wiring.opensearch(), family, message.tenant, store=wiring.row_store(family)
    )
    ack = TenantDataErased(
        tenant_id=message.tenant,
        family=family.value,
        erased=list(erased.deleted),
        erased_at=to_iso(utc_now()),
    )
    if publish_event(ack) is None:
        raise _fail(
            f"TenantDataErased for {family.value} of {message.tenant} was not published.",
            "CONTENT_INDEX_ACK_NOT_PUBLISHED",
        )
    logger.info(
        "Erased the content index of a deleted tenant",
        extra={
            "family": family.value,
            "tenant_id": message.tenant,
            "indexes_deleted": list(erased.deleted),
        },
    )
    return list(erased.deleted)


def _pending_age_seconds(result: ReconcileResult) -> float:
    """How long the row has been in ``pending-schemas``, from its own ``pendingSince``."""
    row = result.row
    if row is None or not row.pending_since:
        return 0.0
    return max(0.0, (utc_now() - from_iso(row.pending_since)).total_seconds())


def _publish_metrics(result: ReconcileResult, metrics: Any) -> None:
    """Publish every series the plane's alarms watch; each branch is its only emitter."""
    if result.refused_creation:
        metrics.add_metric(name=CAPACITY_REFUSED_METRIC, unit=MetricUnit.Count, value=1)
    elif result.refused_capacity:
        metrics.add_metric(name=TOTAL_FIELDS_REFUSED_METRIC, unit=MetricUnit.Count, value=1)
    if result.pending_schemas:
        metrics.add_metric(
            name=PENDING_SCHEMAS_AGE_METRIC,
            unit=MetricUnit.Seconds,
            value=_pending_age_seconds(result),
        )
    if result.reconciled and result.mapped_fields:
        metrics.add_metric(
            name=MAPPED_FIELDS_METRIC, unit=MetricUnit.Count, value=result.mapped_fields
        )


def process_message(
    body: dict[str, Any], *, metrics: Any = None, client: Any | None = None
) -> dict[str, Any]:
    """Handle one FIFO message: a tombstone, or a reconcile run.

    Raises:
        PendingSchemasError: the catalog read failed; SQS redelivers the message.
        MediaLakeError: any other step failed; SQS redelivers and eventually dead-letters.
    """
    message = ReconcileMessage.from_body(body)
    family = wiring.family()
    if message.family and message.family != family.value:
        raise _fail(
            f"A {message.family} message reached the {family.value} reconciler.",
            "CONTENT_INDEX_WRONG_FAMILY",
        )
    if message.tombstones:
        deleted = run_tombstone(message, client=client)
        return {"tenant_id": message.tenant, "tombstoned": True, "indexes_deleted": deleted}

    result = run_reconcile(message, client=client)
    if result.dropped:
        logger.info(
            "Dropped a reconcile message",
            extra={
                "family": family.value,
                "tenant_id": message.tenant,
                "reason": "tombstoned" if result.row is not None else "no row",
            },
        )
        return {"tenant_id": message.tenant, "dropped": True}

    if metrics is not None:
        _publish_metrics(result, metrics)
    if result.pending_schemas:
        raise PendingSchemasError(
            f"The block catalog of {message.tenant} could not be read; the {family.value} "
            f"index keeps its baseline and the message is retried: "
            f"{result.row.error if result.row else ''}"
        )
    if result.refused_creation:
        # No index exists, so there is nothing to announce. The row says
        # ``refused-capacity`` and the alarm is up; the next sweep finishes the job.
        logger.error(
            "The capacity guard refused to create a content index",
            extra={
                "family": family.value,
                "tenant_id": message.tenant,
                "error": result.row.error if result.row else None,
            },
        )
        return {"tenant_id": message.tenant, "created": False, "refused_capacity": True}

    if not result.reconciled:  # pragma: no cover - every branch above returned
        raise _fail(
            f"A run for {message.tenant} neither completed nor said why.",
            "CONTENT_INDEX_INCOMPLETE",
        )
    _publish_reconciled(message, result)
    logger.info(
        "Reconciled a content index",
        extra={
            "family": family.value,
            "tenant_id": message.tenant,
            "trigger": message.trigger,
            "index_created": result.created,
            "state": result.row.state.value if result.row else None,
            "loops": result.loops,
            "added": len(result.added_paths),
            "ready": len(result.ready_paths),
        },
    )
    return {
        "tenant_id": message.tenant,
        "created": result.created,
        "revision": result.row.revision if result.row else 0,
        "paths_added": list(result.added_paths),
        "paths_ready": list(result.ready_paths),
    }
