"""The reconcile job: deadlines, probes, metrics and orphans.

Every 15 minutes (``ModelRuntimeStack``'s ``modelctl-reconcile`` rule, input
``{"action": "reconcile"}``) and on demand it:

1. queries ``status-index`` with :meth:`RuntimeTable.due` for every nonterminal status
   of the table below and runs the action for each item past its deadline:

   ============================  ==================================================
   Deployment ``waiting_for_artifacts``  follow the artifact's outcome
   Deployment ``provisioning``/``updating``  driver ``observe``; finish or retry
   Deployment ``waiting_for_capacity``  retry with capacity backoff
   Deployment ``draining``         continue the removal
   Deployment ``cleanup_pending``  retry the driver ``delete`` (1 h, then every 6 h)
   Rollout ``running``/``baking``  abort, including the deadline cleanup
   Rollout ``aborting``/``rolling_back``  ``rollback_failed`` with an alarm
   ============================  ==================================================

   ``cleanup_abandoned`` and ``rollback_failed`` carry no deadline, so the
   status index never returns them and nothing here can touch them;
2. probes every ``ready`` Deployment (from ``location-index``): missing or unhealthy →
   ``failed RESOURCE_MISSING`` with an alarm metric; the same pass runs an upgrade's
   deferred cleanup once its drain window has passed;
3. publishes the gauges the alarms watch: Deployments by status, ``rollback_failed``
   Rollouts, ``cleanup_pending`` and ``RESOURCE_MISSING`` Deployments;
4. lists ``{prefix}-{env}-model-*`` endpoints through each driver's cleanup adapter and
   reports every one without a table item as ``ModelOrphanFound``.

**Orphans are reported, never deleted, for now.** Deletion would need
``models.runtime.reconcile_delete_orphans`` (off by default) plus the ownership-tag,
CloudFormation-tag, table-item and registry-row guards, a 24 h grace and a per-run cap;
none of that is implemented here, so there is no code path that deletes one.

One item's failure never stops the run: a locked Model is skipped (the next run retries)
and any other error is logged and counted.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger

from ...driver_registry import DriverEntry
from ...drivers.base import RuntimeDriver
from ...errors import ErrorCode, StateError
from ...state.entities import Rollout
from ...state.enums import DeploymentStatus, ItemKind, RolloutStatus
from .dispatcher import Dispatcher
from .ports import ACTOR_RECONCILE, Metric

__all__ = ["ReconcileReport", "Reconciler"]

logger = Logger(child=True)

DS = DeploymentStatus
RS = RolloutStatus


@dataclass
class ReconcileReport:
    acted: Counter[str] = field(default_factory=Counter)
    skipped_locked: int = 0
    errors: int = 0
    orphans: list[str] = field(default_factory=list)
    orphan_scan: str = "ok"  # ok | failed | unsupported

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "action": "reconcile",
            "acted": dict(self.acted),
            "skippedLocked": self.skipped_locked,
            "errors": self.errors,
            "orphans": list(self.orphans),
            "orphanScan": self.orphan_scan,
        }


class Reconciler:
    """Runs the reconcile table against the dispatcher's locked steps."""

    def __init__(
        self,
        dispatcher: Dispatcher,
        *,
        orphan_drivers: Callable[[], Iterable[tuple[DriverEntry, RuntimeDriver]]] = tuple,
    ) -> None:
        self._d = dispatcher
        self._orphan_drivers = orphan_drivers

    @property
    def orphan_prefix(self) -> str:
        loc = self._d.location
        return f"{loc.resource_prefix}-{loc.environment}-model-"

    def run(self) -> ReconcileReport:
        report = ReconcileReport()
        d, now, actor = self._d, self._d.now(), ACTOR_RECONCILE
        deployment_steps: list[tuple[DeploymentStatus, Callable[..., Any]]] = [
            (DS.WAITING_FOR_ARTIFACTS, d.advance_install),
            (DS.PROVISIONING, d.resume_provisioning),
            (DS.UPDATING, d.resume_provisioning),
            (DS.WAITING_FOR_CAPACITY, d.retry),
            (DS.DRAINING, d.continue_removal),
            (DS.CLEANUP_PENDING, d.continue_removal),
        ]
        for status, step in deployment_steps:
            for row in d.table.due(ItemKind.DEPLOYMENT, status.value, now=now):
                key = f"deployment:{status.value}"
                self._run(report, key, step, row["installation_id"], row["deployment_id"], actor)
        # A replica whose cleanup was not verified keeps its Version removing;
        # SK = REPLICA#<version>#<profile>#<locationId>.
        for row in d.table.due(ItemKind.ARTIFACT_REPLICA, "cleanup_pending", now=now):
            version = str(row["SK"]).split("#")[1]
            self._run(
                report,
                "replica:cleanup_pending",
                d.retry_version_removal,
                row["installation_id"],
                version,
                actor,
            )
        rollout_steps: list[tuple[RolloutStatus, Callable[..., Any]]] = [
            (RS.RUNNING, d.rollout_deadline),
            (RS.BAKING, d.rollout_deadline),
            (RS.ABORTING, d.rollout_bound_passed),
            (RS.ROLLING_BACK, d.rollout_bound_passed),
        ]
        for status, step in rollout_steps:
            for row in d.table.due(ItemKind.ROLLOUT, status.value, now=now):
                key = f"rollout:{status.value}"
                self._run(report, key, step, row["installation_id"], row["rollout_id"], actor)
        # An uninstall whose command was lost: the model is removing and a member that
        # no other step acts on is left. The status index holds only items with a deadline,
        # so the members are found from the Deployment rows.
        settled = {
            DS.READY.value,
            DS.REMOVED.value,
            DS.DRAINING.value,
            DS.CLEANUP_PENDING.value,
            DS.CLEANUP_ABANDONED.value,
        }
        stranded = sorted(
            {
                str(r["installation_id"])
                for r in self._deployment_rows()
                if r.get("status") not in settled
            }
        )
        for iid in stranded:
            self._run(
                report,
                "model:removing",
                lambda i, _item, actor: d.resume_uninstall(i, actor=actor),
                iid,
                iid,
                actor,
            )
        # A baking wave over its error-rate threshold aborts before its bake ends.
        for row in d.table.with_status(ItemKind.ROLLOUT, RS.BAKING.value):
            self._run(
                report,
                "rollout:error-rate",
                d.check_error_rate,
                row["installation_id"],
                row["rollout_id"],
                actor,
            )
        # An open upgrade whose wave has a member it has not started (its artifacts, a
        # location replica, were pending when the command ran): start it now.
        for row in d.table.with_status(ItemKind.ROLLOUT, RS.RUNNING.value):
            self._run(
                report,
                "rollout:continue",
                d.continue_rollout,
                row["installation_id"],
                row["rollout_id"],
                actor,
            )
        # A provisioning Deployment that is not due yet is observed too. A driver with no
        # state-change event (lambda-container, whose function becomes Active minutes
        # after CreateFunction) would otherwise finish only at its deadline.
        # A draining one too: the driver may report it idle before its in-flight bound.
        # An updating one too: a location endpoint's state event does not reach home, so
        # an upgrade there would otherwise finish only at its deadline (found in release testing).
        for observed in (DS.PROVISIONING, DS.UPDATING, DS.DRAINING):
            acted = {
                r["deployment_id"]
                for r in d.table.due(ItemKind.DEPLOYMENT, observed.value, now=now)
            }
            for row in d.table.with_status(ItemKind.DEPLOYMENT, observed.value):
                if row["deployment_id"] not in acted:
                    self._run(
                        report,
                        f"deployment:observe-{observed.value}",
                        d.observe_deployment,
                        row["installation_id"],
                        row["deployment_id"],
                        actor,
                    )
        rows = self._deployment_rows()
        for row in rows:
            if row.get("status") == DS.READY.value:
                self._run(
                    report,
                    "deployment:probe",
                    d.probe,
                    row["installation_id"],
                    row["deployment_id"],
                    actor,
                )
        self._publish_metrics(self._deployment_rows())
        self._report_orphans(report)
        self._d.metrics.flush()
        logger.info("reconcile finished", extra=report.as_dict())
        return report

    def _run(
        self,
        report: ReconcileReport,
        key: str,
        step: Callable[..., Any],
        iid: str,
        item_id: str,
        actor: str,
    ) -> None:
        try:
            step(iid, item_id, actor=actor)
        except StateError as exc:
            if exc.code == ErrorCode.MODEL_LOCKED:
                report.skipped_locked += 1
                return
            report.errors += 1
            logger.exception("reconcile step refused", extra={"step": key, "item_id": item_id})
            return
        except Exception:  # noqa: BLE001 — one item must not stop the run; logged and counted
            report.errors += 1
            logger.exception("reconcile step failed", extra={"step": key, "item_id": item_id})
            return
        report.acted[key] += 1

    def _deployment_rows(self) -> list[dict[str, Any]]:
        """Home's Deployments, and with remote drivers every satellite location's."""
        ids = [self._d.location.location_id]
        if self._d.has_remote_drivers:
            ids += [
                loc.location_id
                for loc in self._d.table.list_locations()
                if loc.location_id not in ids and loc.satellite_ref is not None
            ]
        rows: list[dict[str, Any]] = []
        for location_id in ids:
            rows.extend(self._d.table.at_location(location_id, ItemKind.DEPLOYMENT))
        return rows

    def _publish_metrics(self, rows: list[dict[str, Any]]) -> None:
        metrics = self._d.metrics
        by_status = Counter(r.get("status") for r in rows)
        for status in DS:
            if status != DS.REMOVED:
                metrics.put(
                    Metric.DEPLOYMENTS,
                    by_status.get(status.value, 0),
                    dimensions={"status": status.value},
                )
        metrics.put(Metric.CLEANUP_PENDING, by_status.get(DS.CLEANUP_PENDING.value, 0))
        missing = sum(
            1
            for r in rows
            if r.get("status") == DS.FAILED.value
            and r.get("error_code") == ErrorCode.RESOURCE_MISSING.value
        )
        metrics.put(Metric.RESOURCE_MISSING, missing)
        now = self._d.now()
        metrics.put(Metric.FAILED_STALE, _aged(rows, DS.FAILED, now, _FAILED_ALARM_AGE))
        metrics.put(
            Metric.CAPACITY_STALE,
            _aged(rows, DS.WAITING_FOR_CAPACITY, now, _CAPACITY_ALARM_AGE),
        )
        metrics.put(Metric.PAST_DEADLINE, _past_deadline(rows, now))
        # Liveness: the alarm fires when this stops arriving.
        metrics.put(Metric.RECONCILE_RUNS, 1)
        installations = sorted({r["installation_id"] for r in rows})
        rollouts: list[Rollout] = []
        for iid in installations:
            rollouts += self._d.table.read_model(iid).rollouts
        metrics.put(
            Metric.ROLLBACK_FAILED, sum(1 for r in rollouts if r.status == RS.ROLLBACK_FAILED)
        )

    def _report_orphans(self, report: ReconcileReport) -> None:
        prefix = self.orphan_prefix
        supported = False
        try:
            for entry, driver in self._orphan_drivers():
                names = driver.cleanup.list_names(prefix)
                if names is None:
                    continue
                supported = True
                for name in names:
                    if self._d.table.deployment_for_endpoint(name) is not None:
                        continue
                    report.orphans.append(name)
                    self._d.audit.emit(
                        "ModelOrphanFound",
                        {
                            "actor_id": ACTOR_RECONCILE,
                            "actor_type": "system",
                            "performed_by": ACTOR_RECONCILE,
                            "location_id": self._d.location.location_id,
                            "driver_id": entry.id,
                            "driver_version": entry.version,
                            "resource_id": name,
                            "physical_name": name,
                            "action_taken": "reported",
                        },
                    )
        except Exception:  # noqa: BLE001 — fail closed: no report (and never a deletion)
            report.orphan_scan = "failed"
            logger.exception("orphan scan failed; no orphans reported this run")
            return
        report.orphan_scan = "ok" if supported else "unsupported"
        self._d.metrics.put(Metric.ORPHANS_FOUND, len(report.orphans))
        for name in report.orphans:
            logger.warning("ModelOrphanFound", extra={"physical_name": name})


