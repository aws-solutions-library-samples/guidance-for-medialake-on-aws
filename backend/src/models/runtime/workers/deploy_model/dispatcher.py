"""The ``deploy_model`` dispatcher.

The worker owns locks, deadlines and status transitions; the driver owns every platform
call. For each Deployment the dispatcher:

1. resolves the registry entry for ``(driverId, driverVersion)`` and refuses one this
   environment may not install (``require_install``), refuses a driver the location does
   not enable, and runs ``driver.validate`` (schema, ``imageKey`` contract/architecture →
   ``IMAGE_CONTRACT_MISMATCH``, capability policy);
2. requires the ArtifactSet's image for the ``imageKey`` to be ``ready``, else the
   Deployment waits in ``waiting_for_artifacts``;
3. holds the Model lock (``MODEL_LOCKED`` → the step is skipped and retried) around every
   transition, and drives the driver's ``plan``/``provision``/``observe``/
   ``build_descriptor``/``upgrade``/``drain``/``delete``/``probe``.

Rollouts are single-home: one wave, one home member. The API creates the
Rollout; the dispatcher advances an open one and creates one only when none is
open. Every status change is audited (:mod:`.ports`).

Public "step" methods (``resume_provisioning``, ``retry``, ``continue_removal``…) take
IDs, lock, re-read and act; the commands, the endpoint-event path and the reconcile job
(:mod:`.reconcile`) all go through them.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from aws_lambda_powertools import Logger

from ...dlc_digests import dlc_parts, load_dlc_digests
from ...driver_registry import DriverEntry, require_install
from ...drivers.base import (
    DeleteResult,
    DeploymentRecord,
    DeploymentSpec,
    Location,
    Observed,
    RegistryRow,
    RuntimeDriver,
    UpgradeResult,
)
from ...errors import DriverError, ErrorCode, PlacementError, RuntimeModelError, StateError
from ...infra.runtime_table import (
    CLEANUP_RETRY_FIRST,
    RemovalOutcome,
    RuntimeTable,
    removal_outcome,
)
from ...state.clock import parse_duration
from ...state.descriptor import refresh_catalog
from ...state.entities import (
    ArtifactReplica,
    ArtifactSet,
    Deployment,
    Model,
    Rollout,
    RolloutWave,
    rollout_deadline_at,
)
from ...state.enums import (
    ArtifactReplicaStatus,
    ArtifactSetStatus,
    DeploymentStatus,
    ImageBuildStatus,
    ModelStatus,
    OnPartialFailure,
    RolloutOperation,
    RolloutStatus,
    VersionStatus,
)
from ...state.identity import new_id
from ...state.status import open_rollout
from .events import Action, DeployCommand, EndpointStateChangeEvent
from .ports import (
    ACTOR_DEPLOY,
    ArtifactStore,
    AuditSink,
    ErrorRateSource,
    Metric,
    MetricsSink,
    NoErrorRates,
    TransferRates,
)

__all__ = [
    "ABORT_BOUND",
    "DEFAULT_PROVISION_TIMEOUT",
    "DriverResolver",
    "Dispatcher",
    "Outcome",
    "capacity_backoff",
]

logger = Logger(child=True)

DS = DeploymentStatus
RS = RolloutStatus

#: ``(driverId, driverVersion)`` → the registry entry and a driver instance.
DriverResolver = Callable[[str, str], tuple[DriverEntry, RuntimeDriver]]


class RemoteDrivers(Protocol):
    """Drivers for Deployments outside home: run in the location's agent."""

    def location(self, location_id: str) -> Location: ...

    def driver(
        self, location_id: str, local: RuntimeDriver, driver_version: str
    ) -> RuntimeDriver: ...

    def account(self, location_id: str) -> str: ...

    def replicate(self, location_id: str, installation_id: str, version: str, profile: str) -> None:
        """Start (or keep) the location's replica of one ready ArtifactSet."""
        ...

    def delete_replica(
        self, location_id: str, bundle_prefix: str, image_digests: list[str]
    ) -> dict[str, Any]:
        """Delete one replica in its location; ``{"empty": True}`` only when nothing is left."""
        ...


#: A driver that reports no deadline gets ``provision_timeout`` + 30 min.
DEFAULT_PROVISION_TIMEOUT = timedelta(minutes=30)
PROVISION_GRACE = timedelta(minutes=30)
#: An ArtifactSet deadline + 15 min for ``waiting_for_artifacts``.
ARTIFACT_GRACE = timedelta(minutes=15)
#: How soon a Deployment waiting for its replica looks again. The replica's own deadline
#: (six hours, the location worker's) is what fails a copy that never finishes.
REPLICA_RECHECK = timedelta(minutes=5)
#: ``aborting`` is bounded by the longest member step it still runs (a cleanup
#: retry, 1 h) + 30 min; past it the Rollout is ``rollback_failed``.
#: A Deployment's ``cleanup_pending`` retry. An endpoint still ``Creating`` cannot be deleted
#: and a Failed or hand-deleted one is resolved within minutes, so waiting the 1 h / 6 h that
#: artifact replicas use left a resolved install pending for hours. Reconcile runs every 15 min.
DEPLOYMENT_CLEANUP_RETRY_FIRST = timedelta(minutes=5)
DEPLOYMENT_CLEANUP_RETRY_LATER = timedelta(minutes=15)
ABORT_BOUND = CLEANUP_RETRY_FIRST + timedelta(minutes=30)
#: The consumer descriptor cache TTL added to the in-flight bound of a drain.
ROUTE_TTL = timedelta(seconds=60)
#: Capacity backoff: 15 min, 30 min, 1 h, … capped at 6 h.
BACKOFF_BASE = timedelta(minutes=15)
BACKOFF_CAP = timedelta(hours=6)

_OPEN_ACTIVE = (RS.RUNNING, RS.BAKING)
#: Every worker actor (``models.deploy_model``, ``models.reconcile``, …) starts with this.
_SYSTEM_PREFIX = "models."
_OPEN_ADVANCING = (RS.RUNNING, RS.BAKING, RS.ABORTING, RS.ROLLING_BACK)
#: Not-ready statuses a Rollout-deadline cleanup deletes; ``updating`` finishes
#: or rolls back instead, and ``draining`` is a removal already under way.
_DEADLINE_CLEANABLE = (
    DS.QUEUED,
    DS.WAITING_FOR_ARTIFACTS,
    DS.PROVISIONING,
    DS.WAITING_FOR_CAPACITY,
    DS.FAILED,
    DS.CLEANUP_PENDING,
)


def capacity_backoff(attempt: int) -> timedelta:
    """The wait before capacity retry ``attempt`` (0-based): 15 min doubling, cap 6 h."""
    if attempt < 0:
        raise ValueError("attempt is 0-based")
    return min(BACKOFF_BASE * (2 ** min(attempt, 16)), BACKOFF_CAP)


def is_capacity_failure(observed: Observed) -> bool:
    """A capacity failure is phase ``failed`` classified ``waiting_for_capacity``."""
    kind = getattr(observed, "failure_kind", None)
    if kind is not None:
        return kind == "waiting_for_capacity"
    return observed.phase == "failed" and (observed.reason or "").startswith("waiting_for_capacity")


#: A Deployment reaching ``ready`` from these statuses is a completed install (an upgrade
#: reaches it from ``updating``).
_FIRST_READY_FROM = frozenset(
    {DS.QUEUED, DS.WAITING_FOR_ARTIFACTS, DS.PROVISIONING, DS.WAITING_FOR_CAPACITY}
)


@dataclass
class Outcome:
    """What one dispatch did, for the Lambda result and the logs."""

    status: str  # ok | ignored | skipped | refused
    action: str
    installation_id: str | None = None
    deployments: dict[str, str] = field(default_factory=dict)
    error_code: str | None = None
    message: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status, "action": self.action}
        if self.installation_id:
            out["installationId"] = self.installation_id
        if self.deployments:
            out["deployments"] = dict(self.deployments)
        if self.error_code:
            out["errorCode"] = self.error_code
        if self.message:
            out["message"] = self.message
        return out


@dataclass(frozen=True)
class _Artifacts:
    state: str  # ready | pending | failed
    image_uri: str = ""
    bundle_uri: str | None = None
    deadline: datetime | None = None
    error_code: str | None = None
    reason: str | None = None


