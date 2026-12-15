"""``deploy_model`` with the real ``sagemaker-async`` driver (tasks 1.3).

The driver runs against :class:`SageMakerFakeCloud`; the table is moto. These are the
paths whose behaviour comes from SageMaker: the ``FailureReason`` capacity
classification, the delete-wait-create retry, the post-InService scaling steps, the
async ``upgrade``/``upgrade_outcome`` pair and its three endings.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from models.runtime.errors import ErrorCode
from models.runtime.state.enums import DeploymentStatus, ModelStatus, RolloutStatus, VersionStatus
from models.runtime.workers.deploy_model.dispatcher import capacity_backoff

from .. import state_builders as b
from ..sagemaker_fake_cloud import SageMakerFakeCloud
from .support import World, add_version, install
from .test_deploy_model import cmd, endpoint_event

DS = DeploymentStatus
RS = RolloutStatus
CAPACITY = (
    "Unable to provision requested ML compute capacity due to InsufficientInstanceCapacity error"
)


def _endpoint(world: World, d: Any) -> str:
    return world.deployment(d).physical_names["endpointName"]


def _fail(cloud: SageMakerFakeCloud, name: str, reason: str) -> None:
    cloud.endpoints[name].update(EndpointStatus="Failed", FailureReason=reason, until_ready=0)


def _ready(world: World, cloud: SageMakerFakeCloud) -> tuple[Any, Any, Any]:
    m, d, r = install(world, sagemaker=True)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    got = world.deployment(d)
    assert got.status == DS.READY, got
    return m, got, r


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------


def test_install_applies_the_post_in_service_scaling_steps_and_persists_the_descriptor(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    sm_cloud.endpoint_ready_after_describes = 3
    m, d, r = install(sm, sagemaker=True)
    sm.dispatcher.handle_command(cmd("install", m.installation_id))
    got = sm.deployment(d)
    assert got.status == DS.PROVISIONING
    # The driver's deadline: provision_timeout_seconds (1800) + 30 min.
    assert got.deadline_at == b.NOW + timedelta(seconds=1800 + 1800)
    assert not sm_cloud.targets and not sm_cloud.alarms  # deferred until InService

    while sm_cloud.endpoints[_endpoint(sm, d)]["EndpointStatus"] != "InService":
        sm_cloud.clients().sagemaker.describe_endpoint(EndpointName=_endpoint(sm, d))
    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    got = sm.deployment(d)
    assert got.status == DS.READY
    assert sm_cloud.targets and sm_cloud.alarms  # scaling and alarms applied after InService
    descriptor = got.target_descriptor
    assert descriptor["endpoint_name"] == _endpoint(sm, d)
    assert descriptor["mode"] == "async" and descriptor["driver_id"] == b.SM_DRIVER
    assert sm.rollout(r).status == RS.COMPLETED
    assert sm.table.get_model(m.installation_id).aggregate_status == ModelStatus.READY


def test_capacity_failures_back_off_and_never_fail_before_the_rollout_deadline(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    sm_cloud.endpoint_ready_after_describes = 10_000  # stays Creating unless failed
    m, d, r = install(sm, sagemaker=True)
    sm.dispatcher.handle_command(cmd("install", m.installation_id))
    assert sm.deployment(d).status == DS.PROVISIONING

    for attempt in range(5):  # 15 + 30 + 60 + 120 + 240 min stays inside PT8H
        _fail(sm_cloud, _endpoint(sm, d), CAPACITY)
        sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d), "FAILED"))
        got = sm.deployment(d)
        assert got.status == DS.WAITING_FOR_CAPACITY, got
        assert got.capacity_attempts == attempt + 1
        assert got.deadline_at == sm.clock.now + capacity_backoff(attempt)
        assert "waiting_for_capacity" in (got.status_reason or "")
        assert sm.rollout(r).status == RS.RUNNING

        sm_cloud.calls.clear()
        sm.clock.now = got.deadline_at
        sm.reconciler.run()
        # Retry: delete the failed endpoint, wait until it is gone, create it again.
        events = [c for c in sm_cloud.calls if c[1] == _endpoint(sm, d)]
        assert events[0] == ("delete", _endpoint(sm, d)) and ("create", _endpoint(sm, d)) in events
        assert sm.deployment(d).status == DS.PROVISIONING
    assert DS.FAILED.value not in {t for _, t in sm.audit.transitions()}


def test_a_create_with_no_instance_past_the_launch_deadline_waits_for_capacity_at_once(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    """SageMaker keeps a no-capacity create 'Creating' for about an hour; we do not."""
    sm_cloud.endpoint_ready_after_describes = 10_000
    sm_cloud.endpoint_creation_time = b.NOW
    sm.driver._clock = lambda: sm.clock.now  # type: ignore[attr-defined]
    m, d, r = install(sm, sagemaker=True)
    sm.dispatcher.handle_command(cmd("install", m.installation_id))
    name = _endpoint(sm, d)
    assert sm.deployment(d).status == DS.PROVISIONING

    # Not due for its provisioning deadline: reconcile observes it and shows the wait.
    sm.clock.now = b.NOW + timedelta(minutes=5)
    sm.reconciler.run()
    got = sm.deployment(d)
    assert got.status == DS.PROVISIONING
    assert (got.status_reason or "").startswith("waiting for a machine since")

    sm.clock.now = b.NOW + timedelta(minutes=35)
    sm.reconciler.run()
    assert sm.deployment(d).status == DS.PROVISIONING  # a slow pool fallback is left alone

    sm.clock.now = b.NOW + timedelta(minutes=41)
    sm.reconciler.run()
    got = sm.deployment(d)
    assert got.status == DS.WAITING_FOR_CAPACITY, got
    assert "no GPU capacity for" in (got.status_reason or "")
    assert got.capacity_attempts == 1
    assert got.deadline_at == sm.clock.now + capacity_backoff(0)
    assert name not in sm_cloud.endpoints  # deleted, not left to come up unattended

    sm.clock.now = got.deadline_at
    sm_cloud.endpoint_creation_time = sm.clock.now  # the new endpoint's own clock starts
    sm.reconciler.run()  # the backoff retry creates it again
    assert sm.deployment(d).status == DS.PROVISIONING
    assert name in sm_cloud.endpoints


def test_a_started_instance_is_left_to_finish_past_the_launch_deadline(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    sm_cloud.endpoint_ready_after_describes = 10_000
    sm_cloud.endpoint_creation_time = b.NOW
    sm.driver._clock = lambda: sm.clock.now  # type: ignore[attr-defined]
    m, d, r = install(sm, sagemaker=True)
    sm.dispatcher.handle_command(cmd("install", m.installation_id))
    sm_cloud.endpoint_log_streams[_endpoint(sm, d)] = ["AllTraffic/i-0abc"]
    sm.clock.now = b.NOW + timedelta(minutes=50)
    sm.reconciler.run()
    got = sm.deployment(d)
    assert got.status == DS.PROVISIONING and got.capacity_attempts == 0
    assert _endpoint(sm, d) in sm_cloud.endpoints


def test_a_capacity_wait_past_the_rollout_deadline_is_cleaned_up_and_keeps_the_deploykey(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    sm_cloud.endpoint_ready_after_describes = 10_000
    m, d, r = install(sm, sagemaker=True)
    sm.dispatcher.handle_command(cmd("install", m.installation_id))
    _fail(sm_cloud, _endpoint(sm, d), CAPACITY)
    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    assert sm.deployment(d).status == DS.WAITING_FOR_CAPACITY

    sm.clock.now = b.NOW + timedelta(hours=8, minutes=1)
    sm.reconciler.run()
    got = sm.deployment(d)
    assert got.status == DS.FAILED
    assert got.error_code == ErrorCode.ROLLOUT_DEADLINE_EXCEEDED.value
    assert not sm_cloud.resource_names()  # deleted and verified
    key = sm.table.get_deploy_key(m.installation_id, "home", b.PROFILE, b.SM_DRIVER)
    assert key is not None and key.deployment_id == d.deployment_id
    rollout = sm.rollout(r)
    assert rollout.status == RS.ABORTED
    assert rollout.error_code == ErrorCode.ROLLOUT_DEADLINE_EXCEEDED.value


def test_another_failure_reason_fails_the_install(sm: World, sm_cloud: SageMakerFakeCloud) -> None:
    sm_cloud.endpoint_ready_after_describes = 10_000
    m, d, r = install(sm, sagemaker=True)
    sm.dispatcher.handle_command(cmd("install", m.installation_id))
    _fail(sm_cloud, _endpoint(sm, d), "The primary container did not pass the ping health check")
    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    got = sm.deployment(d)
    assert got.status == DS.FAILED and got.error_code == ErrorCode.PROVISION_FAILED.value
    assert "ping health check" in (got.status_reason or "")
    assert sm.rollout(r).status == RS.ABORTED


def test_removal_drains_for_the_in_flight_bound_then_deletes(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.async_backlog = 2  # requests are queued or running
    sm.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    got = sm.deployment(d)
    assert got.status == DS.DRAINING
    # invocation_timeout_seconds is the in-flight bound (the routing TTL was slept).
    assert got.deadline_at == b.NOW + timedelta(seconds=3600)
    sm.reconciler.run()
    assert sm.deployment(d).status == DS.DRAINING and sm_cloud.endpoints

    sm.clock.advance(seconds=3600)
    sm.reconciler.run()
    assert sm.deployment(d).status == DS.REMOVED
    assert not sm_cloud.resource_names() and not sm_cloud.registry
    assert sm.table.get_deploy_key(m.installation_id, "home", b.PROFILE, b.SM_DRIVER) is None


def test_removal_of_an_idle_endpoint_deletes_after_the_routing_ttl_without_the_in_flight_bound(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.async_backlog = 0
    sm_cloud.calls.clear()
    sm.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    assert sm.deployment(d).status == DS.REMOVED
    kinds = [kind for kind, _ in sm_cloud.calls]
    assert kinds[:2] == ["update", "sleep"]  # routing stopped and the TTL waited first
    assert not sm_cloud.resource_names()


def test_removal_with_no_backlog_datapoint_is_idle(sm: World, sm_cloud: SageMakerFakeCloud) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.async_backlog = None  # a scaled-to-zero endpoint that has not reported
    sm.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    assert sm.deployment(d).status == DS.REMOVED


def test_removal_keeps_the_in_flight_bound_when_the_backlog_is_unreadable(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.backlog_unreadable = True
    sm.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    got = sm.deployment(d)
    assert got.status == DS.DRAINING and got.deadline_at == b.NOW + timedelta(seconds=3600)


def test_a_draining_deployment_whose_backlog_cleared_is_removed_on_the_next_remove(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.async_backlog = 3
    sm.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    assert sm.deployment(d).status == DS.DRAINING
    sm_cloud.async_backlog = 0
    sm.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    assert sm.deployment(d).status == DS.REMOVED


def test_uninstall_waits_the_routing_ttl_and_the_in_flight_bound_before_any_delete(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    """/ task 1.8: a consumer holding a cached ``ready`` descriptor (≤ 60 s) can
    still submit while the Deployment drains, so nothing is deleted until the routing
    TTL has passed *and* the in-flight bound has elapsed."""
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.async_backlog = 1  # a request is running
    endpoint = d.physical_names["endpointName"] if d.physical_names else None
    sm_cloud.calls.clear()

    sm.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    got = sm.deployment(d)
    assert got.status == DS.DRAINING

    # Routing stopped first (the table's draining flag), then the routing TTL was waited,
    # and no resource has been deleted yet.
    kinds = [kind for kind, _ in sm_cloud.calls]
    assert kinds[:2] == ["update", "sleep"], sm_cloud.calls
    assert int(sm_cloud.calls[1][1]) >= 60
    assert "delete" not in kinds
    assert endpoint is None or endpoint in sm_cloud.endpoints

    # One second before the in-flight bound: still draining, still present.
    sm.clock.advance(seconds=3599)
    sm.reconciler.run()
    assert sm.deployment(d).status == DS.DRAINING
    assert "delete" not in [kind for kind, _ in sm_cloud.calls]

    sm.clock.advance(seconds=1)
    sm.reconciler.run()
    assert sm.deployment(d).status == DS.REMOVED
    assert not sm_cloud.resource_names()


def test_retry_after_a_provision_that_failed_after_create_model_recreates_it(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    """Gate-run regression: CreateModel succeeded, CreateEndpointConfig failed, and
    the worker's tag-conditioned IAM denies deleting what was never created. The retry
    must skip the absent resources, delete the orphaned model and provision again."""
    sm_cloud.fail_next_endpoint_config = True
    sm_cloud.deny_absent_deletes = True
    m, d, _ = install(sm, sagemaker=True)
    sm.dispatcher.handle_command(cmd("install", m.installation_id))
    failed = sm.deployment(d)
    assert failed.status == DS.FAILED, failed
    assert sm_cloud.models and not sm_cloud.configs and not sm_cloud.endpoints

    sm.dispatcher.handle_command(cmd("retry", m.installation_id))
    got = sm.deployment(d)
    assert got.status in (DS.PROVISIONING, DS.READY), got
    assert sm_cloud.endpoints and sm_cloud.configs
    assert len(sm_cloud.models) == 1  # the orphan was replaced, not left beside a new one


# ---------------------------------------------------------------------------
# Upgrade
# ---------------------------------------------------------------------------


def _upgrade(world: World, m: Any, to: str = "1.1.0") -> None:
    add_version(world, m, to, sagemaker=True)
    out = world.dispatcher.handle_command(cmd("upgrade", m.installation_id, toVersion=to))
    assert out.status == "ok", out


def _upgrade_rollout(world: World, m: Any) -> Any:
    (rollout,) = [
        r for r in world.table.read_model(m.installation_id).rollouts if r.operation == "upgrade"
    ]
    return rollout


def test_an_applied_upgrade_moves_the_current_version_and_cleans_up_after_the_drain_window(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    old_model = d.physical_names["modelName"]
    _upgrade(sm, m)
    got = sm.deployment(d)
    assert got.status == DS.UPDATING and got.desired_version == "1.1.0"
    assert sm.table.get_model(m.installation_id).aggregate_status == ModelStatus.UPGRADING

    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    got = sm.deployment(d)
    assert got.status == DS.READY and got.current_version == "1.1.0"
    assert got.physical_names["modelName"] != old_model
    assert got.target_descriptor["version"] == "1.1.0"
    assert {r["physical_id"] for r in got.deferred_cleanup} >= {old_model}
    rollout = _upgrade_rollout(sm, m)
    assert rollout.status == RS.COMPLETED
    assert (rollout.from_version, rollout.to_version) == (b.VERSION, "1.1.0")
    assert old_model in sm_cloud.models  # kept through the drain window
    # The Model now desires the version it serves (task 1.1a hand-off note).
    served = sm.table.get_model(m.installation_id)
    assert served.desired_version == "1.1.0"
    # ...and its descriptor says so too: same provider ID, current catalog block.
    assert served.descriptor["desired_version"] == "1.1.0"
    assert served.descriptor["provider_model_id"] == m.provider_model_id
    assert served.descriptor["catalog"]["locations"] == ["home"]

    sm.clock.advance(seconds=60 + 3600 + 1)
    sm.reconciler.run()
    assert old_model not in sm_cloud.models
    assert sm.deployment(d).deferred_cleanup == []
    assert sm.deployment(d).status == DS.READY


def test_a_rolled_back_upgrade_keeps_the_old_version_and_does_not_block_later_ones(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.update_mode = "rollback"
    _upgrade(sm, m)
    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    got = sm.deployment(d)
    assert got.status == DS.READY
    assert (got.current_version, got.desired_version) == (b.VERSION, b.VERSION)
    assert got.error_code == ErrorCode.UPGRADE_ROLLED_BACK.value
    rollout = _upgrade_rollout(sm, m)
    assert rollout.status == RS.ROLLED_BACK
    assert rollout.error_code == ErrorCode.UPGRADE_ROLLED_BACK.value
    assert sm.table.get_model(m.installation_id).desired_version == b.VERSION  # unchanged
    assert sm.table.get_model(m.installation_id).aggregate_status == ModelStatus.READY

    # A closed Rollout blocks neither a delete of the abandoned version nor a new upgrade.
    out = sm.dispatcher.handle_command(cmd("delete_version", m.installation_id, toVersion="1.1.0"))
    assert out.status == "ok", out
    versions = {v.version: v.status for v in sm.table.read_model(m.installation_id).versions}
    assert versions["1.1.0"] == VersionStatus.REMOVED
    sm_cloud.update_mode = "apply"
    _upgrade(sm, m, "1.2.0")
    assert sm.deployment(d).status == DS.UPDATING


def test_a_failed_restore_is_rollback_failed_and_blocks_a_new_rollout(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.update_mode = "rollback_failed"
    _upgrade(sm, m)
    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    got = sm.deployment(d)
    assert got.status == DS.FAILED and got.desired_version == b.VERSION
    rollout = _upgrade_rollout(sm, m)
    assert rollout.status == RS.ROLLBACK_FAILED and rollout.is_open
    assert rollout.deadline_at is None
    assert sm.metrics.last("RollbackFailed") == 1
    assert sm.table.get_model(m.installation_id).aggregate_status == ModelStatus.UNAVAILABLE

    add_version(sm, m, "1.2.0", sagemaker=True)
    out = sm.dispatcher.handle_command(cmd("upgrade", m.installation_id, toVersion="1.2.0"))
    assert out.status == "refused" and out.error_code == ErrorCode.ROLLOUT_IN_PROGRESS.value
    out = sm.dispatcher.handle_command(cmd("retry", m.installation_id))
    assert out.status == "refused" and out.error_code == ErrorCode.ROLLOUT_IN_PROGRESS.value
    out = sm.dispatcher.handle_command(
        cmd("delete_version", m.installation_id, toVersion=b.VERSION)
    )
    assert out.status == "refused" and out.error_code == ErrorCode.VERSION_IN_USE.value

    # The only recovery is uninstall, which closes the Rollout.
    sm_cloud.endpoints[_endpoint(sm, d)]["EndpointStatus"] = "Failed"
    out = sm.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    assert out.message == "removed", out
    assert sm.rollout(rollout).status == RS.ABORTED


def test_the_orphan_listing_reads_runtime_endpoints_only(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    _ready(sm, sm_cloud)
    sm_cloud.endpoints["ml-dev-model-orphan-0123456789"] = {"EndpointStatus": "InService"}
    sm_cloud.endpoints["ml-dev-modelctl-not-runtime"] = {"EndpointStatus": "InService"}
    sm_cloud.endpoints["other-ml-dev-model-x"] = {"EndpointStatus": "InService"}
    report = sm.reconciler.run()
    assert report.orphan_scan == "ok"
    assert report.orphans == ["ml-dev-model-orphan-0123456789"]
    assert "ml-dev-model-orphan-0123456789" in sm_cloud.endpoints  # reported, never deleted


def test_reconcile_finishes_an_update_whose_state_event_never_came(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    """Found live in a gate run: a location endpoint finished its update but no state
    event reached home, and reconcile only looked at updating members past their deadline,
    so the canary stayed updating for the whole provisioning window."""
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.update_mode = "pending"
    _upgrade(sm, m)
    assert sm.deployment(d).status == DS.UPDATING
    endpoint = sm_cloud.endpoints[_endpoint(sm, d)]
    endpoint.update(EndpointStatus="InService", EndpointConfigName=endpoint.pop("pending"))
    sm.clock.now = b.NOW + timedelta(minutes=3)  # well before the update deadline
    sm.reconciler.run()
    got = sm.deployment(d)
    assert got.status == DS.READY and got.current_version == "1.1.0"
    assert _upgrade_rollout(sm, m).status == RS.COMPLETED


def test_an_upgrade_in_flight_at_the_rollout_deadline_finishes_then_rolls_back(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    m, d, _ = _ready(sm, sm_cloud)
    sm_cloud.update_mode = "pending"
    _upgrade(sm, m)
    sm.clock.now = b.NOW + timedelta(hours=8, minutes=1)
    sm.reconciler.run()
    rollout = _upgrade_rollout(sm, m)
    assert rollout.status == RS.ABORTING  # waits for the member still updating
    assert sm.deployment(d).status == DS.UPDATING

    endpoint = sm_cloud.endpoints[_endpoint(sm, d)]
    endpoint.update(EndpointStatus="InService", EndpointConfigName=endpoint.pop("pending"))
    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    # The aborted upgrade finished on 1.1.0, so the abort upgrades it back.
    rollout = sm.rollout(rollout)
    assert rollout.status == RS.ROLLING_BACK
    assert rollout.error_code == ErrorCode.ROLLOUT_DEADLINE_EXCEEDED.value
    assert sm.deployment(d).status == DS.UPDATING
    endpoint = sm_cloud.endpoints[_endpoint(sm, d)]
    endpoint.update(EndpointStatus="InService", EndpointConfigName=endpoint.pop("pending"))
    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    got = sm.deployment(d)
    assert got.status == DS.READY and got.current_version == "1.0.0"
    assert sm.rollout(rollout).status == RS.ROLLED_BACK


def test_an_upgrade_provisions_and_keeps_the_target_versions_driver_config(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    """Gate-run regression: 1.0.1 changed only scale_in_idle_minutes, but the upgrade
    built every request from the Deployment's install-time config, so nothing changed."""
    m, d, _ = _ready(sm, sm_cloud)
    config = {**d.driver_config, "scale_in_idle_minutes": 10}
    add_version(sm, m, "1.1.0", sagemaker=True, driver_configs={d.driver_id: config})
    out = sm.dispatcher.handle_command(cmd("upgrade", m.installation_id, toVersion="1.1.0"))
    assert out.status == "ok", out
    sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
    got = sm.deployment(d)
    assert got.status == DS.READY and got.current_version == "1.1.0"
    assert got.driver_config["scale_in_idle_minutes"] == 10
    idle = next(a for n, a in sm_cloud.alarms.items() if n.endswith("-idlealarm"))
    assert idle["EvaluationPeriods"] == 10


