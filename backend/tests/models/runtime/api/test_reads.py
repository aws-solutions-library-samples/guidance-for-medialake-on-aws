"""The installation read routes and their response allowlists."""

from __future__ import annotations

import pytest

from models.runtime.infra.runtime_table import _marshal, model_pk

from . import flows as f
from .conftest import PLATFORM_ADMIN, TENANT_ADMIN

INSTALLATION_KEYS = {
    "installationId",
    "pendingPlans",
    "platformManaged",
    "sourceKey",
    "providerModelId",
    "modelId",
    "variant",
    "displaySlug",
    "desiredVersion",
    "status",
    "placement",
    "installedBy",
    "installedAt",
    "updatedAt",
    "versions",
    "deployments",
    "rollouts",
}
DEPLOYMENT_KEYS = {
    "deploymentId",
    "priority",
    "weight",
    "installationId",
    "status",
    "locationId",
    "profile",
    "driverId",
    "driverVersion",
    "imageKey",
    "currentVersion",
    "desiredVersion",
    "role",
    "errorCode",
    "statusReason",
    "deadlineAt",
    "updatedAt",
    "removedAt",
    "descriptor",
}


def test_list_get_deployment_and_rollout(invoke, runtime_api) -> None:
    data = f.installed(invoke)
    iid, did, rid = data["installationId"], data["deploymentId"], data["rolloutId"]

    listed = invoke("GET", "/models/runtime", permissions="platform.models:read")
    assert listed["statusCode"] == 200
    (item,) = listed["body"]["data"]["items"]
    assert item["installationId"] == iid and item["status"] == "installing"

    got = invoke("GET", f"/models/runtime/{iid}", permissions="platform.models:read")
    body = got["body"]["data"]
    assert set(body) <= INSTALLATION_KEYS
    assert body["providerModelId"] == "moss-transcribe-diarize-0-9b"
    assert body["placement"]["members"][0]["locationId"] == "home"
    assert [v["version"] for v in body["versions"]] == ["1.0.0"]
    (dep,) = body["deployments"]
    assert dep["status"] == "waiting_for_artifacts" and dep["locationId"] == "home"
    assert dep["driverId"] == "sagemaker-async" and dep["driverVersion"] == "1.0.0"
    assert dep["imageKey"] == f.SM_IMAGE

    d = invoke("GET", f"/models/runtime/{iid}/deployments/{did}", permissions=PLATFORM_ADMIN)
    assert d["statusCode"] == 200 and d["body"]["data"]["deploymentId"] == did
    assert set(d["body"]["data"]) <= DEPLOYMENT_KEYS

    r = invoke("GET", f"/models/runtime/{iid}/rollouts/{rid}", permissions=PLATFORM_ADMIN)
    assert r["statusCode"] == 200
    rollout = r["body"]["data"]
    assert rollout["status"] == "running" and rollout["operation"] == "install"
    assert rollout["waves"][0]["members"] == ["home"] and rollout["planDeadline"] == "PT8H"


