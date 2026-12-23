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


def _as_templates_service(invoke_raw, permissions: str, body: dict) -> dict:
    """Call the route as the Templates Service on behalf of user u-1."""
    return invoke_raw(
        body,
        claims={
            "principalType": "service",
            "principalId": "templates-service",
            "userId": "u-1",
            "tenantId": "t-1",
            "permissions": permissions,
        },
    )


@pytest.fixture
def invoke_raw(lambda_context):
    """POST the requirement route with exactly the authorizer context given."""
    import json

    from models.runtime.api import handler as api_handler

    def _invoke(body: dict, *, claims: dict) -> dict:
        path = "/models/runtime/requirements"
        event = {
            "httpMethod": "POST",
            "path": path,
            "resource": path,
            "pathParameters": None,
            "queryStringParameters": None,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body),
            "isBase64Encoded": False,
            "requestContext": {
                "stage": "v1",
                "requestId": "test-request-id",
                "identity": {"sourceIp": "127.0.0.1"},
                "httpMethod": "POST",
                "path": path,
                "resourcePath": path,
                "authorizer": claims,
            },
            "stageVariables": None,
        }
        resp = api_handler.handler(event, lambda_context)
        raw = resp.get("body") or ""
        return {"statusCode": resp["statusCode"], "body": json.loads(raw) if raw else {}}

    return _invoke


def _body(*items, dry_run=True) -> dict:
    return {
        "requirements": [{"modelId": m, "versionRange": r} for m, r in items],
        "dryRun": dry_run,
    }


def test_the_route_answers_every_requirement_in_order(invoke_raw) -> None:
    resp = _as_templates_service(
        invoke_raw, "templates:import", _body((SAT, RANGE), (SAT, ">=9.0.0"))
    )
    assert resp["statusCode"] == 200, resp
    items = resp["body"]["data"]["items"]
    assert [(i["modelId"], i["action"]) for i in items] == [(SAT, "install"), (SAT, "unavailable")]
    assert _installations() == []


def test_the_route_accepts_the_templates_service_only(invoke, invoke_raw) -> None:
    # A person holding every permission, platform ones included, cannot call it directly.
    for permissions in (PLATFORM_ADMIN, TENANT_ADMIN):
        denied = invoke(
            "POST",
            "/models/runtime/requirements",
            permissions=permissions,
            body=_body((SAT, RANGE)),
        )
        assert denied["statusCode"] == 403, denied
    other = invoke_raw(
        _body((SAT, RANGE)),
        claims={
            "principalType": "service",
            "principalId": "pipelines-service",
            "userId": "u-1",
            "permissions": "templates:import",
        },
    )
    assert other["statusCode"] == 403, other
    no_import = _as_templates_service(invoke_raw, "templates:read", _body((SAT, RANGE)))
    assert no_import["statusCode"] == 403, no_import


def test_an_importer_installs_a_per_call_model_and_the_audit_names_them(invoke_raw, audit) -> None:
    resp = _as_templates_service(invoke_raw, "templates:import", _body((SAT, RANGE), dry_run=False))
    assert resp["statusCode"] == 200, resp
    (item,) = resp["body"]["data"]["items"]
    assert item["action"] == "install"
    assert len(_installations()) == 1
    assert {e["actor_id"] for e in audit.of(service.AuditType.INSTALL_REQUESTED)} == {"u-1"}


def test_an_importer_may_not_install_a_model_that_runs_instances(invoke_raw) -> None:
    resp = _as_templates_service(
        invoke_raw, "templates:import", _body(("allin1-structure", RANGE), dry_run=False)
    )
    (item,) = resp["body"]["data"]["items"]
    assert item["action"] == "admin_required"
    assert "platform.models:manage" in item["detail"]
    assert _installations("allin1-structure") == []


def test_a_platform_administrators_import_installs_it(invoke_raw) -> None:
    resp = _as_templates_service(
        invoke_raw,
        "templates:import,platform.models:manage",
        _body(("allin1-structure", RANGE)),
    )
    (item,) = resp["body"]["data"]["items"]
    assert item["action"] == "install"


def test_a_malformed_range_names_its_position(invoke_raw) -> None:
    resp = _as_templates_service(invoke_raw, "templates:import", _body((SAT, RANGE), (SAT, "nope")))
    assert resp["statusCode"] == 400, resp
    assert "requirements[1].versionRange" in resp["body"]["error"]["message"]


def _with_current(monkeypatch, *, status, version="1.0.0"):
    """Make ``ensure_requirement`` see one installation of SAT in ``status``."""
    from types import SimpleNamespace

    from models.runtime.state.enums import ModelStatus
    from models.runtime.state.identity import package_source_key

    model = SimpleNamespace(
        source_key=package_source_key(SAT),
        aggregate_status=ModelStatus(status),
        desired_version=version,
        installation_id="inst-1",
    )
    monkeypatch.setattr(service, "list_installations", lambda rt: [SimpleNamespace(model=model)])


@pytest.mark.parametrize(
    ("status", "action"),
    [
        ("installing", "pending"),
        ("upgrading", "pending"),
        ("removing", "waiting"),
        ("degraded", "waiting"),
        ("ready", "met"),
    ],
)
def test_an_installation_answers_by_its_state(monkeypatch, status, action) -> None:
    _with_current(monkeypatch, status=status)
    out = requirements.ensure_requirement(
        service.runtime(), SAT, RANGE, actor="u-1", privileged=False
    )
    assert out.action == action


def test_an_importer_may_not_upgrade_an_installed_model(monkeypatch) -> None:
    _with_current(monkeypatch, status="ready", version="0.9.0")
    out = requirements.ensure_requirement(
        service.runtime(), SAT, RANGE, actor="u-1", privileged=False
    )
    assert (out.action, out.version, out.installation_id) == ("admin_required", "1.0.0", "inst-1")
    privileged = requirements.ensure_requirement(
        service.runtime(), SAT, RANGE, actor="u-1", dry_run=True
    )
    assert privileged.action == "upgrade"
