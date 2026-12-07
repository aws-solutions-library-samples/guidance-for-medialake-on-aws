"""``POST/GET /models/runtime/placement-previews``."""

from __future__ import annotations

from datetime import timedelta

import pytest

from models.runtime.api import deps
from models.runtime.drivers.registry_dispatch import import_control_adapter
from models.runtime.infra.runtime_table import _marshal
from models.runtime.state.entities import PREVIEW_RETENTION, LocationDriver
from models.runtime.state.identity import is_ulid, new_id, ulid_created_at

from .. import state_builders as b
from . import flows as f
from .conftest import PLATFORM_ADMIN, STUB_ID, TENANT_ADMIN, USER_ID, V2


def test_install_preview_is_applicable_and_bound(invoke, runtime_api, clock) -> None:
    p = f.create_preview(invoke)
    assert is_ulid(p["previewId"]) and ulid_created_at(p["previewId"]) <= clock.now
    assert p["status"] == "applicable" and p["operation"] == "install"
    assert p["sourceKey"] == "package:moss-transcribe-diarize-0-9b#default"
    assert p["targetVersion"] == "1.0.0" and p["planDeadline"] == "PT8H"
    assert "refusal" not in p  # None is omitted from the envelope
    assert p["expiresAt"] == "2026-11-07T13:00:00.000000Z"  # one hour after creation
    (m,) = p["members"]
    assert m["locationId"] == "home" and m["driver"] == "sagemaker-async"
    assert m["accepted"] is True and m["imageKey"] == f.SM_IMAGE
    # A home SageMaker member carries its cost basis; the fake prices no MOSS instance,
    # so the cost total is unpriced (a warning, not a refusal).
    assert p["warnings"] == ["COST_UNPRICED"] and p["consumed"] is False
    assert p["estimates"] == {
        "fixedPerMonthUsd": 0.0,
        "projectedPerMonthUsd": "unpriced",
        "storagePerMonthUsd": "unpriced",
        "transferCeilingPerMonthUsd": 0.0,
        "totalPerMonthUsd": "unpriced",
        "members": 1,
    }
    stored = runtime_api.get_preview(p["previewId"])
    # bound to LOCATION#home's recordVersion; a first install has no versionToken
    assert stored.snapshot.record_versions == {"LOCATION#home": 1}
    assert stored.snapshot.version_token is None


def test_stored_ttl_is_expires_at_plus_seven_days(invoke, runtime_api) -> None:
    p = f.create_preview(invoke)
    item = runtime_api._get(f"PREVIEW#{p['previewId']}", "PREVIEW")
    stored = runtime_api.get_preview(p["previewId"])
    assert item["ttl"] == int((stored.expires_at + PREVIEW_RETENTION).timestamp())
    assert item["ttl"] == int((b.NOW + timedelta(hours=1, days=7)).timestamp())


