"""Rollouts in waves.

Members sit in two locations, ``canary`` and ``home``. With no remote drivers the dispatcher runs
every Deployment on the local fake driver, so only the wave logic is under test here.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from models.runtime.drivers.base import Observed
from models.runtime.errors import ErrorCode
from models.runtime.infra.runtime_table import InstallRequest
from models.runtime.state.entities import Location, LocationDriver, RolloutWave, SatelliteRef
from models.runtime.state.enums import (
    DeploymentStatus as DS,
)
from models.runtime.state.enums import (
    LocationKind,
    LocationStatus,
    ModelStatus,
    OnPartialFailure,
    PlacementStrategy,
    RolloutOperation,
    SatelliteAttachment,
)
from models.runtime.state.enums import (
    RolloutStatus as RS,
)
from models.runtime.state.placement import (
    AbortThresholds,
    RolloutPolicy,
    RolloutWaveSpec,
)
from models.runtime.state.rollout_waves import resolve_waves

from .. import state_builders as b
from .support import FAKE_CONFIG, World, add_version, upgrade_rollout
from .test_deploy_model import cmd, endpoint_event

CANARY = "loc-canary"
SAT = SatelliteRef(tenant_id="PLATFORM", satellite_id="sat-1")


def _policy(*, bake: str | None = "PT30M", **update: Any):  # noqa: ANN202
    members = [
        b.home_member(driver="fake-local", image_key=b.FAKE_IMAGE_KEY),
        b.home_member(location_id=CANARY, driver="fake-local", image_key=b.FAKE_IMAGE_KEY),
    ]
    rollout = RolloutPolicy(
        waves=[
            RolloutWaveSpec(name="canary", members=[CANARY], bake=bake, deadline="PT2H"),
            RolloutWaveSpec(name="rest", members="*", deadline="PT4H"),
        ],
        abort=update.pop("abort", AbortThresholds()),
    )
    return b.single_home_policy(
        strategy=PlacementStrategy.ACTIVE_ACTIVE, members=members, rollout=rollout, **update
    )


def _install(world: World, **policy: Any) -> tuple[Any, dict[str, Any], Any]:
    world.table.put_location(
        Location(
            location_id=CANARY,
            kind=LocationKind.SATELLITE,
            satellite_ref=SAT,
            satellite_attachment=SatelliteAttachment.ATTACHED,
            attached_satellite_ref=SAT.ref,
            status=LocationStatus.ENABLED,
            drivers=[LocationDriver(id="fake-local", version_range=">=1 <2")],
        ),
        expected_record_version=None,
    )
    placement = _policy(**policy)
    m = b.model(placement=placement)
    waves = resolve_waves(placement, now=b.NOW)
    r = b.rollout(
        m,
        waves=waves,
        on_partial_failure=placement.on_partial_failure,
        abort=placement.rollout.abort,
    )
    ds = {
        loc: b.deployment(
            m,
            driver_id="fake-local",
            image_key=b.FAKE_IMAGE_KEY,
            status=DS.QUEUED,
            driver_config=dict(FAKE_CONFIG),
            location_id=loc,
            created_by_rollout_id=r.rollout_id,
        )
        for loc in (CANARY, "home")
    }
    world.table.install(
        InstallRequest(
            idempotency_key=f"idem-{m.installation_id}",
            payload_digest="d" * 64,
            model=m,
            version=b.version(m.installation_id),
            artifact_sets=[b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY)],
            deployments=list(ds.values()),
            rollout=r,
            now=b.NOW,
        )
    )
    return m, ds, r


def test_a_next_wave_member_that_provisions_later_completes_the_rollout(world: World) -> None:
    """Found live in a gate run: home, in the last wave, became ready from
    ``provisioning`` minutes after the wave started, and the Rollout stayed running."""
    m, ds, r = _install(world, bake="PT10M")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    home = ds["home"]
    world.driver.observe_override[home.deployment_id] = Observed(phase="provisioning")
    world.clock.now = b.NOW + timedelta(minutes=11)
    world.reconciler.run()
    assert world.deployment(home).status == DS.PROVISIONING
    world.driver.observe_override.clear()
    world.clock.now = b.NOW + timedelta(minutes=14)
    name = world.deployment(home).physical_names["endpointName"]
    world.dispatcher.handle_endpoint_event(endpoint_event(name))
    assert world.deployment(home).status == DS.READY
    assert world.rollout(r).status == RS.COMPLETED


def test_reconcile_does_not_start_a_member_before_its_wave(world: World) -> None:
    """Found live in a gate run: home waited for artifacts in the second wave, its
    deadline passed during the canary bake, and reconcile provisioned it early. When the
    wave then started, home was already ready, nothing advanced the Rollout and it stayed
    running."""
    m, ds, r = _install(world, bake="PT10M")
    home = ds["home"]
    world.table.transition_deployment(
        m.installation_id,
        home.deployment_id,
        expected=(DS.QUEUED,),
        to=DS.WAITING_FOR_ARTIFACTS,
        now=b.NOW,
        deadline_at=b.NOW + timedelta(minutes=1),
    )
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.rollout(r).status == RS.BAKING
    world.clock.now = b.NOW + timedelta(minutes=5)
    world.reconciler.run()
    assert world.deployment(home).status == DS.WAITING_FOR_ARTIFACTS  # not before its wave
    world.clock.now = b.NOW + timedelta(minutes=11)
    world.reconciler.run()
    assert world.deployment(home).status == DS.READY
    assert world.rollout(r).status == RS.COMPLETED


def test_a_wave_whose_members_are_already_settled_closes_at_once(world: World) -> None:
    m, ds, r = _install(world, bake="PT10M")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    home = ds["home"]
    # However it got there, home is ready on the target version before its wave starts.
    world.table.transition_deployment(
        m.installation_id,
        home.deployment_id,
        expected=(DS.QUEUED,),
        to=DS.READY,
        now=b.NOW,
        set_fields={"current_version": b.VERSION},
    )
    world.clock.now = b.NOW + timedelta(minutes=11)
    world.reconciler.run()
    assert world.rollout(r).status == RS.COMPLETED


def test_waves_run_in_order_with_the_canary_bake(world: World) -> None:
    m, ds, r = _install(world)
    out = world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert out.deployments == {ds[CANARY].deployment_id: "ready"}
    assert world.deployment(ds["home"]).status == DS.QUEUED  # the next wave waits
    baking = world.rollout(r)
    assert baking.status == RS.BAKING and baking.waves[0].state == "baking"
    assert baking.deadline_at == b.NOW + timedelta(minutes=30)

    # Before the bake ends nothing moves; at its end the next wave starts and finishes.
    world.clock.now = b.NOW + timedelta(minutes=10)
    world.reconciler.run()
    assert world.deployment(ds["home"]).status == DS.QUEUED
    world.clock.now = b.NOW + timedelta(minutes=31)
    world.reconciler.run()
    assert world.deployment(ds["home"]).status == DS.READY
    done = world.rollout(r)
    assert done.status == RS.COMPLETED and [w.state for w in done.waves] == ["done", "done"]
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.READY


def test_a_wave_without_bake_starts_the_next_at_once(world: World) -> None:
    m, ds, r = _install(world, bake=None)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.deployment(ds["home"]).status == DS.READY
    assert world.rollout(r).status == RS.COMPLETED


def test_a_failed_canary_under_keep_successful_stops_later_waves(world: World) -> None:
    m, ds, r = _install(world)
    world.driver.observe_override[ds[CANARY].deployment_id] = Observed(phase="failed", reason="x")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.deployment(ds[CANARY]).status == DS.FAILED
    later = world.deployment(ds["home"])
    assert later.status == DS.FAILED and later.error_code == ErrorCode.ROLLOUT_ABORTED.value
    aborted = world.rollout(r)
    assert aborted.status == RS.ABORTED and [w.state for w in aborted.waves] == ["aborted"] * 2
    assert ("provision", ds["home"].deployment_id) not in world.driver.calls


def test_a_failure_below_the_threshold_settles_the_wave(world: World) -> None:
    m, ds, r = _install(world, bake=None, abort=AbortThresholds(max_failed_deployments=2))
    world.driver.observe_override[ds[CANARY].deployment_id] = Observed(phase="failed", reason="x")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.deployment(ds["home"]).status == DS.READY
    assert world.rollout(r).status == RS.COMPLETED


def test_rollback_all_removes_every_deployment_the_rollout_created(world: World) -> None:
    m, ds, r = _install(world, bake=None, on_partial_failure=OnPartialFailure.ROLLBACK_ALL)
    # The canary passes, the second wave fails: rollback-all removes both.
    world.driver.observe_override[ds["home"].deployment_id] = Observed(phase="failed", reason="x")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    for loc in (CANARY, "home"):
        assert world.deployment(ds[loc]).status == DS.REMOVED, loc
    assert world.rollout(r).status == RS.ROLLED_BACK
    assert ("delete", ds[CANARY].deployment_id) in world.driver.calls


def test_a_canary_that_never_finishes_aborts_and_starts_no_later_wave(world: World) -> None:
    m, ds, r = _install(world)
    world.driver.observe_override[ds[CANARY].deployment_id] = Observed(phase="provisioning")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    world.clock.now = b.NOW + timedelta(hours=2, minutes=1)
    world.reconciler.run()
    # The canary's own provisioning deadline fails it first; that failure aborts the Rollout.
    assert world.rollout(r).status == RS.ABORTED
    assert world.deployment(ds[CANARY]).status == DS.FAILED
    later = world.deployment(ds["home"])
    assert later.status == DS.FAILED and later.error_code == ErrorCode.ROLLOUT_ABORTED.value
    assert ("provision", ds["home"].deployment_id) not in world.driver.calls


def test_an_upgrade_runs_in_the_same_waves(world: World) -> None:
    m, ds, r = _install(world, bake=None)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.rollout(r).status == RS.COMPLETED
    add_version(world, m, "1.1.0")
    up = upgrade_rollout(m, to_version="1.1.0").model_copy(
        update={"waves": resolve_waves(_policy(bake=None), now=b.NOW)}
    )
    world.table.put_new(up)
    world.dispatcher.handle_command(cmd("upgrade", m.installation_id, toVersion="1.1.0"))
    assert world.deployment(ds[CANARY]).current_version == "1.1.0"
    assert world.deployment(ds["home"]).current_version == "1.1.0"
    assert world.rollout(up).status == RS.COMPLETED
    assert up.operation == RolloutOperation.UPGRADE


def test_an_upgrade_that_waited_for_its_artifacts_is_continued_by_reconcile(
    world: World,
) -> None:
    """Found live in a gate run: the upgrade command ran before the location's replica
    of the new version was ready, so the canary was left on the old version; nothing sent
    the upgrade again once the replica was ready, and the Rollout stayed running."""
    from models.runtime.infra.runtime_table import _marshal, to_item
    from models.runtime.state.enums import ArtifactSetStatus, ImageBuildStatus

    m, ds, r = _install(world, bake=None)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    add_version(world, m, "1.1.0")
    pending = b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY, v="1.1.0").model_copy(
        update={"status": ArtifactSetStatus.BUILDING}
    )
    pending.images[b.FAKE_IMAGE_KEY].status = ImageBuildStatus.BUILDING
    world.table.client.put_item(TableName=world.table.table_name, Item=_marshal(to_item(pending)))
    up = upgrade_rollout(m, to_version="1.1.0").model_copy(
        update={"waves": resolve_waves(_policy(bake=None), now=b.NOW)}
    )
    world.table.put_new(up)
    world.dispatcher.handle_command(cmd("upgrade", m.installation_id, toVersion="1.1.0"))
    assert world.deployment(ds[CANARY]).current_version == b.VERSION  # waits for artifacts
    ready = b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY, v="1.1.0")
    world.table.client.put_item(TableName=world.table.table_name, Item=_marshal(to_item(ready)))
    world.clock.now = b.NOW + timedelta(minutes=5)
    world.reconciler.run()
    assert world.deployment(ds[CANARY]).current_version == "1.1.0"
    assert world.deployment(ds["home"]).current_version == "1.1.0"
    assert world.rollout(up).status == RS.COMPLETED


class _Rates:
    """Fake per-Deployment outcome counts: ``{deploymentId: (succeeded, failed)}``."""

    def __init__(self, counts: dict[str, tuple[int, int]]) -> None:
        self.counts_by = counts
        self.asked: list[tuple[str, Any, Any]] = []

    def counts(self, deployment_id, *, start, end):  # noqa: ANN001, ANN201
        from models.runtime.workers.deploy_model.ports import OutcomeCounts

        self.asked.append((deployment_id, start, end))
        ok, bad = self.counts_by.get(deployment_id, (0, 0))
        return OutcomeCounts(succeeded=ok, failed=bad)


def test_a_canary_over_the_error_rate_aborts_and_goes_back(world: World) -> None:
    """``abort.maxErrorRatePct``: the canary's failures over the window stop the rollout
    before its bake ends, and the canary returns to the previous version."""
    m, ds, up = _upgrading(world)
    assert world.rollout(up).status == RS.BAKING
    rates = _Rates({ds[CANARY].deployment_id: (90, 10)})  # 10% > the default 5%
    world.dispatcher._error_rates = rates  # type: ignore[attr-defined]
    world.clock.now = b.NOW + timedelta(minutes=5)  # mid-bake
    world.reconciler.run()
    rollout = world.rollout(up)
    assert rollout.error_code == ErrorCode.ROLLOUT_ERROR_RATE_EXCEEDED.value
    assert "10 of 100 invocations failed" in (rollout.status_reason or "")
    for loc in (CANARY, "home"):
        assert world.deployment(ds[loc]).current_version == b.VERSION
    assert rollout.status in (RS.ROLLED_BACK, RS.ABORTED)
    # The window starts at the bake, never before it.
    (_, start, _end) = rates.asked[0]
    assert start >= b.NOW


@pytest.mark.parametrize("counts", [(96, 4), (0, 0)])
def test_a_canary_within_the_error_rate_or_without_traffic_completes(
    world: World, counts: tuple[int, int]
) -> None:
    m, ds, up = _upgrading(world)
    world.dispatcher._error_rates = _Rates({ds[CANARY].deployment_id: counts})  # type: ignore[attr-defined]
    world.clock.now = b.NOW + timedelta(minutes=5)
    world.reconciler.run()
    assert world.rollout(up).status == RS.BAKING
    world.clock.now = b.NOW + timedelta(minutes=31)
    world.reconciler.run()
    assert world.rollout(up).status == RS.COMPLETED
    assert world.deployment(ds["home"]).current_version == "1.1.0"


def _refuse_upgrades(world: World, refuse: dict[str, str]) -> None:
    """``refuse[deploymentId] = version``: an upgrade of it to that version is rolled back."""
    real = world.driver.upgrade

    def upgrade(deployment, to_version):  # noqa: ANN001, ANN202
        if refuse.get(deployment.deployment_id) == to_version.version:
            result = real(deployment, to_version)
            return result.model_copy(
                update={"succeeded": False, "previous_version_preserved": True}
            )
        return real(deployment, to_version)

    world.driver.upgrade = upgrade


def _upgrading(world: World, *, bake: str | None = "PT30M") -> tuple[Any, dict[str, Any], Any]:
    m, ds, r = _install(world, bake=None)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.rollout(r).status == RS.COMPLETED
    add_version(world, m, "1.1.0")
    up = upgrade_rollout(m, to_version="1.1.0").model_copy(
        update={"waves": resolve_waves(_policy(bake=bake), now=b.NOW)}
    )
    world.table.put_new(up)
    world.dispatcher.handle_command(cmd("upgrade", m.installation_id, toVersion="1.1.0"))
    return m, ds, up


def test_a_rolled_back_second_wave_upgrades_the_canary_back(world: World) -> None:
    m, ds, up = _upgrading(world)
    assert world.deployment(ds[CANARY]).current_version == "1.1.0"
    assert world.deployment(ds["home"]).current_version == b.VERSION  # waits for the bake
    assert world.rollout(up).status == RS.BAKING
    _refuse_upgrades(world, {ds["home"].deployment_id: "1.1.0"})
    world.clock.now = b.NOW + timedelta(minutes=31)
    world.reconciler.run()
    for loc in (CANARY, "home"):
        got = world.deployment(ds[loc])
        assert got.status == DS.READY and got.current_version == b.VERSION, loc
    rollout = world.rollout(up)
    assert rollout.status == RS.ROLLED_BACK
    assert rollout.error_code == ErrorCode.UPGRADE_ROLLED_BACK.value


def test_a_failed_restore_ends_rollback_failed_and_refuses_new_work(world: World) -> None:
    m, ds, up = _upgrading(world)
    _refuse_upgrades(
        world, {ds["home"].deployment_id: "1.1.0", ds[CANARY].deployment_id: b.VERSION}
    )
    world.clock.now = b.NOW + timedelta(minutes=31)
    world.reconciler.run()
    assert world.rollout(up).status == RS.ROLLBACK_FAILED
    assert world.deployment(ds[CANARY]).current_version == "1.1.0"  # mixed versions remain
    assert world.metrics.last("RollbackFailed") == 1
    # No further automatic step: another reconcile changes nothing.
    world.clock.now = b.NOW + timedelta(hours=3)
    world.reconciler.run()
    assert world.rollout(up).status == RS.ROLLBACK_FAILED
    out = world.dispatcher.handle_command(cmd("upgrade", m.installation_id, toVersion="1.1.0"))
    assert out.status != "ok"
    # Both members still serve, so the minReady rule makes it degraded, not unavailable.
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.DEGRADED


def test_an_administrator_abort_during_the_bake_keeps_the_canary(world: World) -> None:
    m, ds, r = _install(world)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.rollout(r).status == RS.BAKING
    out = world.dispatcher.handle_command(
        cmd("abort_rollout", m.installation_id, rolloutId=r.rollout_id, actor="admin-1")
    )
    assert out.status == "ok", out
    aborted = world.rollout(r)
    assert aborted.status == RS.ABORTED and aborted.error_code == ErrorCode.ROLLOUT_ABORTED.value
    assert world.deployment(ds[CANARY]).status == DS.READY  # keep-successful
    assert world.deployment(ds["home"]).status == DS.FAILED  # never started; retry can
    events = world.audit.of("ModelRolloutStatusChanged")
    assert (events[-1]["actor_id"], events[-1]["actor_type"]) == ("admin-1", "user")
    # Aborting a closed Rollout does nothing.
    again = world.dispatcher.handle_command(
        cmd("abort_rollout", m.installation_id, rolloutId=r.rollout_id)
    )
    assert again.status == "ignored"


def test_an_administrator_abort_of_an_upgrade_restores_the_canary(world: World) -> None:
    m, ds, up = _upgrading(world)
    world.dispatcher.handle_command(
        cmd("abort_rollout", m.installation_id, rolloutId=up.rollout_id)
    )
    assert world.rollout(up).status == RS.ROLLED_BACK
    assert world.deployment(ds[CANARY]).current_version == b.VERSION


def test_retrying_a_failed_rollback_finishes_it(world: World) -> None:
    m, ds, up = _upgrading(world)
    refuse = {ds["home"].deployment_id: "1.1.0", ds[CANARY].deployment_id: b.VERSION}
    _refuse_upgrades(world, refuse)
    world.clock.now = b.NOW + timedelta(minutes=31)
    world.reconciler.run()
    assert world.rollout(up).status == RS.ROLLBACK_FAILED
    refuse.clear()  # the restore works now
    out = world.dispatcher.handle_command(
        cmd("retry_rollback", m.installation_id, rolloutId=up.rollout_id)
    )
    assert out.status == "ok", out
    assert world.rollout(up).status == RS.ROLLED_BACK
    for loc in (CANARY, "home"):
        assert world.deployment(ds[loc]).current_version == b.VERSION, loc
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.READY


def test_an_added_deployment_is_provisioned_by_its_add_rollout(world: World) -> None:
    m, ds, r = _install(world, bake=None)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.rollout(r).status == RS.COMPLETED
    add = b.rollout(
        m,
        operation=RolloutOperation.ADD_DEPLOYMENT,
        waves=[RolloutWave(name="add", members=["loc-new"], deadline="PT2H", state="running")],
    )
    world.table.put_location(
        Location(
            location_id="loc-new",
            kind=LocationKind.SATELLITE,
            satellite_ref=SAT,
            satellite_attachment=SatelliteAttachment.ATTACHED,
            attached_satellite_ref=SAT.ref,
            status=LocationStatus.ENABLED,
            drivers=[LocationDriver(id="fake-local", version_range=">=1 <2")],
        ),
        expected_record_version=None,
    )
    new = b.deployment(
        m,
        driver_id="fake-local",
        image_key=b.FAKE_IMAGE_KEY,
        status=DS.QUEUED,
        driver_config=dict(FAKE_CONFIG),
        location_id="loc-new",
        created_by_rollout_id=add.rollout_id,
    )
    world.table.put_new(add)
    token = world.table.get_model(m.installation_id).version_token
    world.table.add_deployment(new, expected_version_token=token, now=b.NOW)
    out = world.dispatcher.handle_command(
        cmd("install", m.installation_id, deploymentId=new.deployment_id)
    )
    assert out.deployments == {new.deployment_id: "ready"}, out
    assert world.rollout(add).status == RS.COMPLETED


def _placement_rollout(world: World, *, fail_new: bool = False):  # noqa: ANN202
    """Installed on canary + home; a placement Rollout moves the canary member to loc-new."""
    m, ds, r = _install(world, bake=None)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    world.table.put_location(
        Location(
            location_id="loc-new",
            kind=LocationKind.SATELLITE,
            satellite_ref=SAT,
            satellite_attachment=SatelliteAttachment.ATTACHED,
            attached_satellite_ref=SAT.ref,
            status=LocationStatus.ENABLED,
            drivers=[LocationDriver(id="fake-local", version_range=">=1 <2")],
        ),
        expected_record_version=None,
    )
    old = world.table.get_model(m.installation_id).placement
    rollout = b.rollout(
        m,
        operation=RolloutOperation.PLACEMENT,
        waves=[RolloutWave(name="all", members=["loc-new"], deadline="PT2H", state="running")],
        remove_deployment_ids=[ds[CANARY].deployment_id],
        previous_placement=old,
    )
    new = b.deployment(
        m,
        driver_id="fake-local",
        image_key=b.FAKE_IMAGE_KEY,
        status=DS.QUEUED,
        driver_config=dict(FAKE_CONFIG),
        location_id="loc-new",
        created_by_rollout_id=rollout.rollout_id,
    )
    world.table.put_new(rollout)
    token = world.table.get_model(m.installation_id).version_token
    world.table.add_deployment(new, expected_version_token=token, now=b.NOW)
    if fail_new:
        world.driver.observe_override[new.deployment_id] = Observed(phase="failed", reason="x")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    return m, ds, new, rollout, old


def test_a_placement_rollout_removes_the_dropped_member_once_the_new_one_serves(
    world: World,
) -> None:
    m, ds, new, rollout, _ = _placement_rollout(world)
    assert world.deployment(new).status == DS.READY
    assert world.rollout(rollout).status == RS.COMPLETED
    assert world.deployment(ds[CANARY]).status == DS.REMOVED
    assert world.deployment(ds["home"]).status == DS.READY


def test_an_aborted_placement_rollout_keeps_the_old_members_and_policy(world: World) -> None:
    m, ds, new, rollout, old = _placement_rollout(world, fail_new=True)
    assert world.rollout(rollout).status == RS.ABORTED
    assert world.deployment(ds[CANARY]).status == DS.READY  # the removal never ran
    restored = world.table.get_model(m.installation_id).placement
    assert {x.member_key for x in restored.members} == {x.member_key for x in old.members}
    assert restored.policy_version == old.policy_version + 1
