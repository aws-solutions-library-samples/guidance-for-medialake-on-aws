"""Hub installs from generated packages."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from models.runtime.api import deps
from models.runtime.hub_catalog import entry_digest, import_entry
from models.runtime.hub_package import HUB_MODEL_PREFIX
from models.runtime.state.enums import PreflightStatus
from models.runtime.state.identity import hf_source_key, new_id
from models.runtime.state.preflight import (
    ADMIN_IMPORT_DIGEST,
    HUB_RULES_VERSION,
    PREFLIGHT_RETENTION,
    PREFLIGHT_TTL,
    Preflight,
    PreflightBinding,
)

from . import flows as f
from .conftest import PLATFORM_ADMIN
from .test_locations_create import config  # noqa: F401 - fixture
from .test_multi_member_install import (  # noqa: F401 - fixture
    LOC,
    _second_location,
    enabled_location,
)
from .test_preflights import FakeStarter, FakeWriter

REPO = "black-forest-labs/FLUX.1-schnell"
SM_IMAGE = "sagemaker-serving-v1#amd64"


@pytest.fixture()
def hub(monkeypatch, runtime_api):
    ports = deps.HubPorts(preflights=FakeStarter(), token=FakeWriter(), admin_import=False)
    monkeypatch.setattr(deps, "hub", lambda: ports)
    return ports


def _result(repo: str = REPO, revision: str | None = None) -> dict[str, Any]:
    e = import_entry(REPO)
    return {
        "repo": repo,
        "revision": revision or e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "gated": True,
        "weightBytes": 33_720_953_870,
        "files": [x.model_dump(mode="json", exclude_none=True) for x in e.files],
        "refusals": [],
    }


def _passed_preflight(
    table,
    clock,
    *,
    repo: str = REPO,
    admin: bool = False,
    status=PreflightStatus.PASSED,
    revision: str | None = None,
    operation: str = "install",
    installation_id: str | None = None,
) -> Preflight:
    e = import_entry(REPO)
    revision = revision or e.revision
    now = clock()
    p = Preflight(
        preflight_id=new_id(at=now),
        binding=PreflightBinding(
            operation=operation,
            installation_id=installation_id,
            source_key=hf_source_key(repo),
            repo=repo,
            revision=revision,
            profile=e.profile,
            variant="default",
            catalog_digest=ADMIN_IMPORT_DIGEST if admin else entry_digest(e),
            rules_version=HUB_RULES_VERSION,
            admin_import=admin,
        ),
        status=PreflightStatus.RUNNING,
        run_id="pf-x",
        token_used=True,
        started_by="admin",
        created_at=now,
        expires_at=now + PREFLIGHT_TTL,
        ttl=int((now + PREFLIGHT_TTL + PREFLIGHT_RETENTION).timestamp()),
    )
    table.put_preflight(p)
    if status != PreflightStatus.RUNNING:
        table.finish_preflight(
            p.preflight_id,
            run_id="pf-x",
            status=status,
            result=_result(repo, revision),
            error_code=None if status == PreflightStatus.PASSED else "SECURITY_SCAN",
            message=None,
            now=now,
        )
    return p


def _preview(invoke, preflight_id: str) -> dict[str, Any]:
    body = {
        "operation": "install",
        "source": {"type": "huggingface", "preflightId": preflight_id},
        "placement": {"strategy": "single", "members": [f.member(imageKey=SM_IMAGE)]},
    }
    return invoke(
        "POST", "/models/runtime/placement-previews", permissions=PLATFORM_ADMIN, body=body
    )


def _install(invoke, preview_id: str, preflight_id: str, key: str = "hub-1"):
    return invoke(
        "POST",
        "/models/runtime/install",
        permissions=PLATFORM_ADMIN,
        key=key,
        body={
            "previewId": preview_id,
            "source": {"type": "huggingface", "preflightId": preflight_id},
        },
    )


def test_a_hub_install_writes_the_generated_package_and_consumes_the_preflight(
    invoke, hub, runtime_api, clock, builds, audit
) -> None:
    p = _passed_preflight(runtime_api, clock)
    preview = _preview(invoke, p.preflight_id)
    assert preview["statusCode"] == 201 and preview["body"]["data"]["status"] == "applicable", (
        preview
    )
    resp = _install(invoke, preview["body"]["data"]["previewId"], p.preflight_id)
    assert resp["statusCode"] == 202, resp
    iid = resp["body"]["data"]["installationId"]
    model = runtime_api.get_model(iid)
    commit = p.binding.revision
    assert (
        model.source_key == hf_source_key(REPO)
        and model.provider_model_id == f"huggingface/{REPO}#default"
    )
    assert model.source_repo == REPO and model.desired_version == commit
    (version,) = runtime_api.read_model(iid).versions
    assert version.version == commit and version.source_commit == commit
    assert version.trust == "tested" and version.license == "Apache-2.0"
    stored = runtime_api.get_hub_package(model.source_key, commit)
    assert stored is not None and stored.gated and not stored.admin_import
    assert stored.manifest["metadata"]["model_id"].startswith(HUB_MODEL_PREFIX)
    assert runtime_api.get_preflight(p.preflight_id).status == PreflightStatus.CONSUMED
    (start,) = builds.started
    assert start["installationId"] == iid and start["version"] == commit
    (event,) = audit.of("ModelInstallRequested")
    assert event["repo"] == REPO and event["commit"] == commit and event["admin_import"] is False
    assert event["admin_import_enabled"] is False and event["trust"] == "tested"


def test_a_preflight_installs_once_and_its_retry_replays(invoke, hub, runtime_api, clock) -> None:
    p = _passed_preflight(runtime_api, clock)
    pv = _preview(invoke, p.preflight_id)["body"]["data"]["previewId"]
    first = _install(invoke, pv, p.preflight_id, key="k1")
    again = _install(invoke, pv, p.preflight_id, key="k1")
    assert (
        again["statusCode"] == 202
        and again["body"]["data"]["installationId"] == first["body"]["data"]["installationId"]
    )
    pv2 = _preview(invoke, p.preflight_id)
    assert pv2["statusCode"] == 409 and pv2["body"]["error"]["code"] == "PREFLIGHT_CONSUMED"


def test_a_refused_running_or_expired_preflight_cannot_install(
    invoke, hub, runtime_api, clock
) -> None:
    for status in (PreflightStatus.REFUSED, PreflightStatus.RUNNING):
        p = _passed_preflight(runtime_api, clock, status=status)
        resp = _preview(invoke, p.preflight_id)
        assert resp["body"]["error"]["code"] == "PREFLIGHT_NOT_PASSED", resp
    p = _passed_preflight(runtime_api, clock)
    clock.advance(timedelta(hours=1, seconds=1))
    assert _preview(invoke, p.preflight_id)["body"]["error"]["code"] == "PREFLIGHT_EXPIRED"


def test_an_install_naming_another_preflight_than_its_preview_is_refused(
    invoke, hub, runtime_api, clock
) -> None:
    a = _passed_preflight(runtime_api, clock)
    pv = _preview(invoke, a.preflight_id)["body"]["data"]["previewId"]
    clock.advance(timedelta(seconds=1))
    b = _passed_preflight(runtime_api, clock)
    resp = _install(invoke, pv, b.preflight_id)
    assert resp["statusCode"] == 409 and resp["body"]["error"]["code"] == "PREVIEW_MISMATCH", resp


def test_an_admin_import_is_unreviewed_audited_and_refused_when_the_flag_is_off(
    invoke, hub, runtime_api, clock, audit, monkeypatch
) -> None:
    on = deps.HubPorts(preflights=hub.preflights, token=hub.token, admin_import=True)
    monkeypatch.setattr(deps, "hub", lambda: on)
    p = _passed_preflight(runtime_api, clock, repo="someone/flux-copy", admin=True)
    pv = _preview(invoke, p.preflight_id)["body"]["data"]["previewId"]
    resp = _install(invoke, pv, p.preflight_id)
    assert resp["statusCode"] == 202, resp
    iid = resp["body"]["data"]["installationId"]
    (version,) = runtime_api.read_model(iid).versions
    assert version.trust == "unreviewed"
    (event,) = audit.of("ModelInstallRequested")
    assert event["admin_import"] is True and event["admin_import_enabled"] is True
    # switched off after the preflight: the next admin import is refused
    off = deps.HubPorts(preflights=hub.preflights, token=hub.token, admin_import=False)
    monkeypatch.setattr(deps, "hub", lambda: off)
    q = _passed_preflight(runtime_api, clock, repo="someone/other-copy", admin=True)
    resp = _preview(invoke, q.preflight_id)
    assert resp["statusCode"] == 403 and resp["body"]["error"]["code"] == "HUB_IMPORT_NOT_ALLOWED"


def test_a_preflight_vetted_against_an_older_catalog_entry_is_refused(
    invoke, hub, runtime_api, clock, monkeypatch
) -> None:
    p = _passed_preflight(runtime_api, clock)
    from models.runtime.api import service  # noqa: PLC0415

    monkeypatch.setattr(service, "entry_digest", lambda entry: "sha256:" + "0" * 64)
    resp = _preview(invoke, p.preflight_id)
    assert resp["statusCode"] == 409 and resp["body"]["error"]["code"] == "PREFLIGHT_MISMATCH", resp


def test_installing_never_happens_without_an_explicit_call(
    invoke, hub, runtime_api, clock, builds
) -> None:
    """a passing preflight, and a preview, install nothing."""
    p = _passed_preflight(runtime_api, clock)
    assert _preview(invoke, p.preflight_id)["statusCode"] == 201
    assert builds.started == []
    assert runtime_api.get_preflight(p.preflight_id).status == PreflightStatus.PASSED


def _admin(monkeypatch, hub):
    on = deps.HubPorts(preflights=hub.preflights, token=hub.token, admin_import=True)
    monkeypatch.setattr(deps, "hub", lambda: on)


def _installed_admin_import(invoke, runtime_api, clock, repo: str) -> str:
    p = _passed_preflight(runtime_api, clock, repo=repo, admin=True)
    pv = _preview(invoke, p.preflight_id)["body"]["data"]["previewId"]
    resp = _install(invoke, pv, p.preflight_id, key=f"install-{repo}")
    assert resp["statusCode"] == 202, resp
    iid = resp["body"]["data"]["installationId"]
    f.ready(runtime_api, iid)  # serving, its install Rollout closed
    return iid


def _upgrade_preview(invoke, iid: str, target: str, preflight_id: str | None):
    body = {"operation": "upgrade", "installationId": iid, "targetVersion": target}
    if preflight_id:
        body["preflightId"] = preflight_id
    return invoke(
        "POST", "/models/runtime/placement-previews", permissions=PLATFORM_ADMIN, body=body
    )


def test_a_hub_installation_upgrades_to_a_newly_vetted_commit(
    invoke, hub, runtime_api, clock, builds, monkeypatch
) -> None:
    _admin(monkeypatch, hub)
    repo = "someone/model-a"
    iid = _installed_admin_import(invoke, runtime_api, clock, repo)
    new = "b" * 40
    clock.advance(timedelta(seconds=1))
    up = _passed_preflight(
        runtime_api,
        clock,
        repo=repo,
        admin=True,
        revision=new,
        operation="upgrade",
        installation_id=iid,
    )
    preview = _upgrade_preview(invoke, iid, new, up.preflight_id)
    assert preview["statusCode"] == 201 and preview["body"]["data"]["status"] == "applicable", (
        preview
    )
    resp = invoke(
        "POST",
        f"/models/runtime/{iid}/upgrade",
        permissions=PLATFORM_ADMIN,
        key="up-1",
        body={
            "previewId": preview["body"]["data"]["previewId"],
            "targetVersion": new,
            "preflightId": up.preflight_id,
        },
    )
    assert resp["statusCode"] == 202, resp
    part = runtime_api.read_model(iid)
    assert {v.version for v in part.versions} == {import_entry(REPO).revision, new}
    assert runtime_api.get_hub_package(hf_source_key(repo), new) is not None
    assert runtime_api.get_preflight(up.preflight_id).status == PreflightStatus.CONSUMED
    assert builds.started[-1]["version"] == new


def test_a_hub_upgrade_needs_an_upgrade_preflight_for_that_installation_and_commit(
    invoke, hub, runtime_api, clock, monkeypatch
) -> None:
    _admin(monkeypatch, hub)
    repo = "someone/model-b"
    iid = _installed_admin_import(invoke, runtime_api, clock, repo)
    new = "c" * 40
    assert _upgrade_preview(invoke, iid, new, None)["body"]["error"]["code"] == "PREFLIGHT_REQUIRED"
    clock.advance(timedelta(seconds=1))
    install_op = _passed_preflight(runtime_api, clock, repo=repo, admin=True, revision=new)
    resp = _upgrade_preview(invoke, iid, new, install_op.preflight_id)
    assert resp["body"]["error"]["code"] == "PREFLIGHT_MISMATCH", resp
    clock.advance(timedelta(seconds=1))
    other_commit = _passed_preflight(
        runtime_api,
        clock,
        repo=repo,
        admin=True,
        revision="d" * 40,
        operation="upgrade",
        installation_id=iid,
    )
    resp = _upgrade_preview(invoke, iid, new, other_commit.preflight_id)
    assert resp["body"]["error"]["code"] == "PREFLIGHT_MISMATCH", resp
    clock.advance(timedelta(seconds=1))
    other_repo = _passed_preflight(
        runtime_api,
        clock,
        repo="someone/else",
        admin=True,
        revision=new,
        operation="upgrade",
        installation_id=iid,
    )
    resp = _upgrade_preview(invoke, iid, new, other_repo.preflight_id)
    assert resp["body"]["error"]["code"] == "PREFLIGHT_MISMATCH", resp


def test_the_descriptor_names_the_served_commit_trust_and_locations(
    invoke, hub, runtime_api, clock, monkeypatch
) -> None:
    """One stable provider ID; the catalog block carries the commit and trust."""
    p = _passed_preflight(runtime_api, clock)
    pv = _preview(invoke, p.preflight_id)["body"]["data"]["previewId"]
    iid = _install(invoke, pv, p.preflight_id)["body"]["data"]["installationId"]
    model = runtime_api.read_model(iid).model
    entry = import_entry(REPO)
    assert model.provider_model_id == f"huggingface/{REPO}#default"
    catalog = model.descriptor["catalog"]
    # Tested on 2026-11-18 (a live gate run and its sign-off): the descriptor
    # carries the same evidence the catalog entry does.
    assert catalog["trust"] == entry.trust == "tested"
    assert entry.trust_evidence is not None
    assert catalog["trust_evidence"]["test_set"] == "text-to-image@1"
    assert catalog["trust_evidence"]["reviewer"] == "medialake-maintainers"
    assert catalog["source"] == {
        "type": "huggingface",
        "repo": REPO,
        "revision": entry.revision,
        "variant": "default",
        "profile": "diffusers-async",
        "admin_import": False,
        "gated": True,
    }
    assert catalog["locations"] == ["home"]

    _admin(monkeypatch, hub)
    a = _passed_preflight(runtime_api, clock, repo="someone/model-c", admin=True)
    pv = _preview(invoke, a.preflight_id)["body"]["data"]["previewId"]
    iid = _install(invoke, pv, a.preflight_id, key="k-admin")["body"]["data"]["installationId"]
    catalog = runtime_api.read_model(iid).model.descriptor["catalog"]
    assert catalog["trust"] == "unreviewed" and catalog["trust_evidence"] is None
    assert catalog["source"]["admin_import"] is True


def test_a_preview_refuses_an_instance_type_the_region_does_not_offer(
    invoke, hub, runtime_api, clock, offering
) -> None:
    """found eu-west-1 without ml.g6e.xlarge only after the build; refuse first."""
    offering.unavailable = {"ml.g6e.xlarge"}
    p = _passed_preflight(runtime_api, clock)
    resp = _preview(invoke, p.preflight_id)
    assert resp["statusCode"] == 201, resp
    data = resp["body"]["data"]
    assert data["status"] == "refused", data
    assert data["refusal"]["code"] == "INSTANCE_TYPE_UNAVAILABLE"
    assert "ml.g6e.xlarge" in data["refusal"]["message"]


def test_the_preview_states_the_instance_and_its_hourly_rate(
    invoke, hub, runtime_api, clock, pricing
) -> None:
    """The confirmation shows what runs and what it costs while it runs."""
    p = _passed_preflight(runtime_api, clock)
    data = _preview(invoke, p.preflight_id)["body"]["data"]
    assert data["status"] == "applicable", data
    (member,) = data["members"]
    assert member["estimates"] == {
        "instanceType": "ml.g6e.xlarge",
        "region": "eu-west-1",
        "fixedPerMonthUsd": 0.0,
        "runtimePerHourUsd": 2.6992,
        # One instance all month (730 h). The latency is the commit's tested evidence
        # (live gate run, 2026-11-18); in home it adds nothing.
        "projectedPerMonthUsd": 1970.42,
        "latency": {
            "warmP50Ms": 62000,
            "warmP95Ms": 64000,
            "coldStartP50Ms": 366000,
            "coldStartP95Ms": 366000,
            "transferP50Ms": 0,
            "transferP95Ms": 0,
        },
        "addedLatencyMs": 0,
        # Storage: the weights' 33.7 GB are known from the preflight; the image is not
        # built yet, so storage stays unpriced. In home, transfer is free.
        "storageBundleGb": 33.726,
        "storageBundlePerGbMonthUsd": 0.023,
        "storageImagePerGbMonthUsd": 0.1,
        "storagePerMonthUsd": "unpriced",
        "transferPerGbUsd": 0.0,
    }
    assert data["estimates"] == {
        "fixedPerMonthUsd": 0.0,
        "runtimePerHourUsd": 2.6992,
        "projectedPerMonthUsd": 1970.42,
        "storagePerMonthUsd": "unpriced",
        "transferCeilingPerMonthUsd": 0.0,
        "totalPerMonthUsd": 1970.42,
        "members": 1,
    }
    assert data["warnings"] == []


def test_an_unpriced_instance_is_shown_without_a_rate(
    invoke, hub, runtime_api, clock, pricing
) -> None:
    pricing.rates.clear()
    p = _passed_preflight(runtime_api, clock)
    data = _preview(invoke, p.preflight_id)["body"]["data"]
    (member,) = data["members"]
    assert member["estimates"]["projectedPerMonthUsd"] == "unpriced"
    assert "runtimePerHourUsd" not in member["estimates"]
    assert data["estimates"]["projectedPerMonthUsd"] == "unpriced"
    assert data["warnings"] == ["COST_UNPRICED"]


def _preview_on(invoke, preflight_id: str, instance: str) -> dict[str, Any]:
    body = {
        "operation": "install",
        "source": {"type": "huggingface", "preflightId": preflight_id, "instanceType": instance},
        "placement": {"strategy": "single", "members": [f.member(imageKey=SM_IMAGE)]},
    }
    return invoke(
        "POST", "/models/runtime/placement-previews", permissions=PLATFORM_ADMIN, body=body
    )


def test_where_g6e_is_not_offered_a_larger_instance_can_be_chosen(
    invoke, hub, runtime_api, clock, offering, pricing, builds
) -> None:
    """eu-west-1 has no ml.g6e.xlarge: an admin may choose ml.p5.48xlarge, seeing its rate."""
    offering.unavailable = {"ml.g6e.xlarge"}
    pricing.rates["ml.p5.48xlarge"] = 63.296
    p = _passed_preflight(runtime_api, clock)
    data = _preview_on(invoke, p.preflight_id, "ml.p5.48xlarge")["body"]["data"]
    assert data["status"] == "applicable", data
    (member,) = data["members"]
    assert member["estimates"]["instanceType"] == "ml.p5.48xlarge"
    assert member["estimates"]["runtimePerHourUsd"] == 63.296
    # The install must name the same instance as its preview.
    plain = _install(invoke, data["previewId"], p.preflight_id)
    assert plain["statusCode"] == 409 and plain["body"]["error"]["code"] == "PREVIEW_MISMATCH"
    resp = invoke(
        "POST",
        "/models/runtime/install",
        permissions=PLATFORM_ADMIN,
        key="hub-p5",
        body={
            "previewId": data["previewId"],
            "source": {
                "type": "huggingface",
                "preflightId": p.preflight_id,
                "instanceType": "ml.p5.48xlarge",
            },
        },
    )
    assert resp["statusCode"] == 202, resp
    iid = resp["body"]["data"]["installationId"]
    part = runtime_api.read_model(iid)
    # The stored package stays the fitted one (immutable per commit; the build reads it) ...
    stored = runtime_api.get_hub_package(part.model.source_key, part.model.desired_version)
    (stored_driver,) = stored.manifest["spec"]["runtime"]["drivers"]
    assert stored_driver["config"]["instance_types"] == ["ml.g6e.xlarge"]
    # and the chosen instance is what the Version and the Deployment run.
    (version,) = part.versions
    assert version.driver_configs["sagemaker-async"]["instance_types"] == ["ml.p5.48xlarge"]
    (dep,) = part.deployments
    assert dep.driver_config["instance_types"] == ["ml.p5.48xlarge"]


def test_an_instance_flux_does_not_fit_is_refused(invoke, hub, runtime_api, clock) -> None:
    p = _passed_preflight(runtime_api, clock)
    resp = _preview_on(invoke, p.preflight_id, "ml.g6.2xlarge")
    assert resp["statusCode"] == 400, resp
    assert resp["body"]["error"]["code"] == "INSTANCE_NOT_ALLOWED"


def test_a_reinstall_replaces_the_package_a_removed_installation_left(
    invoke, hub, runtime_api, clock
) -> None:
    """Found live: after an uninstall, a reinstall of the same commit on a newer profile image
    was refused with "another package is already stored for this commit"."""
    from models.runtime.state.preflight import HubPackage

    p = _passed_preflight(runtime_api, clock)
    preview = _preview(invoke, p.preflight_id)["body"]["data"]
    source_key = preview["sourceKey"]
    stale = HubPackage(
        source_key=source_key,
        version=preview["targetVersion"],
        manifest={"old": True},
        manifest_digest="sha256:" + "0" * 64,
        preflight_id="01OLDPREFLIGHT00000000000000",
        trust="reviewed",
        admin_import=False,
        created_by="someone",
        created_at=clock.now,
    )
    runtime_api.client.put_item(
        TableName=runtime_api._table_name,
        Item=runtime_api.hub_package_item(stale)["Put"]["Item"],
    )
    resp = _install(invoke, preview["previewId"], p.preflight_id)
    assert resp["statusCode"] == 202, resp
    stored = runtime_api.get_hub_package(source_key, preview["targetVersion"])
    assert stored.preflight_id == p.preflight_id and stored.manifest != {"old": True}


def test_a_member_added_later_validates_the_installed_instance_not_the_fitted_one(
    invoke,
    hub,
    runtime_api,
    clock,
    offering,
    pricing,
    builds,
    config,  # noqa: F811 - the satellite directory fixture
    enabled_location,  # noqa: F811 - an enabled satellite location
) -> None:
    """Found live in a gate run: FLUX installed on ml.g5.8xlarge where ml.g6e.xlarge is not
    offered, then add-deployment was refused for the fitted ml.g6e.xlarge it would not run."""
    offering.unavailable = {"ml.g6e.xlarge"}
    pricing.rates["ml.p5.48xlarge"] = 63.296
    p = _passed_preflight(runtime_api, clock)
    source = {
        "type": "huggingface",
        "preflightId": p.preflight_id,
        "instanceType": "ml.p5.48xlarge",
    }
    placement = {
        "strategy": "active-passive",
        "members": [
            f.member(imageKey=SM_IMAGE),
            f.member(imageKey=SM_IMAGE, locationId=LOC, role="passive", priority=1),
        ],
    }
    preview = invoke(
        "POST",
        "/models/runtime/placement-previews",
        permissions=PLATFORM_ADMIN,
        body={"operation": "install", "source": source, "placement": placement},
    )["body"]["data"]
    assert preview["status"] == "applicable", (preview.get("refusal"), preview.get("members"))
    resp = invoke(
        "POST",
        "/models/runtime/install",
        permissions=PLATFORM_ADMIN,
        key="hub-ap",
        body={"previewId": preview["previewId"], "source": source},
    )
    assert resp["statusCode"] == 202, resp
    iid = resp["body"]["data"]["installationId"]
    f.ready(runtime_api, iid)
    third = "loc-eu-central-1-b"
    _second_location(invoke, runtime_api, config, third)
    member = f.member(imageKey=SM_IMAGE, locationId=third, role="passive", priority=2)
    add = f.create_preview(
        invoke, {"operation": "add-deployment", "installationId": iid, "member": member}
    )
    assert add["status"] == "applicable", add
    (result,) = [m for m in add["members"] if m["locationId"] == third]
    assert result["estimates"]["instanceType"] == "ml.p5.48xlarge"


POOL = ["ml.g6e.xlarge", "ml.p5.4xlarge", "ml.p5.48xlarge"]


def _preview_pool(invoke, preflight_id: str, **source: Any) -> dict[str, Any]:
    body = {
        "operation": "install",
        "source": {"type": "huggingface", "preflightId": preflight_id, **source},
        "placement": {"strategy": "single", "members": [f.member(imageKey=SM_IMAGE)]},
    }
    return invoke(
        "POST", "/models/runtime/placement-previews", permissions=PLATFORM_ADMIN, body=body
    )


@pytest.mark.parametrize(
    "source",
    [
        {"instanceType": "ml.p5.4xlarge", "instanceTypes": ["ml.p5.48xlarge"]},  # both forms
        {"instanceTypes": []},
        {"instanceTypes": ["ml.g6e.xlarge", "ml.g6e.xlarge"]},  # repeated
        {"instanceTypes": [f"ml.g6e.{i}xlarge" for i in range(6)]},  # more than 5
        {"instanceTypes": ["g6e.xlarge"]},  # not an ml. name
    ],
)
def test_a_malformed_instance_list_is_a_400(invoke, hub, runtime_api, clock, source) -> None:
    p = _passed_preflight(runtime_api, clock)
    resp = _preview_pool(invoke, p.preflight_id, **source)
    assert resp["statusCode"] == 400, resp


def test_a_listed_instance_the_weights_do_not_fit_is_refused_naming_it(
    invoke, hub, runtime_api, clock
) -> None:
    p = _passed_preflight(runtime_api, clock)
    resp = _preview_pool(invoke, p.preflight_id, instanceTypes=["ml.g6e.xlarge", "ml.g6.2xlarge"])
    assert resp["statusCode"] == 400, resp
    assert resp["body"]["error"]["code"] == "INSTANCE_NOT_ALLOWED"
    assert "ml.g6.2xlarge" in resp["body"]["error"]["message"]


def test_an_instance_list_installs_as_a_pool_and_must_match_its_preview(
    invoke, hub, runtime_api, clock
) -> None:
    p = _passed_preflight(runtime_api, clock)
    data = _preview_pool(invoke, p.preflight_id, instanceTypes=POOL)["body"]["data"]
    assert data["status"] == "applicable", data
    (member,) = data["members"]
    assert member["estimates"]["instanceType"] == "ml.g6e.xlarge"  # priced as the first
    src = {"type": "huggingface", "preflightId": p.preflight_id}
    for wrong in ({}, {"instanceTypes": POOL[::-1]}, {"instanceType": "ml.g6e.xlarge"}):
        resp = invoke(
            "POST",
            "/models/runtime/install",
            permissions=PLATFORM_ADMIN,
            key="hub-pool-bad",
            body={"previewId": data["previewId"], "source": {**src, **wrong}},
        )
        assert resp["statusCode"] == 409, resp
        assert resp["body"]["error"]["code"] == "PREVIEW_MISMATCH"
    resp = invoke(
        "POST",
        "/models/runtime/install",
        permissions=PLATFORM_ADMIN,
        key="hub-pool",
        body={"previewId": data["previewId"], "source": {**src, "instanceTypes": POOL}},
    )
    assert resp["statusCode"] == 202, resp
    part = runtime_api.read_model(resp["body"]["data"]["installationId"])
    (dep,) = part.deployments
    assert dep.driver_config["instance_types"] == POOL
    assert dep.driver_config["provision_timeout_seconds"] <= 3600


def test_a_pool_type_with_no_quota_headroom_is_a_warning_and_is_not_priced(
    invoke, hub, runtime_api, clock, offering
) -> None:
    offering.free = {POOL[0]: 0, POOL[1]: 1}
    p = _passed_preflight(runtime_api, clock)
    data = _preview_pool(invoke, p.preflight_id, instanceTypes=POOL)["body"]["data"]
    assert data["status"] == "applicable", data
    assert f"POOL_TYPE_DROPPED:{POOL[0]}" in data["warnings"]
    (member,) = data["members"]
    assert member["estimates"]["instanceType"] == POOL[1]  # the first type left


def test_a_pool_with_no_quota_headroom_at_all_is_refused(
    invoke, hub, runtime_api, clock, offering
) -> None:
    offering.free = dict.fromkeys(POOL, 0)
    p = _passed_preflight(runtime_api, clock)
    data = _preview_pool(invoke, p.preflight_id, instanceTypes=POOL)["body"]["data"]
    assert data["status"] == "refused", data
    assert data["refusal"]["code"] == "QUOTA_EXCEEDED"


def test_a_single_type_is_not_checked_for_headroom(
    invoke, hub, runtime_api, clock, offering
) -> None:
    offering.free = {"ml.g6e.xlarge": 0}
    p = _passed_preflight(runtime_api, clock)
    assert _preview(invoke, p.preflight_id)["body"]["data"]["status"] == "applicable"
