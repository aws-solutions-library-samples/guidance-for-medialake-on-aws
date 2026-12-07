"""A template package's model requirement installs the model it needs.

On a fresh deployment nothing installed the self-hosted models the news and live-source
packages call, so every voice and diarization step failed ``MODEL_REMOVED`` until an
operator installed six models by hand. The Templates Service now ensures each declared
requirement when a package is installed or upgraded.
"""

from __future__ import annotations

import pytest

from models.runtime.api import deps, requirements, service
from models.runtime.packages import DirectoryPackageCatalog, default_packages_root
from models.runtime.state.entities import LocationDriver

from .. import state_builders as b
from .conftest import PLATFORM_ADMIN, TENANT_ADMIN
from .test_hub_install import hub  # noqa: F401 - the fixture

pytestmark = pytest.mark.usefixtures("hub")

SAT = "sat-3l-sm-onnx"
RANGE = ">=1.0.0 <2.0.0"


@pytest.fixture(autouse=True)
def shipped_packages(runtime_api, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = DirectoryPackageCatalog(default_packages_root(), deps.registry())
    monkeypatch.setattr(deps, "packages", lambda: catalog)
    drivers = [
        LocationDriver(id="sagemaker-async", version_range=">=1 <2"),
        LocationDriver(id="lambda-container", version_range=">=1 <2"),
    ]
    runtime_api.put_location(b.home(drivers=drivers), expected_record_version=1)


def _installations(model_id: str = SAT):
    return [
        p
        for p in service.list_installations(service.runtime())
        if p.model is not None and p.model.source_key == f"package:{model_id}#default"
    ]


def test_a_fresh_deployment_installs_the_newest_release_in_range_on_lambda() -> None:
    out = requirements.ensure_requirement(service.runtime(), SAT, RANGE, actor="u-1")

    assert (out.action, out.version, out.status) == ("install", "1.0.0", "installing")
    (part,) = _installations()
    assert part.model.installation_id == out.installation_id
    assert part.model.desired_version == "1.0.0"
    assert {d.driver_id for d in part.deployments} == {"lambda-container"}


def test_a_second_package_needing_the_model_installs_nothing_more() -> None:
    requirements.ensure_requirement(service.runtime(), SAT, RANGE, actor="u-1")
    again = requirements.ensure_requirement(service.runtime(), SAT, "^1.0.0", actor="u-2")

    assert again.action == "pending"
    assert len(_installations()) == 1


def test_a_dry_run_reports_the_install_and_writes_nothing() -> None:
    out = requirements.ensure_requirement(service.runtime(), SAT, RANGE, actor="u-1", dry_run=True)

    assert (out.action, out.version, out.dry_run) == ("install", "1.0.0", True)
    assert _installations() == []


def test_a_range_no_shipped_release_satisfies_is_unavailable() -> None:
    out = requirements.ensure_requirement(service.runtime(), SAT, ">=9.0.0", actor="u-1")

    assert out.action == "unavailable"
    assert _installations() == []


def test_a_malformed_range_is_refused() -> None:
    with pytest.raises(ValueError):
        requirements.ensure_requirement(service.runtime(), SAT, "one point oh", actor="u-1")


def test_the_route_needs_manage_and_answers_the_outcome(invoke) -> None:
    body = {"modelId": SAT, "versionRange": RANGE, "dryRun": True}
    denied = invoke("POST", "/models/runtime/requirements", permissions=TENANT_ADMIN, body=body)
    assert denied["statusCode"] == 403, denied

    resp = invoke("POST", "/models/runtime/requirements", permissions=PLATFORM_ADMIN, body=body)
    assert resp["statusCode"] == 200, resp
    data = resp["body"]["data"]
    assert (data["modelId"], data["action"], data["version"], data["dryRun"]) == (
        SAT,
        "install",
        "1.0.0",
        True,
    )

    bad = invoke(
        "POST",
        "/models/runtime/requirements",
        permissions=PLATFORM_ADMIN,
        body={"modelId": SAT, "versionRange": "nope"},
    )
    assert bad["statusCode"] == 400, bad
