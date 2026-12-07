"""The search intent router is installed and kept current by the platform, never by hand."""

from __future__ import annotations

import pytest

from models.runtime.api import deps, platform_models, service
from models.runtime.packages import DirectoryPackageCatalog, default_packages_root
from models.runtime.state.entities import LocationDriver

from .. import state_builders as b
from .conftest import PLATFORM_ADMIN
from .test_hub_install import hub  # noqa: F401 - the fixture

pytestmark = pytest.mark.usefixtures("hub")

ROUTER = "package:qwen25-05b-search-intent#default"
BINDING = "search-intent-router"


@pytest.fixture(autouse=True)
def shipped_packages(runtime_api, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = DirectoryPackageCatalog(default_packages_root(), deps.registry())
    monkeypatch.setattr(deps, "packages", lambda: catalog)
    # Home lists both drivers, as the home location custom resource writes it.
    drivers = [
        LocationDriver(id="sagemaker-async", version_range=">=1 <2"),
        LocationDriver(id="lambda-container", version_range=">=1 <2"),
    ]
    runtime_api.put_location(b.home(drivers=drivers), expected_record_version=1)


def _router_installations():
    return [
        p
        for p in service.list_installations(service.runtime())
        if p.model is not None and p.model.source_key == ROUTER
    ]


def test_installs_the_router_when_it_is_missing() -> None:
    outcome = platform_models.ensure_platform_models(service.runtime())
    assert outcome[BINDING].startswith("installing:"), outcome
    (part,) = _router_installations()
    assert part.model.installed_by == platform_models.PLATFORM_ACTOR
    assert part.model.desired_version == "1.0.0"


def test_a_second_run_installs_nothing_more() -> None:
    platform_models.ensure_platform_models(service.runtime())
    again = platform_models.ensure_platform_models(service.runtime())
    assert again[BINDING].startswith("waiting:"), again
    assert len(_router_installations()) == 1


def test_the_router_is_not_in_the_install_list(invoke) -> None:
    resp = invoke("GET", "/models/runtime/packages", permissions=PLATFORM_ADMIN)
    ids = [i["modelId"] for i in resp["body"]["data"]["items"]]
    assert "qwen25-05b-search-intent" not in ids


def test_the_installation_is_flagged_platform_managed(invoke) -> None:
    platform_models.ensure_platform_models(service.runtime())
    resp = invoke("GET", "/models/runtime", permissions=PLATFORM_ADMIN)
    (router,) = [i for i in resp["body"]["data"]["items"] if i["sourceKey"] == ROUTER]
    assert router["platformManaged"] is True


def test_it_cannot_be_uninstalled_by_hand(invoke) -> None:
    platform_models.ensure_platform_models(service.runtime())
    (part,) = _router_installations()
    resp = invoke(
        "DELETE",
        f"/models/runtime/{part.model.installation_id}",
        permissions=PLATFORM_ADMIN,
        key="uninstall-router",
    )
    assert resp["statusCode"] >= 400, resp
    assert resp["body"]["error"]["code"] == "PLATFORM_BINDING_REFUSED", resp
    assert _router_installations()[0].model.aggregate_status.value != "removing"


def test_the_handler_runs_the_ensure_event(lambda_context) -> None:
    from models.runtime.api.handler import handler

    out = handler({"action": "ensure_platform_models"}, lambda_context)
    assert out["outcome"][BINDING].startswith("installing:"), out
