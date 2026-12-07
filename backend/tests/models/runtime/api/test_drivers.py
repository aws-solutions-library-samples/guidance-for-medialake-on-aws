"""``GET /models/runtime/drivers`` and the health route on ``modelctl-api`` (task 1.0c)."""

from __future__ import annotations

import pytest

from models.runtime.api import deps
from models.runtime.driver_registry import load_registry

from ..paths import REAL_REGISTRY, TEST_REGISTRY
from .conftest import PLATFORM_ADMIN, TENANT_ADMIN

DRIVERS = "/models/runtime/drivers"
ALLOWED_KEYS = {"id", "version", "acceptance", "imageContracts", "capabilities"}


@pytest.fixture()
def real_registry_wired(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = load_registry(REAL_REGISTRY)
    monkeypatch.setattr(deps, "registry", lambda: registry)


def test_default_registry_is_the_repository_file() -> None:
    assert deps.registry().entries == load_registry(REAL_REGISTRY).entries


def test_lists_every_registry_entry(invoke, real_registry_wired) -> None:
    resp = invoke("GET", DRIVERS, permissions=PLATFORM_ADMIN)
    assert resp["statusCode"] == 200, resp
    items = resp["body"]["data"]["items"]
    assert [(i["id"], i["version"], i["acceptance"]) for i in items] == [
        ("sagemaker-async", "1.0.0", "accepted"),
        ("lambda-container", "1.0.0", "accepted"),
        ("sagemaker-serverless", "0.0.0", "future"),
    ]
    sm = items[0]
    assert sm["imageContracts"] == [
        {"contract": "sagemaker-serving-v1", "architectures": ["amd64"]}
    ]
    caps = sm["capabilities"]
    assert caps["invocation"] == {
        "sync": False,
        "async": True,
        "maxRequestBytes": 1073741824,
        "maxRuntimeSeconds": 3600,
    }
    assert caps["scaleToZero"] is True and caps["crossAccount"] is True
    # a future driver has no contracts and no schema, and the route does not invent any
    assert items[2]["imageContracts"] == []


def test_adapters_and_module_paths_are_never_exposed(invoke, monkeypatch) -> None:
    """Neither the production nor the test registry's adapter paths leave the API."""
    for path in (REAL_REGISTRY, TEST_REGISTRY):
        registry = load_registry(path)
        monkeypatch.setattr(deps, "registry", lambda r=registry: r)
        resp = invoke("GET", DRIVERS, permissions=PLATFORM_ADMIN)
        assert resp["statusCode"] == 200, resp
        raw = resp["raw"]
        for marker in (
            "control_adapter",
            "controlAdapter",
            "invocation_adapter",
            "invocationAdapter",
            "config_schema",
            "configSchema",
            "schema.json",
            ".drivers.",
            "sagemaker_async",
            "SageMakerAsyncDriver",
            "fake_local_driver",
            "FakeLocalDriver",
        ):
            assert marker not in raw, f"{marker!r} leaked from {path.name}"
        for item in resp["body"]["data"]["items"]:
            assert set(item) == ALLOWED_KEYS, set(item) ^ ALLOWED_KEYS


def test_platform_models_read_is_accepted(invoke, real_registry_wired) -> None:
    assert invoke("GET", DRIVERS, permissions="platform.models:read")["statusCode"] == 200


@pytest.mark.parametrize(
    "permissions",
    [TENANT_ADMIN, "*:read", "models:read", "platform.locations:read", ""],
    ids=["tenant-star-star", "star-read", "tenant-models-read", "locations-only", "none"],
)
def test_without_platform_models_read_is_refused(invoke, real_registry_wired, permissions) -> None:
    resp = invoke("GET", DRIVERS, permissions=permissions)
    assert resp["statusCode"] == 403, resp
    assert "sagemaker-async" not in resp["raw"]


def test_health_probes_the_runtime_table(invoke, table) -> None:
    resp = invoke("GET", "/models/runtime/health", permissions="platform.observability:read")
    assert resp["statusCode"] == 200, resp
    assert "models-runtime-table" in resp["raw"]