#: Alarm ages.
_FAILED_ALARM_AGE = timedelta(hours=1)
_CAPACITY_ALARM_AGE = timedelta(hours=6)
#: Statuses whose ``deadline_at`` is a bound the work must meet. ``waiting_for_capacity``
#: uses ``deadline_at`` as the next retry time, so passing it is not a breach.
_DEADLINE_BOUND = frozenset(
    {DS.QUEUED, DS.WAITING_FOR_ARTIFACTS, DS.PROVISIONING, DS.UPDATING, DS.DRAINING}
)


def _instant(row: dict[str, Any], *names: str) -> datetime | None:
    for name in names:
        raw = row.get(name)
        if raw:
            try:
                at = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                return at if at.tzinfo else at.replace(tzinfo=UTC)
            except ValueError:
                return None
    return None


def _aged(rows: list[dict[str, Any]], status: DS, now: datetime, age: timedelta) -> int:
    """Rows in ``status`` since longer than ``age`` (``updated_at`` for older rows)."""
    return sum(
        1
        for r in rows
        if r.get("status") == status.value
        and (since := _instant(r, "status_since", "updated_at")) is not None
        and now - since > age
    )


def _past_deadline(rows: list[dict[str, Any]], now: datetime) -> int:
    return sum(
        1
        for r in rows
        if r.get("status") in {d.value for d in _DEADLINE_BOUND}
        and (deadline := _instant(r, "deadline_at")) is not None
        and deadline < now
    )
