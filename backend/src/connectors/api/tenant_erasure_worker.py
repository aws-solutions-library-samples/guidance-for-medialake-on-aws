"""Connectors tenant erasure: the connectors domain's subscriber to the tenant cascade delete.

When a tenant deletion is approved, the tenants domain publishes
``media-lake.tenants`` / ``TenantDeletionRequested``. This worker erases what the connectors
domain holds for that tenant and acknowledges with ``TenantDataErased``
(``domain="connectors"``) so audit's erasure verification can confirm completion.

**Runtime resources first.** A connector is more than rows: its ingestion queue and
dead-letter queue, IAM role, worker function, event source mappings, rule, schedules and
alarm keep running (and the queue-stats sampler keeps emitting ``connector.queue_stats`` for
it) until somebody deletes them. For every connector of the tenant, deleted ones included,
the worker runs the same teardown ``DELETE /connectors/{id}`` runs
(``routes.manage_connectors.teardown_connector_runtime``), then removes the connector's own
rows. A resource the teardown could not delete keeps its registry record so the uninstall
sweeper still finds it, and the worker then fails the record instead of acknowledging: an
erasure is never reported with a live resource left behind.

**The type's own cleanup first.** For a connector whose type declares ``cleanup`` (a Box
connector removes its webhooks from the customer's Box account), the worker runs it, as
``DELETE /connectors/{id}`` does, before the teardown and while the connector's credentials
exist (``routes.manage_connectors.cleanup_for_erasure``). A transient failure is retried; a
cleanup that still fails (the credential was revoked, the remote side is already gone) logs
a WARNING with the connector id and the erasure goes on, so it never blocks forever.

**A create still provisioning.** The teardown does not delete under a run that is building
resources: it requeues the message with a delay until the run ends (a run with no update for
15 minutes is dead and is torn down as it is). A run that outlives the check stops itself:
each step is a write on the connector's row, which is refused once the row is gone, and the
run then deletes what it built (``provisioning_flow.ConnectorErased``).

**Never the customer's storage.** The teardown removes only Media Lake's own configuration
from a connector's bucket (its tier rules and upload CORS rule),
exactly as a connector delete does. No object in a connector bucket is read, listed or
deleted, and the assets the connector catalogued are the assets domain's to erase.

**Rows.** Then every row of the tenant in the connectors table (the storage registries and
runtime-registry records included) and in the human-review table, found by key prefix a page
at a time with the position saved in a checkpoint row (``shared_utilities.tenant_erasure``).
The sync-job table is keyed by job id, not tenant, so its rows are found per connector
through its connector index (``GSI1``) and deleted, with the job's failure and run rows
under the same ``JOB#`` partition, before the connector's own rows go: the connector ids
come from those rows, so a continuation must still find them. **A sync still running is ended
first**: the eraser cancels it, cancels its S3 Batch job and deletes its per-sync intake
Lambda, which holds a reserved concurrency that would otherwise block every later sync in the
account (``api/sync_job_eraser.py``). The eraser runs a second time once the connector's rows
are gone, for a sync engine that was starting during the first call.

This module ships in the API bundle and on the API function's execution role, like the
provisioning worker: the role already holds every grant the teardown needs, and a second
role would only copy that list. When the invocation runs short of time the same event is
queued again and the work continues; teardown is idempotent, so repeating it is safe. The
``default`` tenant is never erased.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key
from domain import provisioning as run_state
from domain.events import TenantDataErased
from domain.keys import connector_pk, tenant_gsi1pk
from shared_utilities import tenant_erasure

from handler import provisioner, repository
from provisioning_flow import _deregister_connector_schedule
from routes.manage_connectors import cleanup_for_erasure, teardown_connector_runtime

logger = Logger()
tracer = Tracer()
metrics = Metrics()

__all__ = ["handler"]

#: Seconds kept back from the invocation for the requeue and the ack.
_MARGIN_SECONDS = 60.0


#: What a cleanup call may take (``delete_cleanup.REQUEST_BUDGET_SECONDS``) and the margin
#: kept after it for the requeue and the ack.
_CLEANUP_CALL_SECONDS = 25.0
#: How long an erasure waits before it looks again at a connector still being created.
CREATE_WAIT_SECONDS = 60


class ConnectorTeardownIncomplete(RuntimeError):
    """Some runtime resources of a connector could not be deleted."""


class ConnectorCreateInFlight(RuntimeError):
    """A connector's create is still provisioning: tearing it down now would race it."""


