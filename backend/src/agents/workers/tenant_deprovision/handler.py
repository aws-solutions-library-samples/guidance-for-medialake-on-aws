"""tenant_deprovision worker Lambda entry point.

The agents half of the tenant deletion cascade. Two triggers: the
``TenantDeletionRequested`` EventBridge rule and the deprovision final-pass
queue. Resolves the tenant id, erases the tenant's agents data in order (marker
first, then partition, run store, invocation cold export, cost cold tier, AgentCore Memory),
and publishes exactly one ``TenantDataErased(domain="agents")`` ack so
the audit verifier can confirm completion (``EXPECTED_ERASURE_DOMAINS``).
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

try:  # pragma: no cover - the Lambda flat-module context
    from logic import build_erased_event, erase_tenant, tenant_id_from_trigger
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from .logic import (  # type: ignore[no-redef]
        build_erased_event,
        erase_tenant,
        tenant_id_from_trigger,
    )

from infra.fabric_repositories import RunRepository, SessionRepository, TenantFabricEraser
from infra.memory_gateway import MemoryGateway
from infra.run_archive import TenantColdEraser
from infra.run_store import RunStore

from shared_utilities import background_middleware
from shared_utilities.events import publish_detail
from shared_utilities.tenant_keys import TENANT_PREFIX
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Cold-tier config (same env names the archivers / purge worker read). When a
# workgroup is unset the cold deletes are skipped — there is no cold tier to
# erase in that environment, and a missing workgroup must not fail the cascade.
_INVOCATIONS_COLD_DATABASE = os.environ.get("INVOCATIONS_COLD_DATABASE", "agents_invocations")
_INVOCATIONS_COLD_TABLE = os.environ.get("INVOCATIONS_COLD_TABLE", "invocations")
_INVOCATIONS_COLD_WORKGROUP = os.environ.get("INVOCATIONS_COLD_WORKGROUP", "")
_INVOCATIONS_COLD_CATALOG = os.environ.get("INVOCATIONS_COLD_CATALOG", "s3tablescatalog")
_COST_COLD_DATABASE = os.environ.get("COST_COLD_DATABASE", "agents_cost")
_COST_COLD_TABLE = os.environ.get("COST_COLD_TABLE", "cost_facts")
_COST_COLD_WORKGROUP = os.environ.get("COST_COLD_WORKGROUP", "")
_COST_COLD_CATALOG = os.environ.get("COST_COLD_CATALOG", "s3tablescatalog")

_run_repo: RunRepository | None = None
_run_store: RunStore | None = None
_memory: MemoryGateway | None = None
_fabric_eraser: TenantFabricEraser | None = None


def _repo() -> RunRepository:
    global _run_repo
    if _run_repo is None:
        _run_repo = RunRepository()
    return _run_repo


def _store() -> RunStore:
    global _run_store
    if _run_store is None:
        _run_store = RunStore()
    return _run_store


def _memory_gateway() -> MemoryGateway:
    global _memory
    if _memory is None:
        _memory = MemoryGateway()
    return _memory


def _eraser() -> TenantFabricEraser:
    """The DynamoDB partition eraser, sharing the run repo (one marker write)."""
    global _fabric_eraser
    if _fabric_eraser is None:
        _fabric_eraser = TenantFabricEraser(
            run_repository=_repo(), session_repository=SessionRepository()
        )
    return _fabric_eraser


class _Eraser:
    """The real erasure adapter: one DynamoDB/S3/Athena/Memory call per step.

    Every step is wired to a committed repository:

    * ``put_marker`` / ``delete_partition`` — the ``TenantFabricEraser`` writes
      the ``ERASED#`` marker and deletes every Fabric row of the tenant
      (run partitions, sessions/messages, prefs, registry/policy/outbox/
      idempotency) with tenant-scoped Queries + BatchWrite, never a scan.
    * ``delete_run_store`` — deletes the ``agent-runs/{tenant}/`` S3 prefix.
    * ``delete_invocation_archive`` / ``delete_cost_cold_tier`` — the per-tenant Athena
      ``DELETE WHERE tenant_id = <literal>`` on each cold table, run only when a
      workgroup is configured (otherwise the environment has no cold tier and the
      step is a safe no-op returning 0).
    * ``delete_memory`` — deletes every AgentCore Memory event for each of the
      tenant's actors, enumerated from its sessions.

    A delete returns a row/object count; the cold deletes return 1 (one DELETE
    statement per table ran) or 0 (skipped — no workgroup). All idempotent.
    """

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._actors: list[dict[str, str]] = []

    def put_marker(self, tenant_id: str) -> None:
        # The eraser writes the marker itself as its first act (ordering is load
        # bearing), so here we only ensure it exists before the deletes. The
        # partition delete below preserves the marker row.
        _repo().put_erased_marker(tenant_id, created_at=utc_iso())

    def delete_partition(self, tenant_id: str) -> int:
        # Capture the tenant's actors FIRST — they are enumerated from the
        # tenant's sessions, which this same call then deletes, so the memory
        # step (step 5) must read them before they are gone.
        self._actors = _eraser().actors(tenant_id)
        # Delete every Fabric DynamoDB row of the tenant via tenant-scoped Queries
        # (never a scan). The eraser re-writes the marker first and keeps it; the
        # returned run-row count is what the ack reports as ``runs_deleted``.
        counts = _eraser().erase(tenant_id)
        self._counts = counts
        # Report the run rows deleted (the ack's ``runs_deleted``); session and
        # tenant rows are folded in so nothing is silently uncounted.
        return (
            counts.get("run_rows", 0) + counts.get("session_rows", 0) + counts.get("tenant_rows", 0)
        )

    def delete_run_store(self, tenant_id: str) -> int:
        store = _store()
        s3 = store.s3
        bucket = store._bucket  # noqa: SLF001
        prefix = f"agent-runs/{tenant_id}/"
        deleted = 0
        continuation: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
            if continuation:
                kwargs["ContinuationToken"] = continuation
            resp = s3.list_objects_v2(**kwargs)
            contents = resp.get("Contents", [])
            if contents:
                s3.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": obj["Key"]} for obj in contents]},
                )
                deleted += len(contents)
            if not resp.get("IsTruncated"):
                return deleted
            continuation = resp.get("NextContinuationToken")

    def delete_invocation_archive(self, tenant_id: str) -> int:
        # Per-tenant Athena DELETE on the invocation cold export, where every
        # run lands. Skipped (0) when no workgroup is
        # configured — that environment has no cold tier.
        if not _INVOCATIONS_COLD_WORKGROUP:
            return 0
        TenantColdEraser(
            database=_INVOCATIONS_COLD_DATABASE,
            table=_INVOCATIONS_COLD_TABLE,
            workgroup=_INVOCATIONS_COLD_WORKGROUP,
            catalog=_INVOCATIONS_COLD_CATALOG,
        ).delete_tenant(tenant_id)
        return 1

    def delete_cost_cold_tier(self, tenant_id: str) -> int:
        # Per-tenant Athena DELETE on the cost cold tier. Skipped (0) when
        # no workgroup is configured.
        if not _COST_COLD_WORKGROUP:
            return 0
        TenantColdEraser(
            database=_COST_COLD_DATABASE,
            table=_COST_COLD_TABLE,
            workgroup=_COST_COLD_WORKGROUP,
            catalog=_COST_COLD_CATALOG,
        ).delete_tenant(tenant_id)
        return 1

    def delete_memory(self, tenant_id: str) -> int:
        # Delete AgentCore Memory events for every actor of the tenant.
        # The actors were captured in delete_partition BEFORE the sessions they
        # come from were deleted; fall back to a fresh enumeration if this step
        # is somehow reached first (idempotent redelivery).
        gateway = _memory_gateway()
        actors = self._actors or _eraser().actors(tenant_id)
        deleted = 0
        for actor in actors:
            deleted += gateway.delete_actor_events(tenant_id, actor["user_id"])
        return deleted


def _erase(tenant_id: str) -> dict[str, Any]:
    """Erase one tenant and return the ack event to publish."""
    result = erase_tenant(tenant_id, eraser=_Eraser())
    return result.event


class AckNotPublishedError(RuntimeError):
    """The bus did not accept the ``TenantDataErased`` acknowledgement."""


def _publish(event: dict[str, Any]) -> None:
    """Publish the ``TenantDataErased`` ack through the shared publisher (EventsV2 bus).

    Raises when the bus does not accept it, so the record fails and is redelivered:
    an erasure whose acknowledgement never reaches the audit verifier would leave
    the tenant unverified with nothing to say why.
    """
    detail = dict(event["detail"])
    event_id = publish_detail(
        event["source"],
        event["detail-type"],
        detail,
        tenant_id=str(detail.get("tenant_id") or ""),
    )
    if event_id is None:
        raise AckNotPublishedError(
            f"TenantDataErased (domain=agents) for tenant {detail.get('tenant_id')} "
            "was not accepted by the event bus"
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Erase the tenant's agents data and ack.

    Two triggers: ``TenantDeletionRequested`` from EventBridge (one event), and
    the final-pass queue (SQS ``Records``, each an ``ERASED#`` marker REMOVE),
    which answers a partial batch response.
    """
    if "Records" in event:
        failures: list[dict[str, str]] = []
        for message in event["Records"]:
            try:
                _erase_one(message)
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "Final-pass erasure failed; the queue will redeliver",
                    extra={"message_id": message.get("messageId"), "error": str(exc)},
                )
                failures.append({"itemIdentifier": str(message.get("messageId", ""))})
        return {"batchItemFailures": failures}
    return _erase_one(event)


def _erase_one(event: dict[str, Any]) -> dict[str, Any]:
    tenant_id = tenant_id_from_trigger(event)
    logger.info("Erasing tenant agents data", extra={"tenant_id": tenant_id})
    ack = _erase(tenant_id)
    if ack is None:
        # A custom _erase (tests) may return nothing; build the ack from the id.
        ack = build_erased_event(tenant_id, {})
    _publish(ack)
    metrics.add_metric(name="TenantDeprovisioned", unit=MetricUnit.Count, value=1)
    return {"status": "erased", "tenant_id": tenant_id}


# Re-export for callers that key rows by the tenant prefix.
__all__ = ["handler", "TENANT_PREFIX"]