def test_removed_installations_are_listed_only_on_request(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    runtime_api.client.update_item(
        TableName=runtime_api.table_name,
        Key=_marshal({"PK": model_pk(iid), "SK": "MODEL"}),
        UpdateExpression="SET aggregate_status = :s",
        ExpressionAttributeValues=_marshal({":s": "removed"}),
    )
    assert (
        invoke("GET", "/models/runtime", permissions=PLATFORM_ADMIN)["body"]["data"]["items"] == []
    )
    shown = invoke(
        "GET", "/models/runtime", permissions=PLATFORM_ADMIN, query={"includeRemoved": "true"}
    )["body"]["data"]["items"]
    assert [i["installationId"] for i in shown] == [iid]


def test_unknown_ids_are_404(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    for path in (
        "/models/runtime/01JC0000000000000000000000",
        "/models/runtime/not-a-ulid",
        f"/models/runtime/{iid}/deployments/01JC0000000000000000000000",
        f"/models/runtime/{iid}/rollouts/01JC0000000000000000000000",
    ):
        resp = invoke("GET", path, permissions=PLATFORM_ADMIN)
        assert resp["statusCode"] == 404 and resp["body"]["error"]["code"] == "NOT_FOUND", path


def test_static_runtime_routes_are_not_taken_for_installations(invoke, runtime_api) -> None:
    assert invoke("GET", "/models/runtime/drivers", permissions=PLATFORM_ADMIN)["statusCode"] == 200
    assert (
        invoke("GET", "/models/runtime/locations", permissions=PLATFORM_ADMIN)["statusCode"] == 200
    )


def test_responses_never_leak_arns_roles_or_physical_names(invoke, runtime_api) -> None:
    data = f.installed(invoke)
    iid, did = data["installationId"], data["deploymentId"]
    secrets = {
        "physical_names": {"endpointName": "ml-dev-model-moss-abc", "role": "secret-role"},
        "driver_config": {"exec_role_arn": "arn:aws:iam::123456789012:role/ml-dev-modelctl-exec"},
        "registry_refs": [{"location_id": "home", "registry": "home", "keys": ["arn:aws:x"]}],
        "target_descriptor": {
            "deployment_id": did,
            "mode": "async",
            "version": "1.0.0",
            "invocation_timeout_seconds": 3600,
            "endpoint_name": "ml-dev-model-moss-abc",
            "function_alias_arn": "arn:aws:lambda:eu-west-1:123456789012:function:x:live",
            "io": {"input_bucket": "arn:aws:s3:::secret-io-bucket"},
            "gateway": {"role_arn": "arn:aws:iam::123456789012:role/gw"},
            "external_id": "ext-id-secret",
        },
        "external_id": "ext-id-secret-2",
        "bucket_policy": '{"Statement": []}',
    }
    item = runtime_api._get(model_pk(iid), f"DEPLOYMENT#{did}")
    item.update(secrets)
    runtime_api.client.put_item(TableName=runtime_api.table_name, Item=_marshal(item))
    for path in (
        "/models/runtime",
        f"/models/runtime/{iid}",
        f"/models/runtime/{iid}/deployments/{did}",
        f"/models/runtime/{iid}/rollouts/{data['rolloutId']}",
    ):
        resp = invoke("GET", path, permissions=PLATFORM_ADMIN)
        assert resp["statusCode"] == 200, resp
        raw = resp["raw"]
        for marker in (
            "arn:",
            "secret-role",
            "ext-id-secret",
            "secret-io-bucket",
            "Statement",
            "exec_role",
            "driverConfig",
            "physicalNames",
            "registryRefs",
        ):
            assert marker not in raw, f"{marker!r} leaked through {path}"
    d = invoke("GET", f"/models/runtime/{iid}/deployments/{did}", permissions=PLATFORM_ADMIN)
    assert d["body"]["data"]["descriptor"] == {
        "mode": "async",
        "version": "1.0.0",
        "invocationTimeoutSeconds": 3600,
        "endpointName": "ml-dev-model-moss-abc",
    }


def test_mutation_responses_carry_only_ids(invoke, runtime_api) -> None:
    resp = f.install(invoke)
    assert set(resp["body"]["data"]) == {"installationId", "deploymentId", "rolloutId"}
    assert "arn:" not in resp["raw"]


@pytest.mark.parametrize(
    "permissions",
    [TENANT_ADMIN, "*:read", "models:read", "platform.locations:read", ""],
    ids=["tenant-star-star", "star-read", "tenant-models-read", "locations-only", "none"],
)
def test_reads_need_platform_models_read(invoke, runtime_api, permissions) -> None:
    data = f.installed(invoke)
    iid = data["installationId"]
    for path in (
        "/models/runtime",
        f"/models/runtime/{iid}",
        f"/models/runtime/{iid}/deployments/{data['deploymentId']}",
        f"/models/runtime/{iid}/rollouts/{data['rolloutId']}",
    ):
        resp = invoke("GET", path, permissions=permissions)
        assert resp["statusCode"] == 403, (path, resp)
        assert iid not in resp["raw"]


def test_the_placement_summary_carries_waves_abort_and_constraints(invoke, runtime_api) -> None:
    """A client edits the policy it has: waves, abort thresholds, constraints."""
    iid = f.installed(invoke)["installationId"]
    body = invoke("GET", f"/models/runtime/{iid}", permissions="platform.models:read")["body"]
    placement = body["data"]["placement"]
    assert placement["waves"] == [{"name": "all", "members": "*", "deadline": "PT8H"}]
    assert placement["abort"] == {
        "maxFailedDeployments": 1,
        "maxErrorRatePct": 5.0,
        "window": "PT15M",
    }
    assert placement["constraints"] == {}
