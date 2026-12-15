"""Multi-member installs: one Deployment per member, one ArtifactSet per profile."""

from __future__ import annotations

import pytest

from models.runtime.state.enums import DeploymentRole, LocationStatus, PlacementStrategy

from . import flows as f
from .conftest import PLATFORM_ADMIN
from .test_locations_create import BODY, _create, _satellite, config  # noqa: F401 - fixture

LOC = BODY["locationId"]


@pytest.fixture
def enabled_location(invoke, config, runtime_api):  # noqa: ANN001, ANN201, F811
    _satellite(config)
    assert _create(invoke)["statusCode"] == 202
    loc = runtime_api.get_location(LOC)
    return runtime_api.put_location(
        loc.model_copy(update={"status": LocationStatus.ENABLED}),
        expected_record_version=loc.record_version,
    )


def _placement(strategy: str, **second) -> dict:  # noqa: ANN003
    return {
        "strategy": strategy,
        "members": [
            f.member(),
            f.member(**{"locationId": LOC, "role": "passive", "priority": 1, **second}),
        ],
    }


def test_active_passive_installs_one_deployment_per_member(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    p = f.create_preview(invoke, f.install_preview_body(placement=_placement("active-passive")))
    assert p["status"] == "applicable", p
    resp = f.install(invoke, preview_id=p["previewId"])
    assert resp["statusCode"] == 202, resp
    iid = resp["body"]["data"]["installationId"]
    part = runtime_api.read_model(iid)
    by_location = {d.location_id: d for d in part.deployments}
    assert set(by_location) == {"home", LOC}
    assert by_location["home"].role == DeploymentRole.ACTIVE
    assert by_location[LOC].role == DeploymentRole.PASSIVE and by_location[LOC].priority == 1
    assert len({d.created_by_rollout_id for d in part.deployments}) == 1
    (artifact_set,) = part.artifact_sets
    (rollout,) = part.rollouts
    assert sorted(rollout.waves[0].members) == sorted(["home", LOC])
    assert part.model.descriptor["catalog"]["locations"] == sorted(["home", LOC])


def test_active_passive_needs_one_active_member(invoke, runtime_api, enabled_location) -> None:  # noqa: ANN001
    placement = _placement("active-passive", role="active")
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    assert p["refusal"]["code"] == "PLACEMENT_INVALID", p


def test_a_member_on_a_location_that_is_not_enabled_is_refused(invoke, config, runtime_api) -> None:  # noqa: ANN001, F811
    _satellite(config)
    assert _create(invoke)["statusCode"] == 202  # registering, not enabled
    p = f.create_preview(invoke, f.install_preview_body(placement=_placement("active-passive")))
    assert p["refusal"]["code"] == "PLACEMENT_UNSUPPORTED", p
    assert (
        invoke("GET", "/models/runtime/locations", permissions=PLATFORM_ADMIN)["statusCode"] == 200
    )


def _installed_active_passive(invoke) -> str:  # noqa: ANN001
    p = f.create_preview(invoke, f.install_preview_body(placement=_placement("active-passive")))
    return f.install(invoke, preview_id=p["previewId"])["body"]["data"]["installationId"]


def _failover_preview(invoke, iid: str, loc: str = LOC) -> dict:  # noqa: ANN001
    body = {"operation": "failover", "installationId": iid, "promoteLocationId": loc}
    return f.create_preview(invoke, body)


def _failover(invoke, iid: str, preview_id: str, loc: str = LOC, key: str = "fo-1") -> dict:  # noqa: ANN001
    body = {"previewId": preview_id, "promoteLocationId": loc}
    return invoke(
        "POST", f"/models/runtime/{iid}/failover", permissions=PLATFORM_ADMIN, key=key, body=body
    )


def test_failover_swaps_roles_without_touching_deployments(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    iid = _installed_active_passive(invoke)
    f.close_rollouts(runtime_api, iid)
    # The passive member is not serving yet: a failover never routes to nothing.
    assert _failover_preview(invoke, iid)["refusal"]["code"] == "LOCATION_NOT_READY"
    f.ready(runtime_api, iid)
    before = {d.deployment_id: d for d in runtime_api.read_model(iid).deployments}
    p = _failover_preview(invoke, iid)
    assert p["status"] == "applicable", p
    resp = _failover(invoke, iid, p["previewId"])
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"] == {
        "installationId": iid,
        "policyVersion": 2,
        "activeLocationId": LOC,
    }
    part = runtime_api.read_model(iid)
    roles = {d.location_id: (d.role, d.priority) for d in part.deployments}
    assert roles == {LOC: (DeploymentRole.ACTIVE, 0), "home": (DeploymentRole.PASSIVE, 1)}
    model_roles = {m.location_id: m.role for m in part.model.placement.members}
    assert model_roles == {LOC: DeploymentRole.ACTIVE, "home": DeploymentRole.PASSIVE}
    for d in part.deployments:
        assert d.status == before[d.deployment_id].status
    # An exact replay returns the stored result; the consumed preview cannot be used again.
    assert _failover(invoke, iid, p["previewId"])["body"]["data"] == resp["body"]["data"]
    again = _failover(invoke, iid, p["previewId"], key="fo-2")
    assert again["body"]["error"]["code"] in ("PREVIEW_CONSUMED", "PREVIEW_STALE"), again


def test_failover_refuses_a_member_that_is_not_passive_and_a_mismatched_confirm(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    iid = _installed_active_passive(invoke)
    f.close_rollouts(runtime_api, iid)
    f.ready(runtime_api, iid)
    assert _failover_preview(invoke, iid, "home")["refusal"]["code"] == "PLACEMENT_INVALID"
    p = _failover_preview(invoke, iid)
    resp = _failover(invoke, iid, p["previewId"], loc="home")
    assert resp["body"]["error"]["code"] == "PREVIEW_MISMATCH", resp


def test_failover_needs_active_passive(invoke, runtime_api, worker, builds) -> None:  # noqa: ANN001
    iid = f.install(invoke, preview_id=f.create_preview(invoke)["previewId"])["body"]["data"][
        "installationId"
    ]
    f.close_rollouts(runtime_api, iid)
    assert _failover_preview(invoke, iid, "home")["refusal"]["code"] == "FAILOVER_UNSUPPORTED"


def _remove(invoke, iid, did, preview_id, key="rm-1"):  # noqa: ANN001, ANN202
    return invoke(
        "DELETE",
        f"/models/runtime/{iid}/deployments/{did}",
        permissions=PLATFORM_ADMIN,
        key=key,
        body={"previewId": preview_id},
    )


def test_remove_then_add_a_deployment(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    iid = _installed_active_passive(invoke)
    f.ready(runtime_api, iid)
    sat = next(d for d in runtime_api.read_model(iid).deployments if d.location_id == LOC)

    p = f.create_preview(
        invoke,
        {
            "operation": "remove-deployment",
            "installationId": iid,
            "deploymentId": sat.deployment_id,
        },
    )
    assert p["status"] == "applicable", p
    resp = _remove(invoke, iid, sat.deployment_id, p["previewId"])
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"]["policyVersion"] == 2
    assert worker.commands[-1] == {
        "action": "remove",
        "installationId": iid,
        "deploymentId": sat.deployment_id,
        "idempotencyKey": "rm-1",
    }
    placement = runtime_api.read_model(iid).model.placement
    assert placement.strategy == PlacementStrategy.SINGLE
    assert [m.location_id for m in placement.members] == ["home"]
    assert runtime_api.read_model(iid).model.descriptor["catalog"]["locations"] == ["home"]

    # A single placement holds one member: adding one back needs a placement change (8.3).
    member = f.member(**{"locationId": LOC, "role": "passive", "priority": 1})
    p = f.create_preview(
        invoke, {"operation": "add-deployment", "installationId": iid, "member": member}
    )
    assert p["refusal"]["code"] == "PLACEMENT_UNSUPPORTED", p


def test_add_a_deployment_to_an_active_active_model(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    second = f.member(**{"locationId": LOC})
    placement = {"strategy": "active-active", "members": [f.member(), second]}
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    iid = f.install(invoke, preview_id=p["previewId"])["body"]["data"]["installationId"]
    f.ready(runtime_api, iid)

    # A member the placement already has is refused at preview time.
    dup = f.create_preview(
        invoke, {"operation": "add-deployment", "installationId": iid, "member": second}
    )
    assert dup["refusal"]["code"] == "DEPLOYMENT_EXISTS", dup

    # A third active member in another location is added through its own Rollout.
    third_loc = "loc-eu-central-1-b"
    _second_location(invoke, runtime_api, config, third_loc)
    third = f.member(**{"locationId": third_loc})
    add = f.create_preview(
        invoke, {"operation": "add-deployment", "installationId": iid, "member": third}
    )
    assert add["status"] == "applicable", add
    resp = invoke(
        "POST",
        f"/models/runtime/{iid}/deployments",
        permissions=PLATFORM_ADMIN,
        key="add-1",
        body={"previewId": add["previewId"], "member": third},
    )
    assert resp["statusCode"] == 202, resp
    data = resp["body"]["data"]
    assert data["policyVersion"] == 2 and data["rolloutId"]
    part = runtime_api.read_model(iid)
    new = next(d for d in part.deployments if d.deployment_id == data["deploymentId"])
    assert (new.location_id, new.status.value) == (third_loc, "queued")
    assert new.created_by_rollout_id == data["rolloutId"]
    rollout = next(r for r in part.rollouts if r.rollout_id == data["rolloutId"])
    assert rollout.operation.value == "add-deployment"
    assert [w.members for w in rollout.waves] == [[third_loc]]
    assert len(part.model.placement.members) == 3
    assert part.model.descriptor["catalog"]["locations"] == sorted(["home", LOC, third_loc])
    assert worker.commands[-1]["action"] == "install"
    assert worker.commands[-1]["deploymentId"] == new.deployment_id

    # While that Rollout is open, another change is refused.
    busy = f.create_preview(
        invoke,
        {
            "operation": "remove-deployment",
            "installationId": iid,
            "deploymentId": new.deployment_id,
        },
    )
    assert busy["refusal"]["code"] == "ROLLOUT_IN_PROGRESS", busy
    # The confirm checks the member against the preview.
    other = {**third, "weight": 3}
    mismatch = invoke(
        "POST",
        f"/models/runtime/{iid}/deployments",
        permissions=PLATFORM_ADMIN,
        key="add-2",
        body={"previewId": add["previewId"], "member": other},
    )
    assert mismatch["body"]["error"]["code"] in ("PREVIEW_MISMATCH", "PREVIEW_CONSUMED")


def _second_location(invoke, runtime_api, config, location_id: str) -> None:  # noqa: ANN001, F811
    _satellite(
        config,
        SK="SATELLITE#region#eu-north-1#account#210987654321",
        satellite_id="sat-2",
        region="eu-north-1",
    )
    body = {**BODY, "locationId": location_id, "satelliteId": "sat-2"}
    assert _create(invoke, body=body, key=f"loc-{location_id}")["statusCode"] == 202
    loc = runtime_api.get_location(location_id)
    runtime_api.put_location(
        loc.model_copy(update={"status": LocationStatus.ENABLED}),
        expected_record_version=loc.record_version,
    )


def _change(invoke, iid, placement, key="pc-1"):  # noqa: ANN001, ANN202
    p = f.create_preview(
        invoke, {"operation": "placement-change", "installationId": iid, "placement": placement}
    )
    resp = None
    if p["status"] == "applicable":
        resp = invoke(
            "PUT",
            f"/models/runtime/{iid}/placement",
            permissions=PLATFORM_ADMIN,
            key=key,
            body={"previewId": p["previewId"], "placement": placement},
        )
    return p, resp


def test_a_placement_change_adds_a_member_through_a_placement_rollout(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    iid = f.install(invoke, preview_id=f.create_preview(invoke)["previewId"])["body"]["data"][
        "installationId"
    ]
    f.ready(runtime_api, iid)
    placement = {
        "strategy": "active-passive",
        "members": [f.member(), f.member(**{"locationId": LOC, "role": "passive", "priority": 1})],
    }
    p, resp = _change(invoke, iid, placement)
    assert p["status"] == "applicable", p
    assert resp["statusCode"] == 202, resp
    data = resp["body"]["data"]
    assert data["policyVersion"] == 2 and data["removedDeploymentIds"] == []
    (added,) = data["addedDeploymentIds"]
    part = runtime_api.read_model(iid)
    assert part.model.placement.strategy == PlacementStrategy.ACTIVE_PASSIVE
    rollout = next(r for r in part.rollouts if r.rollout_id == data["rolloutId"])
    assert rollout.operation.value == "placement" and rollout.waves[0].members == [LOC]
    assert rollout.previous_placement is not None
    assert rollout.previous_placement.strategy == PlacementStrategy.SINGLE
    new = next(d for d in part.deployments if d.deployment_id == added)
    assert (new.location_id, new.role) == (LOC, DeploymentRole.PASSIVE)
    assert worker.commands[-1]["action"] == "install"


def test_a_placement_change_that_only_drops_a_member_removes_it_at_once(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    iid = _installed_active_passive(invoke)
    f.ready(runtime_api, iid)
    sat = next(d for d in runtime_api.read_model(iid).deployments if d.location_id == LOC)
    p, resp = _change(invoke, iid, {"strategy": "single", "members": [f.member()]})
    assert resp is not None and resp["statusCode"] == 202, p
    data = resp["body"]["data"]
    assert data.get("rolloutId") is None and data["removedDeploymentIds"] == [sat.deployment_id]
    assert worker.commands[-1] == {
        "action": "remove",
        "installationId": iid,
        "deploymentId": sat.deployment_id,
        "idempotencyKey": "pc-1",
    }


def test_a_placement_change_of_roles_only_needs_no_rollout(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    iid = _installed_active_passive(invoke)
    f.ready(runtime_api, iid)
    sent = len(worker.commands)
    placement = {
        "strategy": "active-active",
        "members": [f.member(**{"weight": 3}), f.member(**{"locationId": LOC, "weight": 1})],
    }
    p, resp = _change(invoke, iid, placement)
    assert resp is not None and resp["statusCode"] == 202, p
    data = resp["body"]["data"]
    assert data.get("rolloutId") is None and data["addedDeploymentIds"] == []
    roles = {d.location_id: d.role for d in runtime_api.read_model(iid).deployments}
    assert roles == {"home": DeploymentRole.ACTIVE, LOC: DeploymentRole.ACTIVE}
    assert len(worker.commands) == sent  # nothing for the worker to do
    # A mismatched confirm is refused.
    p2 = f.create_preview(
        invoke, {"operation": "placement-change", "installationId": iid, "placement": placement}
    )
    other = {**placement, "minReady": 2}
    resp2 = invoke(
        "PUT",
        f"/models/runtime/{iid}/placement",
        permissions=PLATFORM_ADMIN,
        key="pc-2",
        body={"previewId": p2["previewId"], "placement": other},
    )
    assert resp2["body"]["error"]["code"] == "PREVIEW_MISMATCH", resp2


def test_forced_decommission_removes_the_members_there_first(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    iid = _installed_active_passive(invoke)
    f.ready(runtime_api, iid)
    sat = next(d for d in runtime_api.read_model(iid).deployments if d.location_id == LOC)
    plain = invoke(
        "DELETE", f"/models/runtime/locations/{LOC}", permissions=PLATFORM_ADMIN, key="dc-1"
    )
    assert plain["body"]["error"]["code"] == "LOCATION_IN_USE", plain
    forced = invoke(
        "DELETE",
        f"/models/runtime/locations/{LOC}",
        permissions=PLATFORM_ADMIN,
        key="dc-2",
        query={"force": "true"},
    )
    assert forced["statusCode"] == 202, forced
    placement = runtime_api.read_model(iid).model.placement
    assert [m.location_id for m in placement.members] == ["home"]
    assert placement.strategy == PlacementStrategy.SINGLE and placement.policy_version == 2
    assert worker.commands[-1] == {
        "action": "remove",
        "installationId": iid,
        "deploymentId": sat.deployment_id,
        "idempotencyKey": "dc-2",
    }
    assert runtime_api.get_location(LOC).status == LocationStatus.DECOMMISSIONING


def test_forced_decommission_refuses_a_models_only_member(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    single = {"strategy": "single", "members": [f.member(**{"locationId": LOC})]}
    p = f.create_preview(invoke, f.install_preview_body(placement=single))
    iid = f.install(invoke, preview_id=p["previewId"])["body"]["data"]["installationId"]
    f.ready(runtime_api, iid)
    forced = invoke(
        "DELETE",
        f"/models/runtime/locations/{LOC}",
        permissions=PLATFORM_ADMIN,
        key="dc-3",
        query={"force": "true"},
    )
    assert forced["body"]["error"]["code"] == "LOCATION_IN_USE", forced
    assert "uninstall" in forced["body"]["error"]["message"]
    assert runtime_api.get_location(LOC).status == LocationStatus.ENABLED


def test_a_model_only_outside_home_is_listed(
    invoke,
    runtime_api,
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    single = {"strategy": "single", "members": [f.member(**{"locationId": LOC})]}
    p = f.create_preview(invoke, f.install_preview_body(placement=single))
    iid = f.install(invoke, preview_id=p["previewId"])["body"]["data"]["installationId"]
    listed = invoke("GET", "/models/runtime", permissions=PLATFORM_ADMIN)
    assert [i["installationId"] for i in listed["body"]["data"]["items"]] == [iid]


def test_a_model_with_a_satellite_member_can_preview_an_upgrade(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    """Found live in a gate run: an upgrade preview read only home as a placeable
    location, so every model with a satellite member was refused PLACEMENT_UNSUPPORTED."""
    placement = {"strategy": "active-active", "members": [f.member(), f.member(locationId=LOC)]}
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    iid = f.install(invoke, preview_id=p["previewId"])["body"]["data"]["installationId"]
    f.ready(runtime_api, iid)
    up = f.upgrade_preview(invoke, iid)
    assert up["status"] == "applicable", up
    assert {m["locationId"] for m in up["members"]} == {"home", LOC}
    # The confirm reads the same locations the preview bound, so it is not stale.
    resp = f.upgrade(invoke, iid, preview_id=up["previewId"])
    assert resp["statusCode"] == 202, resp


def test_the_rollout_lists_each_members_outcome_and_billing(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    enabled_location,
    worker,
    builds,  # noqa: ANN001
) -> None:
    """the Rollout result names each member, its status, resources and billing."""
    placement = {"strategy": "active-active", "members": [f.member(), f.member(locationId=LOC)]}
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    body = f.install(invoke, preview_id=p["previewId"])["body"]["data"]
    iid, rid = body["installationId"], body["rolloutId"]
    resp = invoke("GET", f"/models/runtime/{iid}/rollouts/{rid}", permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 200, resp
    members = {m["locationId"]: m for m in resp["body"]["data"]["members"]}
    assert set(members) == {"home", LOC}
    for m in members.values():
        assert m["status"] in ("queued", "waiting_for_artifacts")
        assert m["billing"] is False and m["resources"] == []
    got = invoke("GET", f"/models/runtime/{iid}", permissions=PLATFORM_ADMIN)["body"]["data"]
    assert {m["locationId"] for m in got["rollouts"][0]["members"]} == {"home", LOC}


def test_an_added_member_is_priced_with_built_sizes_and_the_transfer_rate(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    enabled_location,
    worker,
    builds,  # noqa: ANN001
    image_sizes,
    pricing,
) -> None:
    """A built Version's bundle and image sizes price storage in the new member's
    region, and the transfer rate from home is shown per GB."""
    from models.runtime.infra.runtime_table import _marshal, to_item

    from .. import state_builders as b

    placement = {"strategy": "active-active", "members": [f.member(), f.member(locationId=LOC)]}
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    iid = f.install(invoke, preview_id=p["previewId"])["body"]["data"]["installationId"]
    f.ready(runtime_api, iid)
    part = runtime_api.read_model(iid)
    built = b.artifact_set(iid, f.SM_IMAGE, v=part.model.desired_version)
    runtime_api.client.put_item(TableName=runtime_api.table_name, Item=_marshal(to_item(built)))
    image_sizes.sizes[built.images[f.SM_IMAGE].image_uri] = 4_000_000_000
    pricing.transfer[("eu-west-1", "eu-north-1")] = 0.02

    third = "loc-eu-north-1-x"
    _second_location(invoke, runtime_api, config, third)
    add = f.create_preview(
        invoke,
        {
            "operation": "add-deployment",
            "installationId": iid,
            "member": f.member(locationId=third),
        },
    )
    assert add["status"] == "applicable", add
    (m,) = [x for x in add["members"] if x["locationId"] == third]
    est = m["estimates"]
    assert est["storageBundleGb"] == 0.0 and est["storageImageGb"] == 4.0
    assert est["storagePerMonthUsd"] == round(4.0 * 0.10, 4)
    assert est["transferPerGbUsd"] == 0.02
    assert add["estimates"]["transferCeilingPerMonthUsd"] == "unbounded"


@pytest.mark.parametrize(
    ("report", "code"),
    [
        ({"offered": False, "ok": None}, "INSTANCE_TYPE_UNAVAILABLE"),
        ({"offered": True, "ok": False, "limit": 2.0, "available": 0}, "QUOTA_EXCEEDED"),
        ({"offered": True, "ok": True, "limit": 2.0, "available": 2}, None),
        (None, None),  # the location could not be asked: unknown, not refused
    ],
)
def test_a_satellite_member_is_checked_against_its_own_quota(
    invoke,
    runtime_api,
    config,  # noqa: F811 - the satellite directory fixture
    enabled_location,
    location_quotas,
    report,
    code,
) -> None:
    """The location's endpoint quota, read in its own account, refuses a member
    with no room; an unreadable quota refuses nothing."""
    if report is not None:
        location_quotas.reports[LOC] = [{"instanceType": "x", **report}]
    placement = {"strategy": "active-active", "members": [f.member(), f.member(locationId=LOC)]}
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    assert location_quotas.asked and location_quotas.asked[0][0] == LOC
    if code is None:
        assert p["status"] == "applicable", p
    else:
        assert p["status"] == "refused" and p["refusal"]["code"] == code, p


def test_a_satellite_pool_is_refused_only_when_no_listed_type_has_room() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from models.runtime.api.service import _satellite_quota_refusal  # noqa: PLC0415
    from models.runtime.state.placement import PlacementMember  # noqa: PLC0415

    full = {"offered": True, "ok": False, "limit": 1.0, "available": 0}
    room = {"offered": True, "ok": True, "limit": 2.0, "available": 2}
    types = ["ml.g6e.12xlarge", "ml.g6e.24xlarge"]
    member = PlacementMember(
        location_id=LOC,
        profile="package",
        driver="sagemaker-async",
        image_key="sagemaker-serving-v1#amd64",
    )

    def refusal(*reports):
        quotas = SimpleNamespace(
            check=lambda _loc, _types: [
                {"instanceType": t, **r} for t, r in zip(types, reports, strict=False)
            ]
        )
        return _satellite_quota_refusal(SimpleNamespace(location_quotas=quotas), member, types)

    assert refusal(full, room) is None
    assert refusal(room, full) is None
    assert refusal(full, full).refusal_code == "QUOTA_EXCEEDED"
    gone = refusal(room, {"offered": False, "ok": None})
    assert gone.refusal_code == "INSTANCE_TYPE_UNAVAILABLE" and "ml.g6e.24xlarge" in gone.message
