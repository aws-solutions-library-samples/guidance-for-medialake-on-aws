"""Plans and ``followLocationSet``."""

from __future__ import annotations

from datetime import timedelta

import pytest

from models.runtime.api import service
from models.runtime.state.enums import LocationStatus, PlanStatus

from . import flows as f
from .conftest import PLATFORM_ADMIN
from .test_locations_create import BODY, _create, _satellite, config  # noqa: F401 - fixture

LOC_A = BODY["locationId"]
LOC_B = "loc-eu-north-1-a"
SELECTOR = {"profile": "package", "imageKey": f.SM_IMAGE, "drivers": [f.SM]}


def _enable(invoke, runtime_api, config, location_id: str, sat: str, region: str) -> None:  # noqa: ANN001, F811
    _satellite(
        config,
        SK=f"SATELLITE#region#{region}#account#210987654321",
        satellite_id=sat,
        region=region,
    )
    body = {**BODY, "locationId": location_id, "satelliteId": sat}
    assert _create(invoke, body=body, key=f"loc-{location_id}")["statusCode"] == 202
    loc = runtime_api.get_location(location_id)
    runtime_api.put_location(
        loc.model_copy(update={"status": LocationStatus.ENABLED}),
        expected_record_version=loc.record_version,
    )


@pytest.fixture
def following(invoke, runtime_api, config, worker, builds):  # noqa: ANN001, ANN201, F811
    """Installed active-active on home + LOC_A with a selector that follows the location set."""
    _enable(invoke, runtime_api, config, LOC_A, "sat-1", "eu-central-1")
    placement = {"strategy": "active-active", "selector": SELECTOR, "followLocationSet": True}
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    assert p["status"] == "applicable", p
    iid = f.install(invoke, preview_id=p["previewId"])["body"]["data"]["installationId"]
    f.ready(runtime_api, iid)
    members = {m.location_id for m in runtime_api.read_model(iid).model.placement.members}
    assert members == {"home", LOC_A}
    return iid


def _replan() -> list[str]:
    return service.replan_following(service.runtime(), reason="test")


def _plan_call(invoke, iid, pid, action, key):  # noqa: ANN001, ANN202
    return invoke(
        "POST", f"/models/runtime/{iid}/plans/{pid}/{action}", permissions=PLATFORM_ADMIN, key=key
    )


def test_a_new_location_creates_a_plan_that_does_nothing_until_confirmed(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    following,
    worker,  # noqa: ANN001, F811
) -> None:
    iid = following
    assert _replan() == []  # nothing changed yet
    _enable(invoke, runtime_api, config, LOC_B, "sat-2", "eu-north-1")
    (pid,) = _replan()
    got = invoke("GET", f"/models/runtime/{iid}/plans/{pid}", permissions=PLATFORM_ADMIN)
    assert got["statusCode"] == 200, got
    plan = got["body"]["data"]
    assert plan["status"] == "pending" and [a["locationId"] for a in plan["add"]] == [LOC_B]
    assert plan["remove"] == []
    # Nothing happened yet.
    part = runtime_api.read_model(iid)
    assert {d.location_id for d in part.deployments} == {"home", LOC_A}
    sent = len(worker.commands)

    resp = _plan_call(invoke, iid, pid, "confirm", "plan-1")
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"]["status"] == "applied"
    part = runtime_api.read_model(iid)
    assert {d.location_id for d in part.deployments if d.is_live} == {"home", LOC_A, LOC_B}
    rollout = next(r for r in part.rollouts if r.plan_id == pid)
    assert rollout.operation.value == "placement" and rollout.preview_id is None
    assert runtime_api.get_plan(iid, pid).status == PlanStatus.APPLIED
    assert len(worker.commands) == sent + 1
    # An exact replay returns the same result; the plan cannot be confirmed again.
    again = _plan_call(invoke, iid, pid, "confirm", "plan-1")
    assert again["statusCode"] == 202, again
    assert again["body"]["data"] == resp["body"]["data"]
    other = _plan_call(invoke, iid, pid, "confirm", "plan-2")
    assert other["statusCode"] == 409


