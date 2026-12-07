"""Partial placement failure across three members.

One of three ``active-active`` members fails. With ``minReady`` 2 the Model is ``ready`` from the
other two; with ``minReady`` 3 it stays ``degraded``. Either way the Rollout result lists every
member's outcome, the resources it holds and whether it bills, and a failed member's retry
completes the placement.
"""

from __future__ import annotations

from typing import Any

import pytest

from models.runtime.api.models import RolloutResponse
from models.runtime.drivers.base import Observed
from models.runtime.infra.runtime_table import InstallRequest
from models.runtime.state.entities import Location, LocationDriver, SatelliteRef
from models.runtime.state.enums import DeploymentStatus as DS
from models.runtime.state.enums import (
    LocationKind,
    LocationStatus,
    ModelStatus,
    PlacementStrategy,
    SatelliteAttachment,
)
from models.runtime.state.enums import RolloutStatus as RS
from models.runtime.state.rollout_waves import resolve_waves

from .. import state_builders as b
from .support import FAKE_CONFIG, World
from .test_deploy_model import cmd

LOCATIONS = ("home", "loc-a", "loc-b")


def _install(world: World, *, min_ready: int) -> tuple[Any, dict[str, Any], Any]:
    for n, loc in enumerate(LOCATIONS[1:]):
        sat = SatelliteRef(tenant_id="PLATFORM", satellite_id=f"sat-{n}")
        world.table.put_location(
            Location(
                location_id=loc,
                kind=LocationKind.SATELLITE,
                satellite_ref=sat,
                satellite_attachment=SatelliteAttachment.ATTACHED,
                attached_satellite_ref=sat.ref,
                status=LocationStatus.ENABLED,
                drivers=[LocationDriver(id="fake-local", version_range=">=1 <2")],
            ),
            expected_record_version=None,
        )
    members = [
        b.home_member(location_id=loc, driver="fake-local", image_key=b.FAKE_IMAGE_KEY)
        for loc in LOCATIONS
    ]
    placement = b.single_home_policy(
        strategy=PlacementStrategy.ACTIVE_ACTIVE, members=members, min_ready=min_ready
    )
    m = b.model(placement=placement)
    # The API resolves the waves from the placement: one wave over every member here.
    r = b.rollout(m, waves=resolve_waves(placement, now=b.NOW))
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
        for loc in LOCATIONS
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


def _result(world: World, iid: str, rollout_id: str) -> dict[str, dict[str, Any]]:
    part = world.table.read_model(iid)
    rollout = next(x for x in part.rollouts if x.rollout_id == rollout_id)
    response = RolloutResponse.from_rollout(rollout, part.deployments)
    return {m.location_id: m.model_dump() for m in response.members}


@pytest.mark.parametrize(
    ("min_ready", "status"), [(2, ModelStatus.READY), (3, ModelStatus.DEGRADED)]
)
def test_one_of_three_members_fails(world: World, min_ready: int, status: ModelStatus) -> None:
    m, ds, r = _install(world, min_ready=min_ready)
    failing = ds["loc-b"]
    world.driver.observe_override[failing.deployment_id] = Observed(
        phase="failed", reason="failed: the container health check failed"
    )
    world.dispatcher.handle_command(cmd("install", m.installation_id))

    assert world.table.get_model(m.installation_id).aggregate_status == status
    result = _result(world, m.installation_id, r.rollout_id)
    assert set(result) == set(LOCATIONS)
    for loc in ("home", "loc-a"):
        assert result[loc]["status"] == "ready" and result[loc]["billing"] is True
        assert result[loc]["resources"], "a ready member names its resources"
    failed = result["loc-b"]
    assert failed["status"] == "failed" and failed["error_code"] == "PROVISION_FAILED"
    assert "health check" in failed["status_reason"]
    # It created resources before failing, and keeps them (and their cost) until a retry or
    # an uninstall removes them: the result says so instead of hiding it.
    assert failed["billing"] is True and failed["resources"]

    # The retry completes the placement.
    world.driver.observe_override.clear()
    world.dispatcher.handle_command(cmd("retry", m.installation_id))
    assert world.deployment(failing).status == DS.READY
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.READY


def test_a_removed_member_is_listed_and_no_longer_billing(world: World) -> None:
    m, ds, r = _install(world, min_ready=2)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.rollout(r).status == RS.COMPLETED
    gone = ds["loc-a"]
    world.dispatcher.handle_command(
        cmd("remove", m.installation_id, deploymentId=gone.deployment_id)
    )
    world.clock.advance(hours=2)
    world.reconciler.run()
    assert world.deployment(gone).status == DS.REMOVED
    result = _result(world, m.installation_id, r.rollout_id)
    assert result["loc-a"]["billing"] is False and result["loc-a"]["resources"] == []
    assert result["home"]["billing"] is True
