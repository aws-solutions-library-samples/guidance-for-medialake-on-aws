"""The reconcile job against moto and ``fake-local``."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest

from models.runtime.drivers.base import Observed, ProbeResult
from models.runtime.errors import ErrorCode
from models.runtime.state.enums import DeploymentStatus, ModelStatus, RolloutStatus
from models.runtime.workers.deploy_model import handler as worker
from models.runtime.workers.deploy_model.ports import ACTOR_RECONCILE

from .. import state_builders as b
from .support import World, install
from .test_deploy_model import cmd, ready

DS = DeploymentStatus
RS = RolloutStatus
CAPACITY = Observed(phase="failed", reason="waiting_for_capacity: insufficient capacity")


def test_a_ready_deployment_whose_resource_is_missing_fails_resource_missing(
    world: World,
) -> None:
    m, d, _ = ready(world)
    world.driver.cloud.resources.pop(d.physical_names["endpoint"])
    report = world.reconciler.run()
    assert report.acted["deployment:probe"] == 1
    got = world.deployment(d)
    assert got.status == DS.FAILED and got.error_code == ErrorCode.RESOURCE_MISSING.value
    assert world.metrics.last("ResourceMissing") == 1
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.UNAVAILABLE
    (event,) = [
        e for e in world.audit.of("ModelDeploymentStatusChanged") if e["to_status"] == "failed"
    ]
    assert event["actor_id"] == ACTOR_RECONCILE and event["error_code"] == "RESOURCE_MISSING"
    assert event["location_id"] == "home" and event["driver_id"] == "fake-local"


def test_an_unhealthy_probe_also_fails_and_a_degraded_one_does_not(world: World) -> None:
    m, d, _ = ready(world)
    world.driver.probe_override[d.deployment_id] = ProbeResult(health="degraded")
    world.reconciler.run()
    assert world.deployment(d).status == DS.READY
    world.driver.probe_override[d.deployment_id] = ProbeResult(health="unhealthy", reason="5xx")
    world.reconciler.run()
    assert world.deployment(d).error_code == ErrorCode.RESOURCE_MISSING.value


def test_a_provisioning_deployment_past_its_deadline_fails_deadline_exceeded(
    world: World,
) -> None:
    m, d, r = install(world)
    world.driver.observe_override[d.deployment_id] = Observed(phase="provisioning")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    world.clock.advance(minutes=30)
    world.reconciler.run()
    assert world.deployment(d).status == DS.PROVISIONING  # not due yet
    world.clock.advance(minutes=31)
    world.reconciler.run()
    got = world.deployment(d)
    assert got.status == DS.FAILED and got.error_code == ErrorCode.DEADLINE_EXCEEDED.value
    assert world.rollout(r).status == RS.ABORTED


def test_a_provisioning_deployment_that_became_ready_is_finished_before_its_deadline(
    world: World,
) -> None:
    """No state-change event (lambda-container): the next reconcile pass observes it."""
    m, d, _ = install(world)
    world.driver.observe_override[d.deployment_id] = Observed(phase="provisioning")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    world.reconciler.run()
    assert world.deployment(d).status == DS.PROVISIONING
    world.driver.observe_override.pop(d.deployment_id)
    world.clock.advance(minutes=15)
    report = world.reconciler.run()
    assert report.acted["deployment:observe-provisioning"] == 1
    got = world.deployment(d)
    assert got.status == DS.READY and got.target_descriptor is not None


def test_waiting_for_capacity_is_retried_on_its_backoff_deadline(world: World) -> None:
    m, d, r = install(world)
    world.driver.observe_override[d.deployment_id] = CAPACITY
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    got = world.deployment(d)
    assert got.status == DS.WAITING_FOR_CAPACITY
    assert got.deadline_at == b.NOW + timedelta(minutes=15)

    world.driver.observe_override.clear()
    world.driver.calls.clear()
    world.clock.advance(minutes=15)
    world.reconciler.run()
    assert world.driver.calls == [("delete", d.deployment_id), ("provision", d.deployment_id)]
    assert world.deployment(d).status == DS.READY
    assert world.deployment(d).capacity_attempts == 0
    assert world.rollout(r).status == RS.COMPLETED


def test_a_partial_deadline_cleanup_is_cleanup_pending_then_failed_deadline_exceeded(
    world: World,
) -> None:
    m, d, r = install(world)
    world.driver.observe_override[d.deployment_id] = CAPACITY
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    world.driver.cloud.fail_delete.add(world.deployment(d).physical_names["endpoint"])

    world.clock.now = b.NOW + timedelta(hours=8, minutes=1)
    world.reconciler.run()
    got = world.deployment(d)
    assert got.status == DS.CLEANUP_PENDING
    key = world.table.get_deploy_key(m.installation_id, "home", b.PROFILE, "fake-local")
    assert key is not None and key.deployment_id == d.deployment_id
    rollout = world.rollout(r)
    assert rollout.status == RS.ABORTING
    assert rollout.error_code == ErrorCode.ROLLOUT_DEADLINE_EXCEEDED.value

    world.driver.cloud.fail_delete.clear()
    world.clock.advance(hours=1)
    world.reconciler.run()
    got = world.deployment(d)
    assert got.status == DS.FAILED  # never removed: the deadline exception
    assert got.error_code == ErrorCode.ROLLOUT_DEADLINE_EXCEEDED.value
    assert world.table.get_deploy_key(m.installation_id, "home", b.PROFILE, "fake-local")
    assert world.rollout(r).status == RS.ABORTED


def test_a_rollout_stuck_aborting_past_its_bound_is_rollback_failed(world: World) -> None:
    m = b.model()
    stuck = b.rollout(m, status=RS.ABORTING, deadline_at=b.NOW + timedelta(hours=1))
    m, d, r = install(
        world,
        model=m,
        rollout=stuck,
        status=DS.CLEANUP_PENDING,
        error_code="CLEANUP_UNVERIFIED",
        deadline_at=b.NOW + timedelta(days=30),
    )
    world.clock.advance(minutes=59)
    world.reconciler.run()
    assert world.rollout(r).status == RS.ABORTING

    world.clock.advance(minutes=2)
    world.reconciler.run()
    rollout = world.rollout(r)
    assert rollout.status == RS.ROLLBACK_FAILED and rollout.deadline_at is None
    assert world.metrics.last("RollbackFailed") == 1
    (event,) = [
        e
        for e in world.audit.of("ModelRolloutStatusChanged")
        if e["to_status"] == "rollback_failed"
    ]
    assert event["actor_id"] == ACTOR_RECONCILE and event["from_status"] == "aborting"
    # No further automatic step: later runs leave it alone.
    before = world.rollout(r)
    world.clock.advance(days=2)
    world.reconciler.run()
    assert world.rollout(r) == before


def test_reconcile_never_touches_cleanup_abandoned_or_rollback_failed(world: World) -> None:
    m = b.model()
    failed_rollout = b.rollout(m, status=RS.ROLLBACK_FAILED)
    m, d, r = install(
        world,
        model=m,
        rollout=failed_rollout,
        status=DS.CLEANUP_ABANDONED,
        error_code="CLEANUP_ABANDONED",
        physical_names={
            "endpointName": "ml-dev-model-abandoned-0123456789",
            "endpoint": "ml-dev-model-abandoned-0123456789",
            "model": "x",
        },
    )
    before_d, before_r = world.deployment(d), world.rollout(r)
    for _ in range(3):
        world.clock.advance(days=3)
        world.reconciler.run()
    assert world.deployment(d) == before_d
    assert world.rollout(r) == before_r
    assert world.driver.calls == []
    assert world.audit.of("ModelDeploymentStatusChanged") == []


def test_reconcile_publishes_the_alarm_gauges(world: World) -> None:
    ready(world)
    install(world, model=b.model(model_id="whisper-small"))  # left queued
    world.reconciler.run()
    assert world.metrics.last("Deployments", status="ready") == 1
    assert world.metrics.last("Deployments", status="queued") == 1
    assert world.metrics.last("Deployments", status="failed") == 0
    assert world.metrics.last("CleanupPending") == 0
    assert world.metrics.last("RollbackFailed") == 0
    assert world.metrics.last("ResourceMissing") == 0
    assert world.metrics.flushes == 1


def test_orphans_are_reported_with_the_audit_fields_and_never_deleted(world: World) -> None:
    ready(world)
    orphan = "ml-dev-model-orphan-0123456789"
    world.driver.cloud.resources[orphan] = {"type": "fake_endpoint", "model": "m"}
    world.driver.cloud.resources["ml-dev-modelctl-api"] = {"type": "fake_endpoint", "model": "m"}
    report = world.reconciler.run()
    assert report.orphans == [orphan] and report.orphan_scan == "ok"
    assert orphan in world.driver.cloud.resources
    (event,) = world.audit.of("ModelOrphanFound")
    assert event["physical_name"] == orphan and event["action_taken"] == "reported"
    assert (event["driver_id"], event["driver_version"], event["location_id"]) == (
        "fake-local",
        "1.0.0",
        "home",
    )
    assert event["actor_id"] == ACTOR_RECONCILE
    assert world.metrics.last("OrphansFound") == 1


def test_an_orphan_listing_error_fails_closed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready(world)

    def boom(prefix: str) -> list[str]:
        raise RuntimeError("ListEndpoints throttled")

    monkeypatch.setattr(world.driver.cleanup, "list_names", boom)
    report = world.reconciler.run()
    assert report.orphan_scan == "failed" and report.orphans == []
    assert world.audit.of("ModelOrphanFound") == []


def test_a_locked_model_is_skipped_by_reconcile(world: World) -> None:
    m, d, _ = ready(world)
    world.driver.cloud.resources.pop(d.physical_names["endpoint"])
    world.table.acquire_lock(m.installation_id, "someone-else", now=b.NOW, ttl=timedelta(hours=1))
    report = world.reconciler.run()
    assert report.skipped_locked == 1
    assert world.deployment(d).status == DS.READY


def test_the_handler_runs_reconcile_for_the_schedule_input(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready(world)
    monkeypatch.setattr(worker, "build_runtime", lambda: (world.dispatcher, world.reconciler))
    out: dict[str, Any] = worker.handler({"action": "reconcile"}, MagicMock())
    assert out["action"] == "reconcile" and out["acted"] == {"deployment:probe": 1}


def test_a_failed_deployment_raises_the_stale_gauge_after_an_hour(world: World) -> None:
    """``failed`` older than 1 h alarms; the age is from entering ``failed``."""
    m, d, _ = ready(world)
    world.driver.cloud.resources.pop(d.physical_names["endpoint"])
    world.reconciler.run()  # ready → failed RESOURCE_MISSING
    assert world.deployment(d).status == DS.FAILED
    assert world.metrics.last("FailedOverOneHour") == 0
    world.clock.advance(minutes=61)
    world.reconciler.run()
    assert world.metrics.last("FailedOverOneHour") == 1
    assert world.metrics.last("ReconcileRuns") == 1


def test_lifecycle_metrics_count_installs_failures_and_provision_time(world: World) -> None:
    m, d, _ = ready(world)
    points = [(n, dims) for n, _, dims in world.metrics.points]
    dims = {"driverId": d.driver_id, "locationId": d.location_id}
    assert ("ModelInstalls", dims) in points
    seconds = world.metrics.last("ModelProvisionSeconds", **dims)
    assert seconds is not None and seconds >= 0
    world.driver.cloud.resources.pop(d.physical_names["endpoint"])
    world.reconciler.run()
    assert world.metrics.last("ModelInstallFailures", **dims, code="RESOURCE_MISSING") == 1