def test_a_second_change_supersedes_the_pending_plan(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    following,  # noqa: ANN001, F811
) -> None:
    iid = following
    _enable(invoke, runtime_api, config, LOC_B, "sat-2", "eu-north-1")
    (first,) = _replan()
    loc = runtime_api.get_location(LOC_A)
    runtime_api.put_location(
        loc.model_copy(update={"status": LocationStatus.DISABLED}),
        expected_record_version=loc.record_version,
    )
    (second,) = _replan()
    assert runtime_api.get_plan(iid, first).status == PlanStatus.SUPERSEDED
    plan = runtime_api.get_plan(iid, second)
    assert [a.location_id for a in plan.add] == [LOC_B]
    assert len(plan.remove) == 1  # the LOC_A Deployment


@pytest.mark.parametrize("change", ["location", "model"])
def test_confirm_after_an_evaluated_record_changed_is_plan_stale(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    following,
    change,  # noqa: ANN001, F811
) -> None:
    iid = following
    _enable(invoke, runtime_api, config, LOC_B, "sat-2", "eu-north-1")
    (pid,) = _replan()
    if change == "location":
        loc = runtime_api.get_location(LOC_B)
        runtime_api.put_location(
            loc.model_copy(update={"cost_tier": "premium"}),
            expected_record_version=loc.record_version,
        )
    else:
        f.rotate_token(runtime_api, iid)
    resp = _plan_call(invoke, iid, pid, "confirm", "stale-1")
    assert (resp["statusCode"], resp["body"]["error"]["code"]) == (409, "PLAN_STALE"), resp
    assert runtime_api.get_plan(iid, pid).status == PlanStatus.SUPERSEDED
    # A fresh evaluation replaced it.
    pending = [p for p in runtime_api.read_model(iid).plans if p.status == PlanStatus.PENDING]
    assert len(pending) == 1 and pending[0].plan_id != pid


def test_a_rejected_plan_cannot_be_confirmed_and_an_old_one_expires(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    following,
    clock,  # noqa: ANN001, F811
) -> None:
    iid = following
    _enable(invoke, runtime_api, config, LOC_B, "sat-2", "eu-north-1")
    (pid,) = _replan()
    assert _plan_call(invoke, iid, pid, "reject", "rej-1")["statusCode"] == 202
    resp = _plan_call(invoke, iid, pid, "confirm", "c-1")
    assert (resp["statusCode"], resp["body"]["error"]["code"]) == (409, "STATE_CONFLICT")

    loc = runtime_api.get_location(LOC_B)
    runtime_api.put_location(
        loc.model_copy(update={"cost_tier": "spot"}), expected_record_version=loc.record_version
    )
    (fresh,) = _replan()
    clock.now = clock.now + timedelta(days=7, minutes=1)
    got = invoke("GET", f"/models/runtime/{iid}/plans/{fresh}", permissions=PLATFORM_ADMIN)
    assert got["body"]["data"]["status"] == "expired"
    resp = _plan_call(invoke, iid, fresh, "confirm", "c-2")
    assert (resp["statusCode"], resp["body"]["error"]["code"]) == (409, "PLAN_EXPIRED")


def test_confirm_during_an_open_rollout_is_refused(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    following,  # noqa: ANN001, F811
) -> None:
    iid = following
    _enable(invoke, runtime_api, config, LOC_B, "sat-2", "eu-north-1")
    (pid,) = _replan()
    rollout = runtime_api.read_model(iid).rollouts[0]
    runtime_api.put_new(
        rollout.model_copy(
            update={
                "rollout_id": "01JC9ZZ0000000000000000000",
                "status": rollout.status.__class__.RUNNING,
                "deadline_at": rollout.started_at + timedelta(hours=8),
            }
        )
    )
    resp = _plan_call(invoke, iid, pid, "confirm", "busy-1")
    assert resp["body"]["error"]["code"] == "ROLLOUT_IN_PROGRESS", resp
