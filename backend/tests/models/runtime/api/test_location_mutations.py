"""Location update, probe, decommission, health and capabilities routes."""

from __future__ import annotations

from typing import Any

import pytest

from models.runtime.api import deps
from models.runtime.state.enums import LocationStatus

from .conftest import PLATFORM_ADMIN, TENANT_ADMIN, FakeWorker
from .test_locations_create import _create, _satellite, config  # noqa: F401 - fixture

LOC = "loc-eu-central-1-a"
PATH = f"/models/runtime/locations/{LOC}"


@pytest.fixture
def location(invoke, config, runtime_api) -> Any:  # noqa: ANN001, F811
    _satellite(config)
    assert _create(invoke)["statusCode"] == 202
    return runtime_api


def _set(table, status: LocationStatus) -> int:  # noqa: ANN001
    current = table.get_location(LOC)
    saved = table.put_location(
        current.model_copy(update={"status": status}),
        expected_record_version=current.record_version,
    )
    return saved.record_version


def _patch(invoke, body, key="patch-1", permissions=PLATFORM_ADMIN):  # noqa: ANN001, ANN202
    return invoke("PATCH", PATH, permissions=permissions, key=key, body=body)


def test_disable_and_enable_go_through_probing(invoke, location) -> None:
    version = _set(location, LocationStatus.ENABLED)
    resp = _patch(invoke, {"recordVersion": version, "status": "disabled"})
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"]["status"] == "disabled"
    version = resp["body"]["data"]["recordVersion"]
    resp = _patch(invoke, {"recordVersion": version, "status": "enabled"}, key="patch-2")
    # Enabling installs nothing: the worker enables a satellite location once its probe passes.
    assert resp["body"]["data"]["status"] == "probing"


def test_a_stale_record_version_is_refused(invoke, location) -> None:
    _set(location, LocationStatus.ENABLED)
    resp = _patch(invoke, {"recordVersion": 1, "status": "disabled"})
    assert resp["statusCode"] == 409
    assert resp["body"]["error"]["code"] == "RECORD_VERSION_CONFLICT"


def test_a_registering_location_cannot_be_enabled(invoke, location) -> None:
    version = location.get_location(LOC).record_version
    resp = _patch(invoke, {"recordVersion": version, "status": "enabled"})
    assert resp["statusCode"] == 409 and resp["body"]["error"]["code"] == "STATE_CONFLICT"


def test_residency_and_cost_tier_change(invoke, location) -> None:
    version = location.get_location(LOC).record_version
    resp = _patch(
        invoke,
        {"recordVersion": version, "residency": {"jurisdictions": ["DE"]}, "costTier": "spot"},
    )
    assert resp["statusCode"] == 202
    saved = location.get_location(LOC)
    assert saved.residency.jurisdictions == ["DE"] and saved.cost_tier == "spot"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", PATH, {"recordVersion": 1, "status": "disabled"}),
        ("DELETE", PATH, None),
        ("POST", f"{PATH}/probe", None),
    ],
)
def test_a_tenant_super_admin_is_refused(invoke, location, method, path, body) -> None:
    resp = invoke(method, path, permissions=TENANT_ADMIN, key="k-1", body=body)
    assert resp["statusCode"] == 403


def test_probe_hands_off_to_the_location_worker(invoke, location, monkeypatch) -> None:
    worker = FakeWorker()
    monkeypatch.setattr(deps, "locations_worker", lambda: worker)
    resp = invoke("POST", f"{PATH}/probe", permissions=PLATFORM_ADMIN, key="probe-1")
    assert resp["statusCode"] == 202, resp
    assert worker.commands == [{"action": "probe", "locationId": LOC}]


def test_decommission_starts_cleanup_and_replays(invoke, location) -> None:
    resp = invoke("DELETE", PATH, permissions=PLATFORM_ADMIN, key="dec-1")
    assert resp["statusCode"] == 202, resp
    saved = location.get_location(LOC)
    assert saved.status == LocationStatus.DECOMMISSIONING
    assert saved.foundation_progress["phase"] == "cleanup"
    again = invoke("DELETE", PATH, permissions=PLATFORM_ADMIN, key="dec-1")
    assert (
        again["statusCode"] == 202
        and location.get_location(LOC).record_version == saved.record_version
    )


def test_home_cannot_be_decommissioned(invoke, location) -> None:
    resp = invoke("DELETE", "/models/runtime/locations/home", permissions=PLATFORM_ADMIN, key="d-h")
    assert resp["statusCode"] == 409
    assert resp["body"]["error"]["code"] == "LOCATION_PROTECTED"


def test_health_shows_probe_and_foundation_without_secrets(invoke, location) -> None:
    current = location.get_location(LOC)
    location.put_location(
        current.model_copy(
            update={
                "health": {
                    "status": "healthy",
                    "probedAt": "2026-11-12T21:00:00Z",
                    "checks": {"gateway": {"ok": True, "invokers": ["arn:aws:iam::1:role/x"]}},
                },
                "foundation_progress": {"phase": "probe", "s3_prefix_list_id": "pl-1"},
                "foundation_version": "1.0.0",
            }
        ),
        expected_record_version=current.record_version,
    )
    resp = invoke("GET", f"{PATH}/health", permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 200, resp
    data = resp["body"]["data"]
    assert data["probe"]["status"] == "healthy"
    assert data["foundation"] == {"version": "1.0.0", "phase": "probe", "reason": None}
    assert "arn:" not in str(data) and "pl-1" not in str(data)


def test_capabilities_list_the_enabled_drivers(invoke, location) -> None:
    resp = invoke("GET", f"{PATH}/capabilities", permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 200
    assert [d["id"] for d in resp["body"]["data"]["drivers"]] == ["sagemaker-async"]