def test_get_returns_the_preview_then_expired_while_retained(invoke, runtime_api, clock) -> None:
    pid = f.create_preview(invoke)["previewId"]
    resp = invoke("GET", f"{f.PREVIEWS}/{pid}", permissions="platform.models:read")
    assert resp["statusCode"] == 200 and resp["body"]["data"]["status"] == "applicable"
    clock.advance(timedelta(hours=1))
    resp = invoke("GET", f"{f.PREVIEWS}/{pid}", permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 200 and resp["body"]["data"]["status"] == "expired"


def test_get_after_ttl_deletion_is_expired_by_ulid_age(invoke, runtime_api, clock) -> None:
    pid = f.create_preview(invoke)["previewId"]
    runtime_api.client.delete_item(
        TableName=runtime_api.table_name, Key=_marshal({"PK": f"PREVIEW#{pid}", "SK": "PREVIEW"})
    )
    clock.advance(timedelta(hours=1, days=7, seconds=1))
    resp = invoke("GET", f"{f.PREVIEWS}/{pid}", permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 410 and resp["body"]["error"]["code"] == "PREVIEW_EXPIRED"


@pytest.mark.parametrize("preview_id", ["not-a-ulid", "x" * 26, "__fresh__"])
def test_unknown_preview_is_not_found(invoke, runtime_api, clock, preview_id) -> None:
    pid = new_id(at=clock.now) if preview_id == "__fresh__" else preview_id
    resp = invoke("GET", f"{f.PREVIEWS}/{pid}", permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 404 and resp["body"]["error"]["code"] == "PREVIEW_NOT_FOUND"


@pytest.mark.parametrize(("deadline", "status"), [("PT24H", "applicable"), ("PT25H", "refused")])
def test_plan_deadline_pt24h_is_accepted_and_pt25h_refused(
    invoke, runtime_api, deadline, status
) -> None:
    placement = {"members": [f.member()], "rollout": {"planDeadline": deadline}}
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    assert p["status"] == status, p
    assert p.get("planDeadline") == (deadline if status == "applicable" else None)
    if status == "refused":
        assert p["refusal"]["code"] == "ROLLOUT_DEADLINE_INVALID"


def test_a_second_member_is_placement_unsupported(invoke, runtime_api) -> None:
    placement = {
        "strategy": "single",
        "members": [f.member(), f.member(locationId="loc-eu-central-1-a")],
    }
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    assert p["status"] == "refused" and p["refusal"]["code"] == "PLACEMENT_UNSUPPORTED"


def test_active_active_with_one_member_is_placement_invalid(invoke, runtime_api) -> None:
    placement = {"strategy": "active-active", "members": [f.member()]}
    p = f.create_preview(invoke, f.install_preview_body(placement=placement))
    assert p["refusal"]["code"] == "PLACEMENT_INVALID"


LC_MEMBER = {"driver": "lambda-container", "imageKey": "lambda-runtime-v1#arm64"}


def _lambda_preview(invoke, runtime_api, *, home_lists: bool) -> dict:
    drivers = [LocationDriver(id="sagemaker-async", version_range=">=1 <2")]
    if home_lists:
        drivers.append(LocationDriver(id="lambda-container", version_range=">=1 <2"))
    runtime_api.put_location(b.home(drivers=drivers), expected_record_version=1)
    body = f.install_preview_body(
        source=f.source(modelId=STUB_ID), placement={"members": [f.member(**LC_MEMBER)]}
    )
    return f.create_preview(invoke, body)


@pytest.mark.parametrize("env", ["dev", "prod"], ids=["nonprod", "production"])
def test_lambda_container_previews_unflagged_on_single_home(
    invoke, runtime_api, monkeypatch, env
) -> None:
    """Accepted at a gate review: no flag, production names included, as
    long as home lists it (which the custom resource now always writes)."""
    monkeypatch.setenv("MODELS_RUNTIME_EXPERIMENTAL_DRIVERS", "")
    monkeypatch.setenv("ENVIRONMENT", env)
    p = _lambda_preview(invoke, runtime_api, home_lists=True)
    assert p["status"] == "applicable" and not p.get("refusal"), p


def test_the_accepted_driver_needs_no_flag_and_previews_in_production(
    invoke, runtime_api, monkeypatch
) -> None:
    monkeypatch.setenv("MODELS_RUNTIME_EXPERIMENTAL_DRIVERS", "")
    monkeypatch.setenv("ENVIRONMENT", "prod")
    p = f.create_preview(invoke)
    assert p["status"] == "applicable" and not p.get("refusal"), p


@pytest.mark.parametrize(
    ("env", "flag"), [("dev", ""), ("prod", "sagemaker-async")], ids=["no-flag", "production"]
)
def test_an_experimental_driver_is_driver_not_accepted_unless_flagged_in_nonprod(
    invoke, runtime_api, monkeypatch, experimental_registry, env, flag
) -> None:
    monkeypatch.setattr(deps, "registry", lambda: experimental_registry)
    # The control adapter checks acceptance against its own registry copy too.
    monkeypatch.setattr(
        deps,
        "driver_factory",
        lambda: (
            lambda entry: import_control_adapter(entry)(
                experimental_drivers=tuple(d for d in [flag] if d),
                driver_registry=experimental_registry,
            )
        ),
    )
    monkeypatch.setenv("MODELS_RUNTIME_EXPERIMENTAL_DRIVERS", flag)
    monkeypatch.setenv("ENVIRONMENT", env)
    assert f.create_preview(invoke)["refusal"]["code"] == "DRIVER_NOT_ACCEPTED"


@pytest.mark.parametrize(
    ("update", "code"),
    [
        ({"imageKey": "sagemaker-serving-v1#arm64"}, "IMAGE_CONTRACT_MISMATCH"),
        ({"profile": "llm"}, "PLACEMENT_INVALID"),
        ({"driver": "no-such-driver"}, "DRIVER_UNKNOWN"),
    ],
)
def test_member_admission_refusals(invoke, runtime_api, update, code) -> None:
    p = f.create_preview(
        invoke, f.install_preview_body(placement={"members": [f.member(**update)]})
    )
    assert p["status"] == "refused" and p["refusal"]["code"] == code, p


def test_home_not_enabling_the_driver_is_placement_unsupported(invoke, runtime_api) -> None:
    runtime_api.put_location(b.home(drivers=[]), expected_record_version=1)
    assert f.create_preview(invoke)["refusal"]["code"] == "PLACEMENT_UNSUPPORTED"


def test_unknown_package_or_variant(invoke, runtime_api) -> None:
    resp = invoke(
        "POST",
        f.PREVIEWS,
        permissions=PLATFORM_ADMIN,
        body=f.install_preview_body(source=f.source("9.9.9")),
    )
    assert resp["statusCode"] == 404 and resp["body"]["error"]["code"] == "NOT_FOUND"
    resp = invoke(
        "POST",
        f.PREVIEWS,
        permissions=PLATFORM_ADMIN,
        body=f.install_preview_body(source=f.source(variant="fp16")),
    )
    assert resp["statusCode"] == 422 and resp["body"]["error"]["code"] == "SOURCE_KEY_INVALID"


@pytest.mark.parametrize("model_id", ["../etc", "Moss", "a/b"])
def test_package_path_segments_are_never_traversed(invoke, runtime_api, model_id) -> None:
    body = f.install_preview_body(source=f.source() | {"modelId": model_id})
    resp = invoke("POST", f.PREVIEWS, permissions=PLATFORM_ADMIN, body=body)
    assert resp["statusCode"] == 404, resp


def test_malformed_bodies_are_400(invoke, runtime_api) -> None:
    for body in (
        {"operation": "install", "source": f.source(), "placement": {"memberz": []}},
        {
            "operation": "install",
            "source": f.source(),
            "placement": {"members": [f.member(imageKey="x")]},
        },
        {
            "operation": "install",
            "source": f.source(),
            "placement": {"members": [f.member()], "rollout": {"planDeadline": "8 hours"}},
        },
        {"operation": "nope"},
    ):
        resp = invoke("POST", f.PREVIEWS, permissions=PLATFORM_ADMIN, body=body)
        assert resp["statusCode"] == 400, (body, resp)
        assert resp["body"]["error"]["code"] == "VALIDATION_ERROR"


def test_upgrade_preview_binds_token_policy_version_and_records(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    f.ready(runtime_api, iid)
    p = f.upgrade_preview(invoke, iid)
    assert p["status"] == "applicable" and p["installationId"] == iid
    assert p["targetVersion"] == V2
    stored = runtime_api.get_preview(p["previewId"])
    model = runtime_api.get_model(iid)
    assert stored.snapshot.version_token == model.version_token
    assert stored.snapshot.policy_version == model.placement.policy_version == 1
    assert stored.snapshot.record_versions == {"VERSION#1.0.0": 1, "LOCATION#home": 1}


def test_upgrade_preview_while_a_rollout_is_open_is_refused(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]  # the install Rollout is still running
    p = f.upgrade_preview(invoke, iid)
    assert p["status"] == "refused" and p["refusal"]["code"] == "ROLLOUT_IN_PROGRESS"


def test_upgrade_preview_to_the_current_version_is_422(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    resp = invoke(
        "POST",
        f.PREVIEWS,
        permissions=PLATFORM_ADMIN,
        body={"operation": "upgrade", "installationId": iid, "targetVersion": "1.0.0"},
    )
    assert resp["statusCode"] == 422 and resp["body"]["error"]["code"] == "PLACEMENT_INVALID"


def test_preview_is_audited_with_the_user_and_driver(invoke, runtime_api, audit) -> None:
    p = f.create_preview(invoke)
    (event,) = audit.of("ModelPlacementPreviewCreated")
    assert event["actor_id"] == USER_ID and event["actor_type"] == "user"
    assert event["location_id"] == "home" and event["driver_id"] == "sagemaker-async"
    assert event["driver_version"] == "1.0.0" and event["preview_id"] == p["previewId"]


@pytest.mark.parametrize("permissions", [TENANT_ADMIN, "platform.models:read", "models:*", ""])
def test_create_needs_platform_models_manage(invoke, runtime_api, permissions) -> None:
    resp = invoke("POST", f.PREVIEWS, permissions=permissions, body=f.install_preview_body())
    assert resp["statusCode"] == 403, resp


@pytest.mark.parametrize("permissions", [TENANT_ADMIN, "*:read", "models:read", ""])
def test_get_needs_platform_models_read(invoke, runtime_api, permissions) -> None:
    pid = f.create_preview(invoke)["previewId"]
    resp = invoke("GET", f"{f.PREVIEWS}/{pid}", permissions=permissions)
    assert resp["statusCode"] == 403 and pid not in resp["raw"]