def _count(name: str, value: int = 1) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


def _connector_ids(tenant_id: str) -> list[str]:
    """Every connector id of the tenant, deleted ones included (GSI1, a tenant's own partition)."""
    table = repository._connectors_table  # noqa: SLF001 - the repository owns the table handle
    ids: list[str] = []
    kwargs: dict[str, Any] = {
        "IndexName": "GSI1",
        "KeyConditionExpression": Key("GSI1PK").eq(tenant_gsi1pk(tenant_id)),
    }
    while True:
        page = table.query(**kwargs)
        for row in page.get("Items", []):
            if row.get("SK") == "INFO" and row.get("connector_id"):
                ids.append(str(row["connector_id"]))
        if not page.get("LastEvaluatedKey"):
            return sorted(set(ids))
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _delete_partition(tenant_id: str, connector_id: str) -> int:
    """Delete every row under the connector's own partition (INFO, sources, state, ...)."""
    table = repository._connectors_table  # noqa: SLF001
    pk = connector_pk(tenant_id, connector_id)
    deleted = 0
    while True:
        page = table.query(
            KeyConditionExpression=Key("PK").eq(pk),
            ProjectionExpression="PK, SK",
            ConsistentRead=True,
        )
        rows = page.get("Items", [])
        if not rows:
            return deleted
        with table.batch_writer() as batch:
            for row in rows:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
        deleted += len(rows)
    return deleted


def _delete_sync_jobs(connector_id: str) -> int:
    """End one connector's running syncs and delete its sync-job rows (the sync-job eraser).

    The API role this worker shares only queues work and updates job rows, so the delete
    runs on the eraser's own role (``sync_job_eraser``). No function configured (a local
    run) deletes nothing; a failed invocation raises, so the erasure is not acknowledged.
    """
    name = os.environ.get("SYNC_JOB_ERASER_FUNCTION", "")
    if not name:
        return 0
    response = boto3.client("lambda").invoke(
        FunctionName=name,
        InvocationType="RequestResponse",
        Payload=json.dumps({"connectorId": connector_id}).encode(),
    )
    payload = json.loads(response["Payload"].read() or b"{}")
    if response.get("FunctionError") or "deleted" not in payload:
        raise ConnectorTeardownIncomplete(
            f"connector {connector_id}: the sync-job eraser failed: {payload}"
        )
    return int(payload["deleted"])


def _note_registry_records_left(tenant_id: str) -> None:
    """Warn about runtime-registry records still naming a connector resource.

    After every live connector is torn down, a record left here names a resource an
    earlier connector delete could not remove. The rows are about to go with the tenant, so
    the count is logged and metered: an operator can then look for what they named.
    """
    table = repository._connectors_table  # noqa: SLF001
    page = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant_id}")
        & Key("SK").begins_with("RESOURCE#connectors#"),
        ProjectionExpression="SK",
    )
    left = [row["SK"] for row in page.get("Items", [])]
    if left:
        logger.warning(
            "Runtime-registry records remain for a deleted tenant's connectors",
            extra={"tenant_id": tenant_id, "count": len(left), "records": left[:20]},
        )
        _count("TenantConnectorRegistryRecordsLeft", len(left))