def test_uninstall_inside_the_drain_window_after_two_upgrades_leaves_nothing(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    """Gate-run regression: three upgrades inside one drain window, then uninstall.
    Each applied upgrade replaced the deferred list, and removal ignored it, so older
    versions' models and configs (and their registry rows) were left behind."""
    m, d, _ = _ready(sm, sm_cloud)
    for to in ("1.1.0", "1.2.0"):
        _upgrade(sm, m, to)
        sm.dispatcher.handle_endpoint_event(endpoint_event(_endpoint(sm, d)))
        assert sm.deployment(d).current_version == to
    assert len(sm.deployment(d).deferred_cleanup) == 4  # two models and two configs
    sm.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    sm.clock.advance(seconds=3600)
    sm.reconciler.run()
    assert sm.deployment(d).status == DS.REMOVED
    assert not sm_cloud.resource_names()
    assert not sm_cloud.registry


def test_uninstall_of_an_install_that_never_got_names_completes(
    sm: World, sm_cloud: SageMakerFakeCloud
) -> None:
    """A build failure leaves no ``physicalNames`` and the driver cannot plan a spec for it:
    the uninstall must still finish and release the source key (it stayed cleanup_pending)."""
    m, d, _ = install(sm, sagemaker=True, status=DS.FAILED, physical_names={})
    assert not sm.deployment(d).physical_names
    _, driver = sm.dispatcher._driver_for(sm.deployment(d))

    def _cannot_plan(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no ready artifact set to plan from")

    driver.plan = _cannot_plan  # type: ignore[method-assign]
    sm.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    assert sm.deployment(d).status == DS.REMOVED
    assert sm.table.get_model(m.installation_id).aggregate_status == ModelStatus.REMOVED
    assert sm.table.get_source(m.source_key) is None
    assert not sm_cloud.resource_names()