class Dispatcher:
    """Driver dispatch for every Deployment of the home location."""

    def __init__(
        self,
        *,
        table: RuntimeTable,
        resolve_driver: DriverResolver,
        location: Location,
        audit: AuditSink,
        metrics: MetricsSink,
        artifact_store: ArtifactStore,
        clock: Callable[[], datetime],
        experimental_drivers: Collection[str] = (),
        artifacts_bucket: str | None = None,
        lock_ttl: timedelta = timedelta(minutes=15),
        remote: RemoteDrivers | None = None,
        error_rates: ErrorRateSource | None = None,
        transfer_rates: TransferRates | None = None,
    ) -> None:
        self.table = table
        self._resolve = resolve_driver
        self.location = location
        self.audit = audit
        self.metrics = metrics
        self._artifact_store = artifact_store
        self._clock = clock
        self._experimental = tuple(experimental_drivers)
        self._artifacts_bucket = artifacts_bucket
        self._lock_ttl = lock_ttl
        self._remote = remote
        self._error_rates: ErrorRateSource = error_rates or NoErrorRates()
        self._transfer_rates = transfer_rates
        self._owner = f"deploy_model:{uuid.uuid4().hex}"
        self._held: dict[str, int] = {}

    @property
    def environment(self) -> str:
        return self.location.environment

    @property
    def has_remote_drivers(self) -> bool:
        return self._remote is not None

    def _location_of(self, d: Deployment) -> Location:
        """The driver ``Location`` a Deployment runs in: home, or its satellite location."""
        if d.location_id == self.location.location_id or self._remote is None:
            return self.location
        return self._remote.location(d.location_id)

    def _driver_for(self, d: Deployment) -> tuple[DriverEntry, RuntimeDriver]:
        """Home runs the driver itself; any other location runs it in its agent."""
        entry, driver = self._resolve(d.driver_id, d.driver_version)
        if d.location_id == self.location.location_id or self._remote is None:
            return entry, driver
        return entry, self._remote.driver(d.location_id, driver, d.driver_version)

    def now(self) -> datetime:
        return self._clock()

    # ==================================================================
    # Entry points
    # ==================================================================

    def handle_command(self, command: DeployCommand) -> Outcome:
        handlers: dict[Action, Callable[[DeployCommand], Outcome]] = {
            Action.INSTALL: self._cmd_install,
            Action.UPGRADE: self._cmd_upgrade,
            Action.REMOVE: self._cmd_remove,
            Action.UNINSTALL: self._cmd_uninstall,
            Action.DELETE_VERSION: self._cmd_delete_version,
            Action.RETRY: self._cmd_retry,
            Action.ABORT_ROLLOUT: self._cmd_abort_rollout,
            Action.RETRY_ROLLBACK: self._cmd_retry_rollback,
            Action.RECONCILE_ABANDONED: self._cmd_reconcile_abandoned,
            Action.OBSERVE: self._cmd_observe,
        }
        try:
            return handlers[command.action](command)
        except StateError as exc:
            if exc.code == ErrorCode.MODEL_LOCKED:
                return Outcome(
                    "skipped",
                    command.action,
                    command.installation_id,
                    error_code=exc.code.value,
                    message=exc.message,
                )
            if exc.code in (
                ErrorCode.ROLLOUT_IN_PROGRESS,
                ErrorCode.VERSION_IN_USE,
                ErrorCode.NOT_FOUND,
                ErrorCode.UNINSTALL_BLOCKED,
            ):
                return Outcome(
                    "refused",
                    command.action,
                    command.installation_id,
                    error_code=exc.code.value,
                    message=exc.message,
                )
            raise

    def handle_endpoint_event(self, event: EndpointStateChangeEvent) -> Outcome:
        """Fast path: map the endpoint to its Deployment and observe it."""
        name = event.detail.endpoint_name
        row = self.table.deployment_for_endpoint(name)
        if row is None:
            logger.warning(
                "endpoint state change for an endpoint with no table item",
                extra={"endpoint_name": name, "endpoint_status": event.detail.endpoint_status},
            )
            return Outcome("ignored", "endpoint_event", message=f"no Deployment for {name}")
        iid, did = row["installation_id"], row["deployment_id"]
        try:
            status = self.observe_deployment(iid, did, actor=ACTOR_DEPLOY)
        except StateError as exc:
            if exc.code == ErrorCode.MODEL_LOCKED:
                # The reconcile poll picks it up within 15 min.
                return Outcome("skipped", "endpoint_event", iid, error_code=exc.code.value)
            raise
        return Outcome("ok", "endpoint_event", iid, deployments={did: status})

    # ==================================================================
    # Commands
    # ==================================================================

    def _cmd_observe(self, cmd: DeployCommand) -> Outcome:
        """Observe one Deployment now, as an endpoint state-change event would."""
        did = cmd.deployment_id or ""
        status = self.observe_deployment(cmd.installation_id, did, actor=ACTOR_DEPLOY)
        return Outcome("ok", cmd.action, cmd.installation_id, deployments={did: status})

    def _cmd_install(self, cmd: DeployCommand) -> Outcome:
        iid = cmd.installation_id
        with self._locked(iid):
            part = self.table.read_model(iid)
            model = self._model(part.model, iid)
            targets = [
                d
                for d in part.deployments
                if self._named(d, cmd) and d.status in (DS.QUEUED, DS.WAITING_FOR_ARTIFACTS)
            ]
            if not targets:
                return Outcome("ignored", cmd.action, iid, message="no queued Deployment")
            # An add-deployment Rollout provisions its new member like an install.
            open_now = open_rollout(part.rollouts)
            joins = (RolloutOperation.ADD_DEPLOYMENT, RolloutOperation.PLACEMENT)
            operation = (
                open_now.operation
                if open_now is not None and open_now.operation in joins
                else RolloutOperation.INSTALL
            )
            rollout = self._ensure_rollout(
                model,
                part.rollouts,
                operation,
                to_version=model.desired_version,
                preview_id=cmd.preview_id,
                deployment=targets[0],
                locations=[d.location_id for d in targets],
            )
            targets = self._in_wave(rollout, targets)
            if not targets:
                return Outcome("ignored", cmd.action, iid, message="waiting for an earlier wave")
            out = {d.deployment_id: self._advance_install(model, d, rollout).value for d in targets}
            self._refresh(iid)
        return Outcome("ok", cmd.action, iid, deployments=out)

    def _cmd_abort_rollout(self, cmd: DeployCommand) -> Outcome:
        """An administrator's abort: no later wave starts; then the Rollout abort rules."""
        iid, rid = cmd.installation_id, cmd.rollout_id or ""
        actor = cmd.actor or ACTOR_DEPLOY
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            rollout = self.table.get_rollout(iid, rid)
            if rollout is None or rollout.status not in _OPEN_ACTIVE:
                state = rollout.status.value if rollout else "missing"
                return Outcome("ignored", cmd.action, iid, message=f"Rollout {rid} is {state}")
            code, reason = ErrorCode.ROLLOUT_ABORTED.value, "aborted by an administrator"
            if rollout.operation == RolloutOperation.UPGRADE:
                self._abort_upgrade(model, rollout, actor=actor, code=code, reason=reason)
            else:
                self._abort_install(model, rollout, actor=actor, code=code, reason=reason)
            self._refresh(iid)
            current = self.table.get_rollout(iid, rid)
        return Outcome(
            "ok", cmd.action, iid, message=f"Rollout {rid} is {current.status if current else '?'}"
        )

    def _cmd_retry_rollback(self, cmd: DeployCommand) -> Outcome:
        """``rollback_failed`` → ``rolling_back`` again; a success closes ``rolled_back``."""
        iid, rid = cmd.installation_id, cmd.rollout_id or ""
        actor = cmd.actor or ACTOR_DEPLOY
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            rollout = self.table.get_rollout(iid, rid)
            if rollout is None or rollout.status != RS.ROLLBACK_FAILED:
                state = rollout.status.value if rollout else "missing"
                return Outcome("ignored", cmd.action, iid, message=f"Rollout {rid} is {state}")
            rolling = self._rollout_to(
                rollout,
                RS.ROLLING_BACK,
                actor=actor,
                error_code=rollout.error_code,
                reason="the rollback is retried",
                deadline_at=self.now() + ABORT_BOUND,
                expected=(RS.ROLLBACK_FAILED,),
            )
            if rolling.operation != RolloutOperation.UPGRADE:
                part = self.table.read_model(iid)
                for x in self._rollout_members(rolling, part.deployments):
                    d = self._deployment(x.installation_id, x.deployment_id)
                    if d.status not in (DS.REMOVED, DS.CLEANUP_ABANDONED, DS.DRAINING):
                        self._begin_removal(model, d)
            self._continue_rollback(model, rolling, actor=actor)
            self._refresh(iid)
            current = self.table.get_rollout(iid, rid)
        return Outcome(
            "ok", cmd.action, iid, message=f"Rollout {rid} is {current.status if current else '?'}"
        )

    def _cmd_reconcile_abandoned(self, cmd: DeployCommand) -> Outcome:
        """The manual exit: delete again and probe every registry row; clean → removed.

        Anything still found keeps the Deployment ``cleanup_abandoned`` (with ``DEPLOYKEY``
        and the location attachment) and the outcome lists it.
        """
        iid, did = cmd.installation_id, cmd.deployment_id or ""
        actor = cmd.actor or ACTOR_DEPLOY
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            d = self._deployment(iid, did)
            if d.status != DS.CLEANUP_ABANDONED:
                return Outcome("ignored", cmd.action, iid, message=f"{did} is {d.status.value}")
            result = self._delete(model, d)
            if removal_outcome(result) != RemovalOutcome.VERIFIED:
                left = [
                    f"{r.resource_type}:{r.physical_id}" for r in result.remaining_registry_rows
                ]
                self.audit.emit(
                    "ModelCleanupReconcileFailed",
                    {
                        **self._audit_base(actor),
                        "installation_id": iid,
                        "deployment_id": did,
                        "resource_id": did,
                        "remaining": left,
                    },
                )
                return Outcome(
                    "refused",
                    cmd.action,
                    iid,
                    deployments={did: d.status.value},
                    message=f"still present: {', '.join(left) or 'unknown'}",
                )
            removed = self.table.reconcile_abandoned(iid, did, now=self.now(), removed_by=actor)
            self._audit_deployment(d, removed.deployment, actor=actor)
            self.audit.emit(
                "ModelCleanupReconciled",
                {
                    **self._audit_base(actor),
                    "installation_id": iid,
                    "deployment_id": did,
                    "resource_id": did,
                    "released_deploy_key": removed.released_deploy_key,
                },
            )
            self._refresh(iid)
        return Outcome("ok", cmd.action, iid, deployments={did: DS.REMOVED.value})

    def _cmd_retry(self, cmd: DeployCommand) -> Outcome:
        iid = cmd.installation_id
        with self._locked(iid):
            part = self.table.read_model(iid)
            model = self._model(part.model, iid)
            targets = [
                d
                for d in part.deployments
                if self._named(d, cmd) and d.status in (DS.FAILED, DS.WAITING_FOR_CAPACITY)
            ]
            if not targets:
                return Outcome("ignored", cmd.action, iid, message="nothing to retry")
            rollout = self._ensure_rollout(
                model,
                part.rollouts,
                RolloutOperation.INSTALL,
                to_version=model.desired_version,
                preview_id=cmd.preview_id,
                deployment=targets[0],
                locations=[d.location_id for d in targets],
            )
            out = {d.deployment_id: self._retry(model, d, rollout).value for d in targets}
            self._refresh(iid)
        return Outcome("ok", cmd.action, iid, deployments=out)

    def _cmd_upgrade(self, cmd: DeployCommand) -> Outcome:
        iid, to_version = cmd.installation_id, cmd.to_version or ""
        with self._locked(iid):
            part = self.table.read_model(iid)
            model = self._model(part.model, iid)
            version = next((v for v in part.versions if v.version == to_version), None)
            if version is None or version.status != VersionStatus.AVAILABLE:
                raise StateError(ErrorCode.NOT_FOUND, f"version {to_version} is not available")
            # An open rollback_failed (or another operation's) Rollout refuses a new upgrade
            # before anything else is looked at.
            self._compatible_rollout(part.rollouts, RolloutOperation.UPGRADE, to_version)
            targets = [
                d
                for d in part.deployments
                if self._named(d, cmd) and d.status == DS.READY and d.current_version != to_version
            ]
            if not targets:
                return Outcome("ignored", cmd.action, iid, message="no ready Deployment to upgrade")
            rollout = self._ensure_rollout(
                model,
                part.rollouts,
                RolloutOperation.UPGRADE,
                from_version=targets[0].current_version,
                to_version=to_version,
                preview_id=cmd.preview_id,
                deployment=targets[0],
                locations=[d.location_id for d in targets],
            )
            targets = self._in_wave(rollout, targets)
            if not targets:
                return Outcome("ignored", cmd.action, iid, message="waiting for an earlier wave")
            out = {
                d.deployment_id: self._start_upgrade(model, d, to_version, rollout).value
                for d in targets
            }
            self._refresh(iid)
        return Outcome("ok", cmd.action, iid, deployments=out)

    def _cmd_remove(self, cmd: DeployCommand) -> Outcome:
        iid, did = cmd.installation_id, cmd.deployment_id or ""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            d = self._deployment(iid, did)
            status = self._begin_removal(model, d)
            self._refresh(iid)
        return Outcome("ok", cmd.action, iid, deployments={did: status.value})

    def _cmd_uninstall(self, cmd: DeployCommand) -> Outcome:
        iid = cmd.installation_id
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            if model.aggregate_status == ModelStatus.REMOVED:
                return Outcome("ignored", cmd.action, iid, message="already removed")
            if model.aggregate_status != ModelStatus.REMOVING:
                self.table.begin_uninstall(
                    iid, expected_version_token=model.version_token, now=self.now()
                )
                self._audit_model(model, model.aggregate_status, ModelStatus.REMOVING)
            out: dict[str, str] = {}
            for d in self.table.read_model(iid).deployments:
                if d.is_live and d.status != DS.CLEANUP_ABANDONED:
                    out[d.deployment_id] = self._begin_removal(model, d).value
            final = self._continue_uninstall(iid)
        return Outcome("ok", cmd.action, iid, deployments=out, message=final.value)

    def _cmd_delete_version(self, cmd: DeployCommand) -> Outcome:
        iid, version = cmd.installation_id, cmd.to_version or ""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            self._delete_version(model, version)
        return Outcome("ok", cmd.action, iid, message=f"version {version} removed")

    # ==================================================================
    # Steps (locked; used by commands, events and reconcile)
    # ==================================================================

    def observe_deployment(self, iid: str, did: str, *, actor: str) -> str:
        """Endpoint-event path: act on whatever state the Deployment is in."""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            d = self._deployment(iid, did)
            if d.status == DS.PROVISIONING:
                status = self._resume_provisioning(model, d, past_deadline=False, actor=actor)
            elif d.status == DS.UPDATING:
                status = self._resume_upgrade(model, d, actor=actor)
            elif d.status == DS.READY:
                status = self._probe(model, d, actor=actor)
            elif d.status == DS.DRAINING and (
                d.deadline_at is None
                or d.deadline_at <= self.now()
                # A request that failed in the container leaves nothing in flight, but the
                # drain began while it still counted: re-ask the driver on every event.
                or self._in_flight_idle(model, d)
            ):
                # The in-flight bound has passed, or the driver reports no request in flight:
                # remove it now rather than at the next reconcile (the deploy worker's
                # follow-up sends this; see ``handler``).
                status = self._continue_removal(model, d, actor=actor)
            elif d.status == DS.CLEANUP_PENDING:
                # The endpoint finished creating, failed or was deleted: retry the removal now
                # instead of when the retry deadline passes.
                status = self._continue_removal(model, d, actor=actor)
            else:
                status = d.status
            self._refresh(iid)
            return status.value

    def resume_provisioning(self, iid: str, did: str, *, actor: str) -> DeploymentStatus:
        """Reconcile: a ``provisioning``/``updating`` Deployment past its deadline."""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            d = self._deployment(iid, did)
            if d.status == DS.PROVISIONING:
                status = self._resume_provisioning(model, d, past_deadline=True, actor=actor)
            elif d.status == DS.UPDATING:
                status = self._resume_upgrade(model, d, actor=actor)
            else:
                status = d.status
            self._refresh(iid)
            return status

    def advance_install(self, iid: str, did: str, *, actor: str) -> DeploymentStatus:
        """Reconcile: ``waiting_for_artifacts`` past its deadline follows the artifact."""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            d = self._deployment(iid, did)
            if d.status not in (DS.QUEUED, DS.WAITING_FOR_ARTIFACTS):
                return d.status
            rollout = self._open_rollout(iid)
            if (
                rollout is not None
                and rollout.waves
                and d.created_by_rollout_id == rollout.rollout_id
                and not self._in_wave(rollout, [d])
            ):
                # A later wave's member waits for its wave, not just its artifacts:
                # _next_wave advances it when the wave starts (found in release testing).
                return d.status
            status = self._advance_install(model, d, rollout, actor=actor)
            self._refresh(iid)
            return status

    def retry(self, iid: str, did: str, *, actor: str) -> DeploymentStatus:
        """Reconcile: ``waiting_for_capacity`` past its backoff deadline."""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            d = self._deployment(iid, did)
            if d.status != DS.WAITING_FOR_CAPACITY:
                return d.status
            status = self._retry(model, d, self._open_rollout(iid), actor=actor)
            self._refresh(iid)
            return status

    def continue_removal(self, iid: str, did: str, *, actor: str) -> DeploymentStatus:
        """Reconcile: ``draining`` past its bound, or ``cleanup_pending`` due a retry."""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            d = self._deployment(iid, did)
            if d.status not in (DS.DRAINING, DS.CLEANUP_PENDING):
                return d.status
            status = self._continue_removal(model, d, actor=actor)
            self._refresh(iid)
            return status

    def continue_rollout(self, iid: str, rollout_id: str, *, actor: str) -> RolloutStatus:  # noqa: ARG002
        """Reconcile: an open upgrade whose current wave has a member it has not started.

        An upgrade command finds the new version's artifacts pending (a location's replica,
        say) and leaves the member serving; only home's build completion re-sends it. A
        member waiting on a replica would never be upgraded (found in release testing).
        """
        rollout = self.table.get_rollout(iid, rollout_id)
        if (
            rollout is None
            or rollout.status != RS.RUNNING
            or rollout.operation != RolloutOperation.UPGRADE
        ):
            return rollout.status if rollout else RS.ABORTED
        target = rollout.to_version or ""
        part = self.table.read_model(iid)
        waiting = [
            d
            for d in self._in_wave(rollout, self._rollout_members(rollout, part.deployments))
            if d.status == DS.READY and d.current_version != target
        ]
        if not waiting:
            return rollout.status
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            current = self.table.get_rollout(iid, rollout_id)
            if current is None or current.status != RS.RUNNING:
                return current.status if current else RS.ABORTED
            for d in waiting:
                fresh = self._deployment(iid, d.deployment_id)
                if fresh.status == DS.READY and fresh.current_version != target:
                    self._start_upgrade(model, fresh, target, current)
            self._refresh(iid)
            latest = self.table.get_rollout(iid, rollout_id)
            return latest.status if latest else RS.ABORTED

    def resume_uninstall(self, iid: str, *, actor: str) -> ModelStatus:  # noqa: ARG002
        """Reconcile: a ``removing`` model whose uninstall command never ran to the end.

        The API marks the model ``removing`` and hands the command off; a hand-off lost to
        the installation's lock (found in release testing) left a ``failed`` member that no
        other step removes. Members already ``draining`` or ``cleanup_pending`` have their
        own deadline-driven steps and are left to them.
        """
        current = self.table.get_model(iid)
        if current is None or current.aggregate_status != ModelStatus.REMOVING:
            # Most callers are a model with a failed member that is not being removed: no lock.
            return current.aggregate_status if current else ModelStatus.REMOVED
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            if model.aggregate_status != ModelStatus.REMOVING:
                return model.aggregate_status
            waiting = (DS.DRAINING, DS.CLEANUP_PENDING, DS.CLEANUP_ABANDONED)
            for d in self.table.read_model(iid).deployments:
                if d.is_live and d.status not in waiting:
                    self._begin_removal(model, d)
            return self._continue_uninstall(iid)

    def probe(self, iid: str, did: str, *, actor: str) -> DeploymentStatus:
        """Reconcile: a ``ready`` Deployment's resource check and deferred cleanup."""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            d = self._deployment(iid, did)
            if d.status != DS.READY:
                return d.status
            status = self._probe(model, d, actor=actor)
            if status == DS.READY:
                self._run_deferred_cleanup(self._deployment(iid, did))
            self._refresh(iid)
            return status

    def rollout_deadline(self, iid: str, rollout_id: str, *, actor: str) -> RolloutStatus:
        """Reconcile: a ``running``/``baking`` Rollout past its deadline aborts."""
        with self._locked(iid):
            rollout = self.table.get_rollout(iid, rollout_id)
            if rollout is None or rollout.status not in _OPEN_ACTIVE:
                return rollout.status if rollout else RS.ABORTED
            model = self._model(self.table.get_model(iid), iid)
            breach = self._error_rate_breach(rollout)
            if breach is not None:
                status = self._abort_for_error_rate(model, rollout, breach, actor=actor)
                self._refresh(iid)
                return status
            if self._bake_done(rollout):
                # The deadline that woke us is the bake's end: the wave passed.
                self._next_wave(model, rollout, actor=actor)
                self._refresh(iid)
                current = self.table.get_rollout(iid, rollout_id)
                return current.status if current else RS.COMPLETED
            status = self._abort_for_deadline(model, rollout, actor=actor)
            self._refresh(iid)
            return status

    def check_error_rate(self, iid: str, rollout_id: str, *, actor: str) -> RolloutStatus:
        """Reconcile: a baking wave whose error rate passed ``maxErrorRatePct`` aborts now,
        not at the end of its bake."""
        rollout = self.table.get_rollout(iid, rollout_id)
        if rollout is None or rollout.status != RS.BAKING:
            return rollout.status if rollout else RS.ABORTED
        if self._error_rate_breach(rollout) is None:
            return rollout.status
        with self._locked(iid):
            current = self.table.get_rollout(iid, rollout_id)
            if current is None or current.status != RS.BAKING:
                return current.status if current else RS.ABORTED
            breach = self._error_rate_breach(current)
            if breach is None:
                return current.status
            model = self._model(self.table.get_model(iid), iid)
            status = self._abort_for_error_rate(model, current, breach, actor=actor)
            self._refresh(iid)
            return status

    def rollout_bound_passed(self, iid: str, rollout_id: str, *, actor: str) -> RolloutStatus:
        """Reconcile: ``aborting``/``rolling_back`` past its bound → ``rollback_failed``."""
        with self._locked(iid):
            rollout = self.table.get_rollout(iid, rollout_id)
            if rollout is None or rollout.status not in (RS.ABORTING, RS.ROLLING_BACK):
                return rollout.status if rollout else RS.ABORTED
            self._rollout_to(
                rollout,
                RS.ROLLBACK_FAILED,
                actor=actor,
                error_code=rollout.error_code or ErrorCode.DEADLINE_EXCEEDED.value,
                reason=f"still {rollout.status} past its bound; no further automatic step",
            )
            self.metrics.put(Metric.ROLLBACK_FAILED, 1)
            self._refresh(iid)
            return RS.ROLLBACK_FAILED

    # ==================================================================
    # Install
    # ==================================================================

    def _advance_install(
        self,
        model: Model,
        d: Deployment,
        rollout: Rollout | None,
        *,
        actor: str = ACTOR_DEPLOY,
        rebind: bool = False,
    ) -> DeploymentStatus:
        try:
            driver = self._checked_driver(d)
        except RuntimeModelError as exc:
            return self._fail(model, d, exc.code.value, exc.message, actor=actor).status
        art = self._artifacts(model, d, d.desired_version)
        fields = self._rollout_link(d, rollout, rebind=rebind)
        if art.state == "failed":
            return self._fail(
                model,
                d,
                art.error_code or ErrorCode.ARTIFACTS_FAILED.value,
                art.reason,
                actor=actor,
            ).status
        if art.state == "pending":
            d = self._move(
                d,
                to=DS.WAITING_FOR_ARTIFACTS,
                deadline_at=art.deadline,
                reason=art.reason,
                fields=fields,
                actor=actor,
            )
            return d.status
        spec = self._spec(model, d, d.desired_version, art)
        return self._provision(model, d, driver, spec, fields=fields, actor=actor)

    def _provision(
        self,
        model: Model,
        d: Deployment,
        driver: RuntimeDriver,
        spec: DeploymentSpec,
        *,
        fields: Mapping[str, Any] | None = None,
        actor: str,
    ) -> DeploymentStatus:
        """Names written before creation, then ``provision``."""
        try:
            plan = driver.plan(spec, Observed(phase="absent"), self._location_of(d))
        except RuntimeModelError as exc:
            return self._fail(model, d, exc.code.value, exc.message, actor=actor).status
        timeout = int(d.driver_config.get("provision_timeout_seconds") or 0)
        bound = (timedelta(seconds=timeout) if timeout else DEFAULT_PROVISION_TIMEOUT) + (
            PROVISION_GRACE
        )
        d = self._move(
            d,
            to=DS.PROVISIONING,
            deadline_at=self.now() + bound,
            fields={
                **(fields or {}),
                "physical_names": {**d.physical_names, **plan.physical_names},
            },
            actor=actor,
        )
        try:
            result = driver.provision(plan)
        except RuntimeModelError as exc:
            return self._fail(model, d, exc.code.value, exc.message, actor=actor).status
        except Exception as exc:  # noqa: BLE001 — classified from what the platform shows
            return self._provision_raised(model, d, driver, spec, exc, actor=actor)
        deadline_s = getattr(result, "provisioning_deadline_seconds", None)
        if deadline_s:
            d = self._move(
                d,
                to=DS.PROVISIONING,
                deadline_at=self.now() + timedelta(seconds=int(deadline_s)),
                actor=actor,
            )
        return self._observe_provisioning(model, d, driver, spec, past_deadline=False, actor=actor)

    def _provision_raised(
        self,
        model: Model,
        d: Deployment,
        driver: RuntimeDriver,
        spec: DeploymentSpec,
        exc: Exception,
        *,
        actor: str,
    ) -> DeploymentStatus:
        logger.warning(
            "driver provision raised",
            extra={"deployment_id": d.deployment_id, "error": repr(exc)},
        )
        try:
            observed = driver.observe(self._record(d, spec))
        except Exception:  # noqa: BLE001 — the provision error is the one to report
            observed = Observed(phase="failed", reason=str(exc))
        if is_capacity_failure(observed):
            return self._wait_for_capacity(d, observed.reason, actor=actor)
        return self._fail(
            model, d, ErrorCode.PROVISION_FAILED.value, f"provision: {exc}", actor=actor
        ).status

    def _resume_provisioning(
        self, model: Model, d: Deployment, *, past_deadline: bool, actor: str
    ) -> DeploymentStatus:
        try:
            driver = self._checked_driver(d)
        except RuntimeModelError as exc:
            return self._fail(model, d, exc.code.value, exc.message, actor=actor).status
        art = self._artifacts(model, d, d.desired_version)
        spec = self._spec(model, d, d.desired_version, art)
        return self._observe_provisioning(
            model, d, driver, spec, past_deadline=past_deadline, actor=actor
        )

    def _observe_provisioning(
        self,
        model: Model,
        d: Deployment,
        driver: RuntimeDriver,
        spec: DeploymentSpec,
        *,
        past_deadline: bool,
        actor: str,
    ) -> DeploymentStatus:
        """The post-provision steps, from what ``observe`` reports."""
        observed = driver.observe(self._record(d, spec))
        if observed.phase == "ready":
            return self._on_in_service(model, d, driver, spec, observed, actor=actor)
        if is_capacity_failure(observed):
            if getattr(observed, "capacity_stall", False):
                # SageMaker has not failed the endpoint (it keeps trying for about an
                # hour): delete it now, so it cannot come up while the Deployment waits.
                self._delete_stalled(d, driver, spec)
            return self._wait_for_capacity(d, observed.reason, actor=actor)
        if observed.phase == "failed":
            return self._fail(
                model, d, ErrorCode.PROVISION_FAILED.value, observed.reason, actor=actor
            ).status
        if observed.phase == "absent":
            return self._fail(
                model,
                d,
                ErrorCode.PROVISION_FAILED.value,
                "the endpoint is absent after provisioning",
                actor=actor,
            ).status
        if past_deadline:
            return self._fail(
                model,
                d,
                ErrorCode.DEADLINE_EXCEEDED.value,
                f"still {observed.phase} past the provisioning deadline",
                actor=actor,
            ).status
        if observed.reason and observed.reason != d.status_reason and d.status == DS.PROVISIONING:
            # An early status the driver reports ("waiting for a machine since ..."): show it.
            return self._move(d, to=DS.PROVISIONING, reason=observed.reason, actor=actor).status
        return d.status

    def _delete_stalled(self, d: Deployment, driver: RuntimeDriver, spec: DeploymentSpec) -> None:
        """Best effort: the retry deletes whatever is left before it creates again."""
        try:
            driver.delete(self._record(d, spec))
        except Exception as exc:  # noqa: BLE001 — the retry repeats the delete
            logger.warning(
                "stalled endpoint delete raised",
                extra={"deployment_id": d.deployment_id, "error": repr(exc)},
            )

    def _on_in_service(
        self,
        model: Model,
        d: Deployment,
        driver: RuntimeDriver,
        spec: DeploymentSpec,
        observed: Observed,
        *,
        actor: str,
    ) -> DeploymentStatus:
        """The post-InService steps, the descriptor, then ``ready``."""
        record = self._record(d, spec)
        try:
            remaining = driver.plan(spec, observed, self._location_of(d))
            if remaining.steps:
                driver.provision(remaining)
                observed = driver.observe(record)
            descriptor = self._with_transfer_rate(d, driver.build_descriptor(record, observed))
        except RuntimeModelError as exc:
            return self._fail(model, d, exc.code.value, exc.message, actor=actor).status
        except Exception as exc:  # noqa: BLE001 — scaling/alarm failure fails the install
            return self._fail(
                model, d, ErrorCode.PROVISION_FAILED.value, f"post-InService: {exc}", actor=actor
            ).status
        d = self._move(
            d,
            to=DS.READY,
            fields={
                "target_descriptor": descriptor,
                "current_version": spec.version,
                "desired_version": spec.version,
                "capacity_attempts": 0,
            },
            actor=actor,
        )
        self._advance_rollout(model, actor=actor)
        return d.status

    def _wait_for_capacity(
        self, d: Deployment, reason: str | None, *, actor: str
    ) -> DeploymentStatus:
        """Never ``failed`` by itself: retried after the next backoff."""
        attempt = d.capacity_attempts
        d = self._move(
            d,
            to=DS.WAITING_FOR_CAPACITY,
            deadline_at=self.now() + capacity_backoff(attempt),
            reason=reason or "waiting_for_capacity",
            fields={"capacity_attempts": attempt + 1},
            actor=actor,
        )
        return d.status

    def _retry(
        self, model: Model, d: Deployment, rollout: Rollout | None, *, actor: str = ACTOR_DEPLOY
    ) -> DeploymentStatus:
        """Delete the failed endpoint (the driver waits until it is gone),
        then provision again. A ``Failed`` endpoint cannot be updated."""
        try:
            driver = self._checked_driver(d)
        except RuntimeModelError as exc:
            return self._fail(model, d, exc.code.value, exc.message, actor=actor).status
        self._restart_failed_replica(model, d)
        art = self._artifacts(model, d, d.desired_version)
        if art.state != "ready":
            # Still the retry: bind the Deployment to the retry's Rollout now, or that
            # Rollout's wave has no member and never completes (found in release testing).
            return self._advance_install(model, d, rollout, actor=actor, rebind=True)
        spec = self._spec(model, d, d.desired_version, art)
        if self._provisioned_names(driver, spec, d):
            try:
                deleted = driver.delete(self._record(d, spec))
            except Exception as exc:  # noqa: BLE001 — retried after the next backoff
                deleted = None
                logger.warning(
                    "retry delete raised",
                    extra={"deployment_id": d.deployment_id, "error": repr(exc)},
                )
            if deleted is None or deleted.remaining_registry_rows:
                # Never create on top of a partial deletion: try again later.
                if d.status == DS.WAITING_FOR_CAPACITY:
                    return self._move(
                        d,
                        to=DS.WAITING_FOR_CAPACITY,
                        deadline_at=self.now() + capacity_backoff(d.capacity_attempts),
                        reason="retry: the failed endpoint is not deleted yet",
                        actor=actor,
                    ).status
                return d.status
        return self._provision(
            model, d, driver, spec, fields=self._rollout_link(d, rollout, rebind=True), actor=actor
        )

    # ==================================================================
    # Upgrade
    # ==================================================================

    def _start_upgrade(
        self, model: Model, d: Deployment, to_version: str, rollout: Rollout
    ) -> DeploymentStatus:
        actor = ACTOR_DEPLOY
        try:
            driver = self._checked_driver(d)
        except RuntimeModelError as exc:
            self._abort_upgrade(
                model, rollout, actor=actor, code=exc.code.value, reason=exc.message
            )
            return d.status
        art = self._artifacts(model, d, to_version)
        if art.state == "failed":
            self._abort_upgrade(
                model,
                rollout,
                actor=actor,
                code=art.error_code or ErrorCode.ARTIFACTS_FAILED.value,
                reason=art.reason,
            )
            return d.status
        if art.state == "pending":
            # The serving Deployment is untouched; the build's completion re-sends upgrade.
            logger.info("upgrade waits for artifacts", extra={"deployment_id": d.deployment_id})
            return d.status
        to_spec = self._spec(model, d, to_version, art, config=self._version_config(d, to_version))
        from_spec = self._spec(model, d, d.current_version or d.desired_version)
        timeout = int(to_spec.config.get("provision_timeout_seconds") or 0)
        bound = (timedelta(seconds=timeout) if timeout else DEFAULT_PROVISION_TIMEOUT) + (
            PROVISION_GRACE
        )
        d = self._move(
            d,
            to=DS.UPDATING,
            deadline_at=self.now() + bound,
            fields={"desired_version": to_version},
            actor=actor,
        )
        try:
            result = driver.upgrade(self._record(d, from_spec), to_spec)
        except Exception as exc:  # noqa: BLE001 — resumed by the event or the reconcile poll
            logger.warning(
                "driver upgrade raised",
                extra={"deployment_id": d.deployment_id, "error": repr(exc)},
            )
            return d.status
        return self._apply_upgrade(model, d, driver, from_spec, to_spec, result, actor=actor)

    def _resume_upgrade(self, model: Model, d: Deployment, *, actor: str) -> DeploymentStatus:
        """On ``InService``: ``upgrade_outcome`` when the driver has one."""
        try:
            driver = self._checked_driver(d)
        except RuntimeModelError as exc:
            logger.error(
                "upgrade cannot resume",
                extra={"deployment_id": d.deployment_id, "error_code": exc.code.value},
            )
            return d.status
        art = self._artifacts(model, d, d.desired_version)
        to_spec = self._spec(
            model, d, d.desired_version, art, config=self._version_config(d, d.desired_version)
        )
        from_spec = self._spec(model, d, d.current_version or d.desired_version)
        record = self._record(d, from_spec)
        outcome = getattr(driver, "upgrade_outcome", None)
        result = outcome(record, to_spec) if callable(outcome) else driver.upgrade(record, to_spec)
        return self._apply_upgrade(model, d, driver, from_spec, to_spec, result, actor=actor)

    @staticmethod
    def _upgrade_state(result: UpgradeResult) -> str:
        state = getattr(result, "state", None)
        if state is not None:
            return str(state)
        if result.succeeded:
            return "applied"
        return "rolled_back" if result.previous_version_preserved else "failed"

    def _apply_upgrade(
        self,
        model: Model,
        d: Deployment,
        driver: RuntimeDriver,
        from_spec: DeploymentSpec,
        to_spec: DeploymentSpec,
        result: UpgradeResult,
        *,
        actor: str,
    ) -> DeploymentStatus:
        state = self._upgrade_state(result)
        if state == "pending":
            return d.status
        rollout = self._open_rollout(model.installation_id)
        # Keep cleanup an earlier upgrade still owes: replacing the list leaked the older
        # version's model and config when upgrades landed inside one drain window (gate).
        deferred = self._merged_cleanup(
            d, [r.model_dump(mode="json") for r in getattr(result, "deferred_cleanup", [])]
        )
        after = self.now() + self._drain_window(d)
        old_version = d.current_version or from_spec.version
        reason = getattr(result, "reason", None)
        if state == "applied":
            names = {**d.physical_names, **result.plan.physical_names}
            new = d.model_copy(update={"physical_names": names, "driver_config": to_spec.config})
            record = self._record(new, to_spec)
            observed = driver.observe(record)
            descriptor = self._with_transfer_rate(d, driver.build_descriptor(record, observed))
            d = self._move(
                d,
                to=DS.READY,
                fields={
                    "current_version": to_spec.version,
                    "desired_version": to_spec.version,
                    # The Deployment now runs the target version's driver config.
                    "driver_config": dict(to_spec.config),
                    "physical_names": names,
                    "target_descriptor": descriptor,
                    "deferred_cleanup": deferred,
                    "deferred_cleanup_after": after if deferred else None,
                },
                actor=actor,
            )
            # The Model now serves the new version: the next upgrade's ``fromVersion``,
            # previews and the descriptor read it from here.
            # Every live Deployment on the target version makes it the desired one.
            part = self.table.read_model(model.installation_id)
            live = [x for x in part.deployments if x.is_live]
            if all(x.current_version == to_spec.version for x in live):
                self.table.set_model_desired_version(
                    model.installation_id,
                    to_spec.version,
                    now=self.now(),
                    catalog=_served_catalog(part, to_spec.version, live),
                )
            self._advance_rollout(model, actor=actor)
            return d.status
        code = getattr(result, "error_code", None) or ErrorCode.UPGRADE_ROLLED_BACK.value
        if state == "rolled_back":
            # The old version keeps serving: the attempt is recorded, the Deployment stays.
            d = self._move(
                d,
                to=DS.READY,
                error_code=code,
                reason=reason or "the upgrade was rolled back",
                fields={
                    "desired_version": old_version,
                    "deferred_cleanup": deferred,
                    "deferred_cleanup_after": after if deferred else None,
                },
                actor=actor,
            )
            if rollout is not None and rollout.operation == RolloutOperation.UPGRADE:
                self._abort_upgrade(
                    model,
                    rollout,
                    actor=actor,
                    code=code,
                    reason=reason,
                    final=RS.ROLLED_BACK,
                )
            return d.status
        # A failed restore: the endpoint did not come back on the old version.
        if not result.previous_version_preserved:
            code = ErrorCode.RESOURCE_MISSING.value
        d = self._move(
            d,
            to=DS.FAILED,
            error_code=code,
            reason=reason or "the upgrade failed and the previous version was not restored",
            fields={
                "desired_version": old_version,
                "deferred_cleanup": deferred,
                "deferred_cleanup_after": after if deferred else None,
            },
            actor=actor,
        )
        if rollout is not None and rollout.operation == RolloutOperation.UPGRADE:
            self._rollout_to(
                rollout, RS.ROLLBACK_FAILED, actor=actor, error_code=code, reason=reason
            )
            self.metrics.put(Metric.ROLLBACK_FAILED, 1)
        return d.status

    @staticmethod
    def _merged_cleanup(d: Deployment, new: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen = {(r.get("resource_type"), r.get("physical_id")) for r in new}
        kept = [
            r
            for r in d.deferred_cleanup
            if (r.get("resource_type"), r.get("physical_id")) not in seen
        ]
        return [*kept, *new]

    def _run_deferred_cleanup(self, d: Deployment) -> None:
        """The old (or abandoned) model and config after the drain window."""
        if not d.deferred_cleanup or (
            d.deferred_cleanup_after is not None and d.deferred_cleanup_after > self.now()
        ):
            return
        _, driver = self._driver_for(d)
        rows = [RegistryRow.model_validate(r) for r in d.deferred_cleanup]
        try:
            remaining = driver.delete_rows(rows)
        except Exception as exc:  # noqa: BLE001 — retried on the next run
            logger.warning(
                "deferred cleanup raised",
                extra={"deployment_id": d.deployment_id, "error": repr(exc)},
            )
            remaining = rows
        self._move(
            d,
            to=d.status,
            fields={
                "deferred_cleanup": [r.model_dump(mode="json") for r in remaining],
                "deferred_cleanup_after": self.now() + CLEANUP_RETRY_FIRST if remaining else None,
            },
            actor=ACTOR_DEPLOY,
        )

    # ==================================================================
    # Removal and uninstall
    # ==================================================================

    def _begin_removal(self, model: Model, d: Deployment) -> DeploymentStatus:
        actor = ACTOR_DEPLOY
        if d.status in (DS.REMOVED, DS.CLEANUP_ABANDONED):
            return d.status
        if d.status in (DS.CLEANUP_PENDING,):
            return self._continue_removal(model, d, actor=actor)
        if d.status == DS.DRAINING:
            if d.deadline_at is None or d.deadline_at <= self.now():
                return self._continue_removal(model, d, actor=actor)
            if self._in_flight_idle(model, d):
                return self._continue_removal(model, d, actor=actor)
            return d.status
        serving = d.status in (DS.READY, DS.UPDATING)
        # The status change precedes drain: the table's ``draining`` stops new routes.
        d = self._move(d, to=DS.DRAINING, deadline_at=self.now(), actor=actor)
        if serving:
            _, driver = self._driver_for(d)
            drained = driver.drain(self._record(d, self._spec(model, d, self._version_of(d))))
            bound = getattr(drained, "in_flight_bound_seconds", None)
            if bound is None:
                bound = int(d.driver_config.get("invocation_timeout_seconds") or 0)
            if bound > 0 and not self._in_flight_idle(model, d):
                return self._move(
                    d,
                    to=DS.DRAINING,
                    deadline_at=self.now() + timedelta(seconds=int(bound)),
                    reason="draining in-flight invocations",
                    actor=actor,
                ).status
        return self._continue_removal(model, d, actor=actor)

    def _in_flight_idle(self, model: Model, d: Deployment) -> bool:
        """Whether the driver reports no request in flight, so the drain need not wait its bound.

        Only a driver that can tell (``in_flight_idle``) shortens the wait; the routing TTL has
        already passed when this is asked. Any error keeps the full in-flight bound.
        """
        _, driver = self._driver_for(d)
        probe = getattr(driver, "in_flight_idle", None)
        if probe is None:
            return False
        try:
            return bool(probe(self._record(d, self._spec(model, d, self._version_of(d)))))
        except Exception:  # noqa: BLE001 — unknown is not idle
            return False

    def _continue_removal(self, model: Model, d: Deployment, *, actor: str) -> DeploymentStatus:
        """The driver's ``delete`` with existence probes, then the removal's final transaction."""
        deadline_rollout = self._deadline_rollout(d)
        result = self._delete(model, d)
        outcome = removal_outcome(result)
        if outcome == RemovalOutcome.VERIFIED and deadline_rollout is not None:
            outcome = RemovalOutcome.DEADLINE_CLEANUP
        removed = self.table.finalize_removal(
            d.installation_id,
            d.deployment_id,
            outcome=outcome,
            now=self.now(),
            removed_by=actor,
            retry_after=DEPLOYMENT_CLEANUP_RETRY_LATER
            if d.status == DS.CLEANUP_PENDING
            else DEPLOYMENT_CLEANUP_RETRY_FIRST,
        ).deployment
        self._audit_deployment(d, removed, actor=actor)
        if removed.status == DS.CLEANUP_PENDING:
            self.metrics.put(Metric.CLEANUP_PENDING, 1)
        if deadline_rollout is not None:
            self._maybe_finish_abort(deadline_rollout, actor=actor)
        rolling_back = self._rolling_back_rollout(d)
        if rolling_back is not None:
            self._continue_rollback(model, rolling_back, actor=actor)
        current = self.table.get_model(d.installation_id)
        if current is not None and current.aggregate_status == ModelStatus.REMOVING:
            self._continue_uninstall(d.installation_id)
        return removed.status

    def _delete(self, model: Model, d: Deployment) -> DeleteResult:
        _, driver = self._driver_for(d)
        spec = self._spec(model, d, self._version_of(d))
        if not self._provisioned_names(driver, spec, d):
            # Names are written before any create, so nothing was ever created.
            return DeleteResult(deleted=[], remaining_registry_rows=[])
        try:
            result = driver.delete(self._record(d, spec))
            return self._with_deferred_cleanup(driver, d, result)
        except Exception as exc:  # noqa: BLE001 — an unverified delete is cleanup_pending
            logger.warning(
                "driver delete raised", extra={"deployment_id": d.deployment_id, "error": repr(exc)}
            )
            return DeleteResult(
                deleted=[],
                remaining_registry_rows=[
                    RegistryRow(
                        resource_type="unknown",
                        physical_id=d.endpoint_name or d.deployment_id,
                        parent_entity_id=d.deployment_id,
                    )
                ],
            )

    @staticmethod
    def _with_deferred_cleanup(
        driver: RuntimeDriver, d: Deployment, result: DeleteResult
    ) -> DeleteResult:
        """Removal also deletes what an upgrade left for after its drain window.

        Without this, removing a Deployment inside the window left the previous version's
        model and endpoint config, and their registry rows, behind (found in release testing).
        """
        delete_rows = getattr(driver, "delete_rows", None)
        if not d.deferred_cleanup or not callable(delete_rows):
            return result
        rows = [RegistryRow.model_validate(r) for r in d.deferred_cleanup]
        left = delete_rows(rows)
        left_ids = {(r.resource_type, r.physical_id) for r in left}
        return DeleteResult(
            deleted=[
                *result.deleted,
                *(r.physical_id for r in rows if (r.resource_type, r.physical_id) not in left_ids),
            ],
            remaining_registry_rows=[*result.remaining_registry_rows, *left],
        )

    def _continue_uninstall(self, iid: str) -> ModelStatus:
        part = self.table.read_model(iid)
        model = self._model(part.model, iid)
        if model.aggregate_status != ModelStatus.REMOVING:
            return model.aggregate_status
        if any(d.is_live for d in part.deployments):
            return ModelStatus.REMOVING
        for rollout in part.rollouts:
            if rollout.is_open:
                # For now the only recovery from rollback_failed is uninstall.
                self._rollout_to(
                    rollout,
                    RS.ABORTED,
                    actor=ACTOR_DEPLOY,
                    reason="closed by uninstall",
                    expected=(*_OPEN_ADVANCING, RS.ROLLBACK_FAILED),
                )
        for version in part.versions:
            if version.status != VersionStatus.REMOVED:
                self._delete_version(model, version.version, sets=part.artifact_sets)
        part = self.table.read_model(iid)
        if any(v.status != VersionStatus.REMOVED for v in part.versions):
            return ModelStatus.REMOVING  # a replica is still being cleaned up; reconcile retries
        final = self.table.finalize_uninstall(iid, now=self.now())
        self._audit_model(model, ModelStatus.REMOVING, final.aggregate_status)
        return final.aggregate_status

    def _delete_version(
        self, model: Model, version: str, *, sets: Sequence[ArtifactSet] | None = None
    ) -> None:
        """Delete-version: refused while in use; staged prefixes, then ``removed``."""
        iid = model.installation_id
        current = next(
            (v for v in self.table.read_model(iid).versions if v.version == version), None
        )
        if current is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no version {version}")
        if current.status == VersionStatus.REMOVED:
            return
        if current.status == VersionStatus.AVAILABLE:
            self.table.begin_delete_version(iid, version, now=self.now())
        part = self.table.read_model(iid)
        artifact_sets = sets if sets is not None else part.artifact_sets
        # Replicas first: a location's copy is deleted by its agent, and the
        # Version stays removing until every one is verified gone; reconcile retries.
        if not self._delete_replicas(part.replicas, version):
            return
        for aset in artifact_sets:
            if aset.version == version:
                self._artifact_store.delete_prefix(aset.bundle.bundle_prefix)
        self.table.mark_version_removed(iid, version, now=self.now())
        self.audit.emit(
            "ModelVersionRemoved",
            {
                **self._audit_base(ACTOR_DEPLOY),
                "installation_id": iid,
                "resource_id": iid,
                "version": version,
                "from_status": current.status.value,
                "to_status": VersionStatus.REMOVED.value,
            },
        )

    def _delete_replicas(self, replicas: Sequence[ArtifactReplica], version: str) -> bool:
        """Delete every live replica of ``version``; True when all are verified gone.

        An image digest another live replica in the same location still uses is kept.
        """
        mine = [
            r
            for r in replicas
            if r.version == version and r.status != ArtifactReplicaStatus.REMOVED
        ]
        if not mine:
            return True
        if self._remote is None:
            logger.error("replicas exist but no remote drivers are wired; keeping the Version")
            return False
        done = True
        for r in mine:
            keep = {
                img.ref.split("@")[-1]
                for other in replicas
                if other.location_id == r.location_id
                and other.version != version
                and other.status != ArtifactReplicaStatus.REMOVED
                for img in other.images.values()
            }
            digests = sorted({i.ref.split("@")[-1] for i in r.images.values()} - keep)
            try:
                out = self._remote.delete_replica(r.location_id, r.prefix, digests)
            except Exception as exc:  # noqa: BLE001 - retried by reconcile
                out = {"error": {"code": "AGENT_UNREACHABLE", "message": str(exc)[:300]}}
            if out.get("empty"):
                to, code, reason = ArtifactReplicaStatus.REMOVED, None, None
            else:
                done = False
                err = out.get("error") or {}
                to = ArtifactReplicaStatus.CLEANUP_PENDING
                code = str(err.get("code") or ErrorCode.CLEANUP_UNVERIFIED.value)
                reason = str(err.get("message") or f"still present: {out.get('imagesLeft')}")[:500]
            self.table.put_replica(
                r.model_copy(
                    update={
                        "status": to,
                        "error_code": code,
                        "status_reason": reason,
                        "updated_at": self.now(),
                        # Reconcile finds an unverified cleanup by this deadline and retries.
                        "deadline_at": (
                            self.now() + CLEANUP_RETRY_FIRST
                            if to == ArtifactReplicaStatus.CLEANUP_PENDING
                            else None
                        ),
                    }
                ),
                expected_status=r.status,
            )
            self.audit.emit(
                "ModelReplicaRemoved"
                if to == ArtifactReplicaStatus.REMOVED
                else "ModelReplicaCleanupPending",
                {
                    **self._audit_base(ACTOR_DEPLOY),
                    "installation_id": r.installation_id,
                    "resource_id": r.installation_id,
                    "location_id": r.location_id,
                    "version": version,
                    "profile": r.profile,
                    "error_code": code,
                },
            )
        return done

    def retry_version_removal(self, iid: str, version: str, *, actor: str) -> str:  # noqa: ARG002
        """Reconcile: a Version left ``removing`` by a replica cleanup tries again."""
        with self._locked(iid):
            model = self._model(self.table.get_model(iid), iid)
            self._delete_version(model, version)
            if model.aggregate_status == ModelStatus.REMOVING:
                self._continue_uninstall(iid)
            current = next(
                (v for v in self.table.read_model(iid).versions if v.version == version), None
            )
        return current.status.value if current else "missing"

    # ==================================================================
    # Probe
    # ==================================================================

    def _probe(self, model: Model, d: Deployment, *, actor: str) -> DeploymentStatus:
        _, driver = self._driver_for(d)
        spec = self._spec(model, d, self._version_of(d))
        result = driver.probe(self._record(d, spec))
        if result.health in ("absent", "unhealthy"):
            self.metrics.put(Metric.RESOURCE_MISSING, 1)
            return self._move(
                d,
                to=DS.FAILED,
                error_code=ErrorCode.RESOURCE_MISSING.value,
                reason=f"probe: {result.health}" + (f" ({result.reason})" if result.reason else ""),
                actor=actor,
            ).status
        return d.status

    # ==================================================================
    # Rollouts (single-home)
    # ==================================================================

    def _open_rollout(self, iid: str) -> Rollout | None:
        return open_rollout(self.table.read_model(iid).rollouts)

    @staticmethod
    def _compatible_rollout(
        rollouts: Sequence[Rollout], operation: RolloutOperation, to_version: str
    ) -> Rollout | None:
        """The open Rollout a new step may join; ``ROLLOUT_IN_PROGRESS`` if it blocks."""
        current = open_rollout(rollouts)
        if current is None:
            return None
        same = current.operation == operation and (
            operation != RolloutOperation.UPGRADE or current.to_version == to_version
        )
        if current.status == RS.ROLLBACK_FAILED or not same:
            raise StateError(
                ErrorCode.ROLLOUT_IN_PROGRESS,
                f"Rollout {current.rollout_id} is {current.status} ({current.operation})",
            )
        return current

    def _ensure_rollout(
        self,
        model: Model,
        rollouts: Sequence[Rollout],
        operation: RolloutOperation,
        *,
        to_version: str,
        from_version: str | None = None,
        preview_id: str | None,
        deployment: Deployment,
        locations: Collection[str] = (),
    ) -> Rollout:
        """The open Rollout for this operation, or a new ``running`` one.

        ``rollback_failed`` is open and refuses everything but uninstall for now
        (``ROLLOUT_IN_PROGRESS``), as does an open Rollout of another operation.
        """
        current = self._compatible_rollout(rollouts, operation, to_version)
        if current is not None:
            return current
        now = self.now()
        policy = model.placement.rollout
        draft = Rollout(
            installation_id=model.installation_id,
            rollout_id=new_id(at=now),
            operation=operation,
            # The API creates the Rollout from the consumed preview; a worker-
            # created one records the command's preview, or a fresh ID when there is none.
            preview_id=preview_id or new_id(at=now),
            from_version=from_version,
            to_version=to_version,
            waves=[
                RolloutWave(
                    name=policy.waves[0].name,
                    members=sorted(set(locations) | {deployment.location_id}),
                    bake=policy.waves[0].bake,
                    deadline=policy.waves[0].deadline,
                    started_at=now,
                    state="running",
                )
            ],
            plan_deadline=policy.plan_deadline,
            started_at=now,
            abort=policy.abort,
            on_partial_failure=model.placement.on_partial_failure,
            status=RS.RUNNING,
            deadline_at=now + timedelta(hours=8),  # replaced by the deadline rule just below
        )
        rollout = draft.model_copy(update={"deadline_at": rollout_deadline_at(draft)})
        self.table.put_new(rollout)
        self._audit_rollout(rollout, None, RS.RUNNING, actor=ACTOR_DEPLOY, deployment=deployment)
        return rollout

    def _rollout_to(
        self,
        rollout: Rollout,
        to: RolloutStatus,
        *,
        actor: str,
        error_code: str | None = None,
        reason: str | None = None,
        deadline_at: datetime | None = None,
        expected: Collection[RolloutStatus] = _OPEN_ADVANCING,
    ) -> Rollout:
        updated = self.table.transition_rollout(
            rollout.installation_id,
            rollout.rollout_id,
            expected=expected,
            to=to,
            now=self.now(),
            deadline_at=deadline_at,
            error_code=error_code,
            status_reason=reason,
        )
        self._audit_rollout(updated, rollout.status, to, actor=actor)
        return updated

    def _rollout_members(
        self, rollout: Rollout, deployments: Sequence[Deployment]
    ) -> list[Deployment]:
        if rollout.operation == RolloutOperation.UPGRADE:
            return [d for d in deployments if d.is_live]
        return [d for d in deployments if d.created_by_rollout_id == rollout.rollout_id]

    @staticmethod
    def _in_wave(rollout: Rollout, deployments: Sequence[Deployment]) -> list[Deployment]:
        """The Deployments in the Rollout's current wave."""
        wave = set(rollout.waves[rollout.current_wave].members)
        return [d for d in deployments if d.location_id in wave]

    def _advance_rollout(self, model: Model, *, actor: str) -> None:
        """A member settled: bake, start the next wave, or close ``completed``.

        A wave is settled when every member is ``ready`` on the target version, or ``failed``
        below the abort threshold (install and add only). A wave with a bake time goes
        ``baking``; the reconcile job ends the bake at its deadline.
        """
        part = self.table.read_model(model.installation_id)
        rollout = open_rollout(part.rollouts)
        if rollout is None or rollout.status == RS.ROLLBACK_FAILED:
            return
        if rollout.status == RS.ABORTING:
            self._maybe_finish_abort(rollout, actor=actor)
            return
        if rollout.status == RS.ROLLING_BACK:
            self._continue_rollback(model, rollout, actor=actor)
            return
        if rollout.status == RS.BAKING:
            return
        members = self._in_wave(rollout, self._rollout_members(rollout, part.deployments))
        target = rollout.to_version
        upgrade = rollout.operation == RolloutOperation.UPGRADE

        def settled(d: Deployment) -> bool:
            if d.status == DS.FAILED:
                return not upgrade
            return d.status == DS.READY and (target is None or d.current_version == target)

        if not members or not all(settled(d) for d in members):
            return
        if rollout.waves[rollout.current_wave].bake:
            self._start_bake(rollout, actor=actor)
            return
        self._next_wave(model, rollout, actor=actor)

    def _start_bake(self, rollout: Rollout, *, actor: str) -> Rollout:
        now = self.now()
        waves = list(rollout.waves)
        i = rollout.current_wave
        waves[i] = waves[i].model_copy(update={"state": "baking", "bake_started_at": now})
        baking = rollout.model_copy(update={"waves": waves, "status": RS.BAKING})
        updated = self.table.transition_rollout(
            rollout.installation_id,
            rollout.rollout_id,
            expected=(RS.RUNNING,),
            to=RS.BAKING,
            now=now,
            deadline_at=rollout_deadline_at(baking),
            waves=waves,
            expected_wave=i,
        )
        self._audit_rollout(updated, rollout.status, RS.BAKING, actor=actor)
        return updated

    def _with_transfer_rate(self, d: Deployment, descriptor: Any) -> Any:
        """A location Deployment's descriptor carries the home → region transfer rate.

        The transfer broker prices the bytes it copies with it. Home Deployments
        and an unpriced rate leave the descriptor as the driver built it.
        """
        if self._transfer_rates is None or d.location_id == self.location.location_id:
            return descriptor
        billing = dict(getattr(descriptor, "billing", None) or {})
        region = billing.get("region")
        if not region:
            return descriptor
        try:
            rate = self._transfer_rates.transfer_rate(self.location.region, region)
        except Exception:  # noqa: BLE001 - a missing price never fails the Deployment
            rate = None
        if rate is None:
            return descriptor
        billing["transferPerGbUsd"] = f"{rate:.6f}"
        return descriptor.model_copy(update={"billing": billing})

    def _error_rate_breach(self, rollout: Rollout) -> str | None:
        """The reason ``abort.maxErrorRatePct`` is breached in the baking wave, if it is.

        Read for every member of the current wave that has served the Rollout's target
        version, over ``abort.window`` up to now. A member with no traffic is no evidence.
        """
        if rollout.status != RS.BAKING:
            return None
        threshold = rollout.abort.max_error_rate_pct
        if threshold >= 100:
            return None
        end = self.now()
        start = end - parse_duration(rollout.abort.window)
        wave = rollout.waves[rollout.current_wave]
        if wave.bake_started_at is not None:
            start = max(start, wave.bake_started_at)
        part = self.table.read_model(rollout.installation_id)
        for d in self._in_wave(rollout, self._rollout_members(rollout, part.deployments)):
            if d.status != DS.READY:
                continue
            counts = self._error_rates.counts(d.deployment_id, start=start, end=end)
            rate = counts.error_rate_pct()
            if rate is not None and rate > threshold:
                return (
                    f"{d.location_id}: {counts.failed} of {counts.total} invocations failed "
                    f"({rate:.1f}% > maxErrorRatePct {threshold:g}) in wave {wave.name!r}"
                )
        return None

    def _abort_for_error_rate(
        self, model: Model, rollout: Rollout, reason: str, *, actor: str
    ) -> RolloutStatus:
        code = ErrorCode.ROLLOUT_ERROR_RATE_EXCEEDED.value
        if rollout.operation == RolloutOperation.UPGRADE:
            self._abort_upgrade(model, rollout, actor=actor, code=code, reason=reason)
        else:
            self._abort_install(model, rollout, actor=actor, code=code, reason=reason)
        current = self.table.get_rollout(rollout.installation_id, rollout.rollout_id)
        return current.status if current else RS.ABORTED

    def _bake_done(self, rollout: Rollout) -> bool:
        wave = rollout.waves[rollout.current_wave]
        if rollout.status != RS.BAKING or wave.bake_started_at is None or not wave.bake:
            return False
        return self.now() >= wave.bake_started_at + parse_duration(wave.bake)

    def _next_wave(self, model: Model, rollout: Rollout, *, actor: str) -> None:
        """Close the current wave; start the next one or close the Rollout ``completed``."""
        now = self.now()
        waves = list(rollout.waves)
        i = rollout.current_wave
        waves[i] = waves[i].model_copy(update={"state": "done"})
        if i + 1 >= len(waves):
            updated = self.table.transition_rollout(
                rollout.installation_id,
                rollout.rollout_id,
                expected=_OPEN_ACTIVE,
                to=RS.COMPLETED,
                now=now,
                waves=waves,
                expected_wave=i,
            )
            self._audit_rollout(updated, rollout.status, RS.COMPLETED, actor=actor)
            if updated.operation == RolloutOperation.PLACEMENT:
                # Every added member serves: the dropped members go now.
                for did in updated.remove_deployment_ids:
                    d = self.table.get_deployment(updated.installation_id, did)
                    if d is not None and d.is_live:
                        self._begin_removal(model, d)
            return
        waves[i + 1] = waves[i + 1].model_copy(update={"state": "running", "started_at": now})
        nxt = rollout.model_copy(
            update={"waves": waves, "current_wave": i + 1, "status": RS.RUNNING}
        )
        updated = self.table.transition_rollout(
            rollout.installation_id,
            rollout.rollout_id,
            expected=_OPEN_ACTIVE,
            to=RS.RUNNING,
            now=now,
            deadline_at=rollout_deadline_at(nxt),
            waves=waves,
            current_wave=i + 1,
            expected_wave=i,
        )
        self._audit_rollout(updated, rollout.status, RS.RUNNING, actor=actor)
        part = self.table.read_model(model.installation_id)
        members = self._in_wave(updated, self._rollout_members(updated, part.deployments))
        for x in members:
            d = self._deployment(x.installation_id, x.deployment_id)
            if updated.operation == RolloutOperation.UPGRADE:
                if d.status == DS.READY and d.current_version != updated.to_version:
                    self._start_upgrade(model, d, updated.to_version or "", updated)
            elif d.status in (DS.QUEUED, DS.WAITING_FOR_ARTIFACTS):
                self._advance_install(model, d, updated)
        # A wave whose members were already settled when it started has no member left to
        # report: close it now rather than leaving the Rollout running.
        self._advance_rollout(model, actor=actor)

    def _abort_threshold_reached(self, rollout: Rollout) -> bool:
        """``maxFailedDeployments`` failed Deployments of this Rollout (0 and 1: the first)."""
        part = self.table.read_model(rollout.installation_id)
        failed = [
            d for d in self._rollout_members(rollout, part.deployments) if d.status == DS.FAILED
        ]
        return len(failed) >= max(1, rollout.abort.max_failed_deployments)

    def _abort_install(
        self, model: Model, rollout: Rollout, *, actor: str, code: str, reason: str | None
    ) -> Rollout:
        """Abort of an install or add: no further wave; then keep or roll back.

        ``keep-successful`` keeps the ``ready`` Deployments and fails the not-started ones of
        later waves (``ROLLOUT_ABORTED``, no resources) so retry can start them; the Rollout
        ends ``aborted``. ``rollback-all`` removes every Deployment it created under
        ``rolling_back`` and ends ``rolled_back``.
        """
        part = self.table.read_model(model.installation_id)
        mine = self._rollout_members(rollout, part.deployments)
        waves = [
            w.model_copy(update={"state": "aborted"})
            if w.state in ("pending", "running", "baking")
            else w
            for w in rollout.waves
        ]
        if rollout.on_partial_failure == OnPartialFailure.ROLLBACK_ALL:
            updated = self.table.transition_rollout(
                rollout.installation_id,
                rollout.rollout_id,
                expected=_OPEN_ACTIVE,
                to=RS.ROLLING_BACK,
                now=self.now(),
                deadline_at=self.now() + ABORT_BOUND,
                error_code=code,
                status_reason=reason,
                waves=waves,
            )
            self._audit_rollout(updated, rollout.status, RS.ROLLING_BACK, actor=actor)
            for x in mine:
                d = self._deployment(x.installation_id, x.deployment_id)
                if d.status not in (DS.REMOVED, DS.CLEANUP_ABANDONED, DS.DRAINING):
                    self._begin_removal(model, d)
            self._continue_rollback(model, updated, actor=actor)
            return self.table.get_rollout(rollout.installation_id, rollout.rollout_id) or updated
        for d in mine:
            if d.status in (DS.QUEUED, DS.WAITING_FOR_ARTIFACTS):
                self._move(
                    d,
                    to=DS.FAILED,
                    error_code=ErrorCode.ROLLOUT_ABORTED.value,
                    reason="the rollout was aborted before this wave started",
                    actor=actor,
                )
        updated = self.table.transition_rollout(
            rollout.installation_id,
            rollout.rollout_id,
            expected=_OPEN_ACTIVE,
            to=RS.ABORTED,
            now=self.now(),
            error_code=code,
            status_reason=reason,
            waves=waves,
        )
        self._audit_rollout(updated, rollout.status, RS.ABORTED, actor=actor)
        self._restore_placement(updated)
        return updated

    def _restore_placement(self, rollout: Rollout) -> None:
        """An aborted ``placement`` Rollout: removals are skipped, the old policy returns.

        Under ``keep-successful`` the added members that became ``ready`` stay members.
        """
        if rollout.operation != RolloutOperation.PLACEMENT or rollout.previous_placement is None:
            return
        part = self.table.read_model(rollout.installation_id)
        if part.model is None:
            return
        kept = []
        if rollout.status == RS.ABORTED:
            ready = {
                (d.location_id, d.profile, d.driver_id)
                for d in self._rollout_members(rollout, part.deployments)
                if d.status == DS.READY
            }
            kept = [m for m in part.model.placement.members if m.member_key in ready]
        old = rollout.previous_placement
        known = {m.member_key for m in old.members}
        policy = old.model_copy(
            update={
                "members": [*old.members, *(m for m in kept if m.member_key not in known)],
                "policy_version": part.model.placement.policy_version + 1,
            }
        )
        self.table.restore_placement(rollout.installation_id, policy, self.now())

    def _continue_rollback(self, model: Model, rollout: Rollout, *, actor: str) -> None:
        """``rolling_back``: close ``rolled_back`` once everything is back.

        Install or add: every Deployment it created is removed. Upgrade: every live member
        serves ``fromVersion`` again; a member still on the target is upgraded back.
        """
        current = self.table.get_rollout(rollout.installation_id, rollout.rollout_id)
        if current is None or current.status != RS.ROLLING_BACK:
            return
        part = self.table.read_model(rollout.installation_id)
        if current.operation == RolloutOperation.UPGRADE:
            back = current.from_version or ""
            for x in part.deployments:
                d = self._deployment(x.installation_id, x.deployment_id)
                if d.is_live and d.status == DS.READY and d.current_version != back:
                    self._start_upgrade(model, d, back, current)
            # Starting a restore can finish it, and the Rollout with it: read both again.
            current = self.table.get_rollout(rollout.installation_id, rollout.rollout_id)
            if current is None or current.status != RS.ROLLING_BACK:
                return
            live = [
                x for x in self.table.read_model(rollout.installation_id).deployments if x.is_live
            ]
            if any(d.status == DS.UPDATING or d.current_version != back for d in live):
                return
        else:
            mine = self._rollout_members(current, part.deployments)
            if any(d.status not in (DS.REMOVED, DS.CLEANUP_ABANDONED) for d in mine):
                return
        closed = self._rollout_to(
            current,
            RS.ROLLED_BACK,
            actor=actor,
            error_code=current.error_code,
            reason=current.status_reason,
        )
        self._restore_placement(closed)

    def _abort_upgrade(
        self,
        model: Model,
        rollout: Rollout,
        *,
        actor: str,
        code: str,
        reason: str | None,
        final: RolloutStatus = RS.ABORTED,
    ) -> None:
        """Upgrade abort: later waves never start; upgraded members go back.

        With no member on the target version the Rollout closes ``final`` at once. Otherwise
        it goes ``rolling_back`` and upgrades them back to ``fromVersion``. A failure while
        already rolling back is ``rollback_failed``: no further automatic step.
        """
        current = self.table.get_rollout(rollout.installation_id, rollout.rollout_id)
        if current is None or not current.is_open or current.status == RS.ROLLBACK_FAILED:
            return
        if current.status == RS.ROLLING_BACK:
            self._rollout_to(
                current, RS.ROLLBACK_FAILED, actor=actor, error_code=code, reason=reason
            )
            self.metrics.put(Metric.ROLLBACK_FAILED, 1)
            return
        part = self.table.read_model(rollout.installation_id)
        moved = [
            d
            for d in part.deployments
            if d.is_live and (d.status == DS.UPDATING or d.current_version == current.to_version)
        ]
        if not moved:
            self._rollout_to(current, final, actor=actor, error_code=code, reason=reason)
            return
        rolling = self._rollout_to(
            current,
            RS.ROLLING_BACK,
            actor=actor,
            error_code=code,
            reason=reason,
            deadline_at=self.now() + ABORT_BOUND,
        )
        self._continue_rollback(model, rolling, actor=actor)

    def _rolling_back_rollout(self, d: Deployment) -> Rollout | None:
        if not d.created_by_rollout_id:
            return None
        rollout = self.table.get_rollout(d.installation_id, d.created_by_rollout_id)
        if rollout is not None and rollout.status == RS.ROLLING_BACK:
            return rollout
        return None

    def _abort_for_deadline(self, model: Model, rollout: Rollout, *, actor: str) -> RolloutStatus:
        """``aborting``; delete every not-ready Deployment this Rollout created
        (verified → ``failed ROLLOUT_DEADLINE_EXCEEDED`` keeping ``DEPLOYKEY``, partial →
        ``cleanup_pending``), keep the ready ones, let upgrades in flight finish."""
        code = ErrorCode.ROLLOUT_DEADLINE_EXCEEDED.value
        rollout = self._rollout_to(
            rollout,
            RS.ABORTING,
            actor=actor,
            error_code=code,
            reason="the rollout deadline passed",
            deadline_at=self.now() + ABORT_BOUND,
        )
        for d in self.table.read_model(model.installation_id).deployments:
            if d.created_by_rollout_id != rollout.rollout_id or d.status not in _DEADLINE_CLEANABLE:
                continue
            if d.status == DS.FAILED and d.error_code == code:
                continue  # already cleaned up by an earlier run
            self._continue_removal(model, d, actor=actor)
        # Nothing to clean up (or everything verified): close it now.
        self._maybe_finish_abort(rollout, actor=actor)
        current = self.table.get_rollout(rollout.installation_id, rollout.rollout_id)
        return current.status if current else RS.ABORTED

    def _deadline_rollout(self, d: Deployment) -> Rollout | None:
        """The ``aborting`` deadline Rollout whose cleanup this Deployment is part of."""
        if not d.created_by_rollout_id or d.status == DS.DRAINING:
            return None
        rollout = self.table.get_rollout(d.installation_id, d.created_by_rollout_id)
        if (
            rollout is not None
            and rollout.status == RS.ABORTING
            and rollout.error_code == ErrorCode.ROLLOUT_DEADLINE_EXCEEDED.value
        ):
            return rollout
        return None

    def _maybe_finish_abort(self, rollout: Rollout, *, actor: str) -> None:
        """``aborting`` closes ``aborted`` once nothing it waits for is left.

        An install waits for the cleanup of the not-ready Deployments it created; an
        upgrade waits for the members still ``updating`` to finish or roll back.
        """
        current = self.table.get_rollout(rollout.installation_id, rollout.rollout_id)
        if current is None or current.status != RS.ABORTING:
            return
        part = self.table.read_model(rollout.installation_id)
        if current.operation == RolloutOperation.UPGRADE:
            pending = [d for d in part.deployments if d.status == DS.UPDATING]
        else:
            pending = [
                d
                for d in part.deployments
                if d.created_by_rollout_id == rollout.rollout_id
                and d.status in (*_DEADLINE_CLEANABLE, DS.DRAINING)
                and not (d.status == DS.FAILED and d.error_code == current.error_code)
            ]
        if pending:
            return
        model = self.table.get_model(rollout.installation_id)
        if model is not None and self._needs_rollback(current, part.deployments):
            # The not-ready members are handled; the ready ones follow the abort rules.
            rolling = self._rollout_to(
                current,
                RS.ROLLING_BACK,
                actor=actor,
                error_code=current.error_code,
                reason=current.status_reason,
                deadline_at=self.now() + ABORT_BOUND,
            )
            if rolling.operation != RolloutOperation.UPGRADE:
                for x in self._rollout_members(rolling, part.deployments):
                    d = self._deployment(x.installation_id, x.deployment_id)
                    if d.status not in (DS.REMOVED, DS.CLEANUP_ABANDONED, DS.DRAINING):
                        self._begin_removal(model, d)
            self._continue_rollback(model, rolling, actor=actor)
            return
        closed = self._rollout_to(
            current,
            RS.ABORTED,
            actor=actor,
            error_code=current.error_code,
            reason=current.status_reason,
        )
        self._restore_placement(closed)

    def _needs_rollback(self, rollout: Rollout, deployments: Sequence[Deployment]) -> bool:
        """After an abort: does anything this Rollout changed have to go back?"""
        if rollout.operation == RolloutOperation.UPGRADE:
            return any(
                d.is_live and d.current_version == rollout.to_version
                for d in deployments
                if rollout.from_version and rollout.from_version != rollout.to_version
            )
        if rollout.on_partial_failure != OnPartialFailure.ROLLBACK_ALL:
            return False
        return any(
            d.status not in (DS.REMOVED, DS.CLEANUP_ABANDONED)
            for d in self._rollout_members(rollout, deployments)
        )

    # ==================================================================
    # Helpers
    # ==================================================================

    @contextmanager
    def _locked(self, iid: str) -> Iterator[None]:
        """The Model lock, re-entrant within one dispatch."""
        if self._held.get(iid):
            self._held[iid] += 1
            try:
                yield
            finally:
                self._held[iid] -= 1
            return
        self.table.acquire_lock(iid, self._owner, now=self.now(), ttl=self._lock_ttl)
        self._held[iid] = 1
        try:
            yield
        finally:
            self._held.pop(iid, None)
            self.table.release_lock(iid, self._owner)

    @staticmethod
    def _named(d: Deployment, cmd: DeployCommand) -> bool:
        return cmd.deployment_id is None or d.deployment_id == cmd.deployment_id

    @staticmethod
    def _model(model: Model | None, iid: str) -> Model:
        if model is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no installation {iid}")
        return model

    def _deployment(self, iid: str, did: str) -> Deployment:
        d = self.table.get_deployment(iid, did)
        if d is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no Deployment {did}")
        return d

    def _refresh(self, iid: str) -> None:
        self.table.refresh_aggregate_status(iid, now=self.now())

    def _checked_driver(self, d: Deployment) -> RuntimeDriver:
        """Dispatch checks, first refusal wins; no side effects."""
        entry, driver = self._driver_for(d)
        require_install(entry, self.environment, self._experimental)
        location = self.table.get_location(d.location_id)
        if location is None or d.driver_id not in location.enabled_driver_ids():
            raise DriverError(
                ErrorCode.DRIVER_NOT_ACCEPTED,
                f"location {d.location_id!r} does not enable {d.driver_id}",
            )
        driver.validate(d.driver_config, self._location_of(d), d.profile, d.image)  # type: ignore[arg-type]
        return driver

    @staticmethod
    def _rollout_link(
        d: Deployment, rollout: Rollout | None, *, rebind: bool = False
    ) -> dict[str, Any]:
        """Tie the Deployment to the Rollout that provisions it (deadline cleanup).

        A retry rebinds it: its first Rollout is closed (an open one would have been
        reused), and the new Rollout's deadline is the one that must clean it up.
        """
        if rollout is None or d.created_by_rollout_id == rollout.rollout_id:
            return {}
        if d.created_by_rollout_id is None or rebind:
            return {"created_by_rollout_id": rollout.rollout_id}
        return {}

    @staticmethod
    def _version_of(d: Deployment) -> str:
        return d.current_version or d.desired_version

    def _drain_window(self, d: Deployment) -> timedelta:
        return ROUTE_TTL + timedelta(
            seconds=int(d.driver_config.get("invocation_timeout_seconds") or 0)
        )

    def _artifacts(self, model: Model, d: Deployment, version: str) -> _Artifacts:
        """The ArtifactSet's ``ready`` image for the Deployment's ``imageKey``."""
        aset = self.table.get_artifact_set(model.installation_id, version, d.profile)
        now = self.now()
        if aset is None:
            return _Artifacts(
                "pending",
                deadline=now + ARTIFACT_GRACE,
                reason=f"no ArtifactSet {version}/{d.profile} yet",
            )
        if aset.status == ArtifactSetStatus.FAILED:
            return _Artifacts(
                "failed",
                error_code=aset.error_code or ErrorCode.ARTIFACTS_FAILED.value,
                reason=aset.status_reason or "the ArtifactSet failed",
            )
        image = aset.images.get(d.image_key)
        if image is not None and image.status == ImageBuildStatus.FAILED:
            return _Artifacts(
                "failed",
                error_code=ErrorCode.ARTIFACTS_FAILED.value,
                reason=f"image {d.image_key} failed",
            )
        if aset.status == ArtifactSetStatus.READY and image is None:
            return _Artifacts(
                "failed",
                error_code=ErrorCode.IMAGE_CONTRACT_MISMATCH.value,
                reason=f"ArtifactSet {version}/{d.profile} has no image {d.image_key}",
            )
        if (
            aset.status == ArtifactSetStatus.READY
            and image is not None
            and image.status == ImageBuildStatus.READY
            and image.image_uri
            and d.location_id != self.location.location_id
            and self._remote is not None
        ):
            return self._replica_artifacts(model, d, version, aset)
        if (
            aset.status == ArtifactSetStatus.READY
            and image is not None
            and image.status == ImageBuildStatus.READY
            and image.image_uri
        ):
            return _Artifacts(
                "ready",
                image_uri=image.image_uri,
                # A weightless package (no staged bundle digest) runs on its image alone.
                bundle_uri=(
                    self._bundle_uri(aset.bundle.bundle_prefix)
                    if aset.bundle.bundle_digest
                    else None
                ),
            )
        if aset.deadline_at is not None and now > aset.deadline_at + ARTIFACT_GRACE:
            # The build passed its deadline and nothing recorded an outcome: its finalizer
            # never ran (found in release testing: the failure path itself crashed). Waiting longer
            # cannot help, and without this the Deployment waits forever, because each pass
            # pushes its own deadline out by the grace. Failing the ArtifactSet is what lets
            # a retry re-queue the build (``_reset_failed_builds``).
            reason = f"ArtifactSet {version}/{d.profile} is {aset.status} past its deadline"
            try:
                self.table.set_artifact_set_status(
                    model.installation_id,
                    version,
                    d.profile,
                    expected=(
                        ArtifactSetStatus.QUEUED,
                        ArtifactSetStatus.BUILDING,
                        ArtifactSetStatus.STAGING,
                    ),
                    to=ArtifactSetStatus.FAILED,
                    now=now,
                    error_code=ErrorCode.DEADLINE_EXCEEDED.value,
                    status_reason=reason,
                )
            except StateError:
                # The build finished meanwhile; the next pass reads its outcome.
                return _Artifacts("pending", deadline=now + ARTIFACT_GRACE, reason=reason)
            return _Artifacts("failed", error_code=ErrorCode.DEADLINE_EXCEEDED.value, reason=reason)
        deadline = max((aset.deadline_at or now) + ARTIFACT_GRACE, now + ARTIFACT_GRACE)
        return _Artifacts(
            "pending",
            deadline=deadline,
            reason=f"ArtifactSet {version}/{d.profile} is {aset.status}",
        )

    def _bundle_uri(self, prefix: str) -> str | None:
        if prefix.startswith("s3://"):
            return prefix
        if self._artifacts_bucket:
            return f"s3://{self._artifacts_bucket}/{prefix.lstrip('/')}"
        return None

    def _version_config(self, d: Deployment, version: str) -> dict[str, Any]:
        """The driver config ``version`` declares for this Deployment's driver.

        Falls back to the Deployment's own config for a Version written before
        ``driver_configs`` existed or one whose package names no config for the driver.
        """
        part = self.table.read_model(d.installation_id)
        item = next((v for v in part.versions if v.version == version), None)
        config = item.driver_configs.get(d.driver_id) if item is not None else None
        return dict(config) if config is not None else dict(d.driver_config)

    def _restart_failed_replica(self, model: Model, d: Deployment) -> None:
        """A retry of a Deployment outside home copies its failed replica again."""
        if d.location_id == self.location.location_id or self._remote is None:
            return
        replica = self.table.get_replica(
            model.installation_id, d.desired_version, d.profile, d.location_id
        )
        if replica is not None and replica.status == ArtifactReplicaStatus.FAILED:
            self._remote.replicate(
                d.location_id, model.installation_id, d.desired_version, d.profile
            )

    def _replica_artifacts(
        self, model: Model, d: Deployment, version: str, aset: ArtifactSet
    ) -> _Artifacts:
        """Outside home a Deployment runs from its location's ArtifactReplica."""
        assert self._remote is not None
        replica = self.table.get_replica(model.installation_id, version, d.profile, d.location_id)
        now = self.now()
        if replica is None:
            reason = f"replicating {version}/{d.profile} into {d.location_id}"
            try:
                self._remote.replicate(d.location_id, model.installation_id, version, d.profile)
            except Exception as exc:  # noqa: BLE001 - retried on the next pass
                logger.warning("replica start refused", extra={"error": str(exc)[:500]})
                reason = f"could not start the replica in {d.location_id}: {exc}"[:500]
            return _Artifacts("pending", deadline=now + REPLICA_RECHECK, reason=reason)
        if replica.status == ArtifactReplicaStatus.FAILED:
            return _Artifacts(
                "failed",
                error_code=replica.error_code or ErrorCode.ARTIFACTS_FAILED.value,
                reason=f"replica in {d.location_id}: {replica.status_reason or 'failed'}",
            )
        region = self._location_of(d).region
        built = aset.images.get(d.image_key)
        dlc = built is not None and built.image_uri is not None and dlc_parts(built.image_uri)
        image = replica.images.get(d.image_key)
        if replica.status != ArtifactReplicaStatus.READY or (image is None and not dlc):
            return _Artifacts(
                "pending",
                deadline=now + REPLICA_RECHECK,
                reason=f"replica in {d.location_id} is {replica.status}",
            )
        if dlc:
            # Pulled from the location region's DLC registry, never copied.
            try:
                image_uri = load_dlc_digests().regional_uri(built.image_uri, region)  # type: ignore[union-attr]
            except PlacementError as exc:
                return _Artifacts("failed", error_code=exc.code.value, reason=exc.message)
        else:
            host = f"{self._remote.account(d.location_id)}.dkr.ecr.{region}.amazonaws.com"
            image_uri = f"{host}/{image.ref}"  # type: ignore[union-attr]
        return _Artifacts(
            "ready",
            image_uri=image_uri,
            bundle_uri=(
                f"s3://{replica.bucket}/{replica.prefix}" if aset.bundle.bundle_digest else None
            ),
        )

    def _spec(
        self,
        model: Model,
        d: Deployment,
        version: str,
        art: _Artifacts | None = None,
        *,
        config: dict[str, Any] | None = None,
    ) -> DeploymentSpec:
        if art is None:
            art = self._artifacts(model, d, version)
        descriptor = model.descriptor or {}
        return DeploymentSpec(
            installation_id=d.installation_id,
            deployment_id=d.deployment_id,
            source_key=model.source_key,
            display_slug=model.display_slug,
            model_id=model.canonical_model_id,
            version=version,
            profile_class=d.profile,  # type: ignore[arg-type]
            driver_id=d.driver_id,
            driver_version=d.driver_version,
            image_key=d.image,
            image_uri=art.image_uri,
            bundle_uri=art.bundle_uri,
            config=dict(d.driver_config) if config is None else config,
            platform_binding=descriptor.get("platform_binding"),
            # The graph contract the serving image reads: an embedding's or a vision model's.
            model_contract=(descriptor.get("catalog") or {}).get("embedding")
            or (descriptor.get("catalog") or {}).get("vision"),
            max_input_seconds=((descriptor.get("catalog") or {}).get("limits") or {}).get(
                "max_input_duration_seconds"
            ),
        )

    def _record(self, d: Deployment, spec: DeploymentSpec) -> DeploymentRecord:
        return DeploymentRecord(
            **spec.model_dump(), location_id=d.location_id, physical_names=dict(d.physical_names)
        )

    def _provisioned_names(
        self, driver: RuntimeDriver, spec: DeploymentSpec, d: Deployment
    ) -> bool:
        """Whether this Deployment carries the driver's names (written before any create)."""
        try:
            keys = set(
                driver.plan(spec, Observed(phase="absent"), self._location_of(d)).physical_names
            )
        except Exception:  # noqa: BLE001 — unknown: delete only what carries recorded names
            # A build that failed before the names were written has none, and there is nothing
            # to delete (an attempted delete would fail on the missing keys, forever).
            return bool(d.physical_names)
        return keys <= set(d.physical_names)

    def _move(
        self,
        d: Deployment,
        *,
        to: DeploymentStatus,
        actor: str,
        deadline_at: datetime | None = None,
        error_code: str | None = None,
        reason: str | None = None,
        fields: Mapping[str, Any] | None = None,
    ) -> Deployment:
        """One conditional transition from ``d``'s current status; audited when it changes.

        A same-status write (a new deadline or fields) keeps the error and reason unless
        given, so bookkeeping never erases what an earlier transition recorded.
        """
        same = to == d.status
        if same and deadline_at is None and to not in (DS.READY,):
            deadline_at = d.deadline_at
        if same and error_code is None and reason is None:
            error_code, reason = d.error_code, d.status_reason
        updated = self.table.transition_deployment(
            d.installation_id,
            d.deployment_id,
            expected=(d.status,),
            to=to,
            now=self.now(),
            deadline_at=deadline_at,
            error_code=error_code,
            status_reason=reason,
            set_fields=fields,
        )
        if not same:
            self._audit_deployment(d, updated, actor=actor)
            self._event_metrics(d, updated)
        return updated

    def _event_metrics(self, before: Deployment, after: Deployment) -> None:
        """Lifecycle metrics for one status change. Never fails the transition."""
        dims = {"driverId": after.driver_id, "locationId": after.location_id}
        try:
            if after.status == DS.READY and before.status in _FIRST_READY_FROM:
                self.metrics.put(Metric.INSTALLS, 1, dimensions=dims)
                if after.installed_at is not None:
                    seconds = (self.now() - after.installed_at).total_seconds()
                    self.metrics.put(Metric.PROVISION_SECONDS, max(seconds, 0), dimensions=dims)
            elif after.status == DS.FAILED:
                code = after.error_code or "UNKNOWN"
                self.metrics.put(Metric.INSTALL_FAILURES, 1, dimensions={**dims, "code": code})
            elif after.status == DS.WAITING_FOR_CAPACITY:
                self.metrics.put(Metric.CAPACITY_WAITS, 1, dimensions=dims)
        except Exception:  # noqa: BLE001 — a metric never blocks a lifecycle step
            logger.exception(
                "lifecycle metric failed", extra={"deployment_id": after.deployment_id}
            )

    def _fail(
        self, model: Model, d: Deployment, code: str, reason: str | None, *, actor: str
    ) -> Deployment:
        """``failed`` with the driver's reason; an install Rollout closes ``aborted``."""
        d = self._move(d, to=DS.FAILED, error_code=code, reason=reason, actor=actor)
        rollout = self._open_rollout(model.installation_id)
        if (
            rollout is not None
            and rollout.status in _OPEN_ACTIVE
            and rollout.operation != RolloutOperation.UPGRADE
            and d.created_by_rollout_id in (None, rollout.rollout_id)
        ):
            if self._abort_threshold_reached(rollout):
                self._abort_install(model, rollout, actor=actor, code=code, reason=reason)
            else:
                # Below the threshold: the failed member settles its wave like a ready one.
                self._advance_rollout(model, actor=actor)
        return d

    # -- audit ------------------------------------------------------

    def _audit_base(self, actor: str) -> dict[str, Any]:
        return {
            "actor_id": actor,
            # An administrator's abort or rollback retry names the user who asked.
            "actor_type": "system" if actor.startswith(_SYSTEM_PREFIX) else "user",
            "performed_by": actor,
            "location_id": self.location.location_id,
        }

    def _audit_deployment(self, before: Deployment, after: Deployment, *, actor: str) -> None:
        self.audit.emit(
            "ModelDeploymentStatusChanged",
            {
                **self._audit_base(actor),
                "installation_id": after.installation_id,
                "deployment_id": after.deployment_id,
                "resource_id": after.deployment_id,
                "driver_id": after.driver_id,
                "driver_version": after.driver_version,
                "from_status": before.status.value,
                "to_status": after.status.value,
                "error_code": after.error_code,
                "status_reason": after.status_reason,
            },
        )

    def _audit_rollout(
        self,
        rollout: Rollout,
        before: RolloutStatus | None,
        after: RolloutStatus,
        *,
        actor: str,
        deployment: Deployment | None = None,
    ) -> None:
        if deployment is None:
            live = list(self.table.read_model(rollout.installation_id).deployments)
            deployment = live[0] if live else None
        self.audit.emit(
            "ModelRolloutStatusChanged",
            {
                **self._audit_base(actor),
                "installation_id": rollout.installation_id,
                "rollout_id": rollout.rollout_id,
                "resource_id": rollout.rollout_id,
                "operation": rollout.operation.value,
                "deployment_id": deployment.deployment_id if deployment else None,
                "driver_id": deployment.driver_id if deployment else None,
                "driver_version": deployment.driver_version if deployment else None,
                "from_status": before.value if before else None,
                "to_status": after.value,
                "error_code": rollout.error_code,
            },
        )

    def _audit_model(self, model: Model, before: ModelStatus, after: ModelStatus) -> None:
        self.audit.emit(
            "ModelInstallationStatusChanged",
            {
                **self._audit_base(ACTOR_DEPLOY),
                "installation_id": model.installation_id,
                "resource_id": model.installation_id,
                "from_status": before.value,
                "to_status": after.value,
            },
        )


def _served_catalog(part: Any, version: str, live: list[Any]) -> dict[str, Any] | None:
    """``descriptor.catalog`` for ``version`` now serving, or None to leave it."""
    model = part.model
    if model is None or not model.descriptor:
        return None
    record = next((v for v in part.versions if v.version == version), None)
    return refresh_catalog(
        model.descriptor,
        version=version,
        trust=record.trust if record else None,
        trust_evidence=record.trust_evidence if record else None,
        locations=[d.location_id for d in live],
    )