def teardown_tenant_connectors(tenant_id: str, time_left: Callable[[], float]) -> tuple[int, bool]:
    """Tear down each connector of the tenant and delete its partition.

    Returns ``(connectors_torn_down, complete)``; ``complete`` is ``False`` when time ran
    out. Raises :class:`ConnectorTeardownIncomplete` when a resource could not be deleted.
    """
    torn_down = 0
    for connector_id in _connector_ids(tenant_id):
        if time_left() < _MARGIN_SECONDS:
            return torn_down, False
        item = repository.get_connector(connector_id, tenant_id)
        if item:
            # A create still provisioning builds resources one step at a time. Wait for it
            # (it ends within its five-minute limit) rather than delete under it; a run
            # that has made no progress for 15 minutes is dead and is torn down as it is.
            # A run that outlives this check stops itself at its next step, once the
            # connector's row is gone (``provisioning_flow.ConnectorErased``).
            if run_state.is_running(item) and not run_state.is_stalled(item, datetime.now(UTC)):
                raise ConnectorCreateInFlight(connector_id)
            # The type's own cleanup first (a Box connector's webhooks in the customer's
            # account), while its credentials still exist. It never blocks the erasure: a
            # failure is a WARNING and the teardown goes on.
            if not cleanup_for_erasure(
                item,
                time_left=time_left,
                min_seconds=_MARGIN_SECONDS + _CLEANUP_CALL_SECONDS,
            ):
                return torn_down, False
            retained = teardown_connector_runtime(tenant_id, connector_id, item)
            if retained:
                raise ConnectorTeardownIncomplete(
                    f"connector {connector_id}: could not delete {sorted(r[1] for r in retained)}"
                )
            # The scheduled full sync is removed separately by a connector delete.
            provisioner.remove_scheduled_sync(connector_id)
            _deregister_connector_schedule(tenant_id=tenant_id, connector_id=connector_id)
        # Ends the connector's running syncs (cancels them, deletes their intake
        # functions) and deletes their rows, before the connector rows that name them.
        _delete_sync_jobs(connector_id)
        _delete_partition(tenant_id, connector_id)
        # A sync engine that was starting during the first call has now seen the connector
        # gone and stops itself; this call releases anything it created in between.
        _delete_sync_jobs(connector_id)
        torn_down += 1
    return torn_down, True


def _erase(tenant_id: str, time_left: Callable[[], float]) -> tuple[int, int, bool]:
    """Erase the tenant; return ``(connectors_torn_down, rows_deleted, complete)``."""
    torn_down, complete = teardown_tenant_connectors(tenant_id, time_left)
    if not complete:
        return torn_down, 0, False
    _note_registry_records_left(tenant_id)
    rows = 0
    tables = [repository._connectors_table]  # noqa: SLF001
    if repository._human_review_table is not None:  # noqa: SLF001
        tables.append(repository._human_review_table)  # noqa: SLF001
    for table in tables:
        result = tenant_erasure.erase_tenant_rows(
            table, tenant_id, time_left=time_left, margin_seconds=_MARGIN_SECONDS
        )
        rows += result.total_deleted
        if not result.complete:
            return torn_down, rows, False
    return torn_down, rows, True


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """SQS batch of EventBridge envelopes; answers ``batchItemFailures``."""

    def time_left() -> float:
        return context.get_remaining_time_in_millis() / 1000

    def handle(envelope: dict[str, Any], body: str) -> None:
        request = tenant_erasure.deletion_request(envelope)
        if request is None:
            _count("TenantErasureSkipped")
            return
        try:
            torn_down, rows, complete = _erase(request.tenant_id, time_left)
        except ConnectorCreateInFlight as waiting:
            # Look again shortly, on a fresh message (the receive count starts over).
            logger.info(
                "A connector is still being created; the erasure waits for it",
                extra={"tenant_id": request.tenant_id, "connector_id": str(waiting)},
            )
            tenant_erasure.requeue_message(
                os.environ.get("ERASURE_QUEUE_URL", ""), body, delay_seconds=CREATE_WAIT_SECONDS
            )
            _count("TenantErasureWaitingForCreate")
            return
        _count("TenantConnectorsTornDown", torn_down)
        _count("TenantConnectorRowsErased", rows)
        if not complete:
            tenant_erasure.requeue_message(os.environ.get("ERASURE_QUEUE_URL", ""), body)
            _count("TenantErasureContinued")
            return
        logger.info(
            "Erased the connectors domain's data for a deleted tenant",
            extra={"tenant_id": request.tenant_id, "connectors": torn_down, "rows": rows},
        )
        tenant_erasure.publish_ack(
            TenantDataErased(
                tenant_id=request.tenant_id,
                connectors_torn_down=torn_down,
                items_deleted=rows,
                erasure_contract_version=request.contract_version,
            )
        )

    return tenant_erasure.run_batch(
        event, handle, on_malformed=lambda: _count("MalformedRecordsDropped")
    )
