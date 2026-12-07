"""Delete-version, uninstall and retry, and the Idempotency-Key contract of every mutation."""

from __future__ import annotations

from typing import Any

import pytest

from models.runtime.state.enums import (
    ArtifactSetStatus,
    DeploymentStatus,
    ImageBuildStatus,
    ModelStatus,
    RolloutStatus,
    VersionStatus,
)
from models.runtime.workers.build_events import build_run_id

from . import flows as f
from .conftest import PLATFORM_ADMIN, TENANT_ADMIN, USER_ID, V2


def _error(resp: dict) -> tuple[int, str]:
    return resp["statusCode"], resp["body"].get("error", {}).get("code")


def _with_upgrade_target(invoke, table) -> str:  # noqa: ANN001
    """An installation at 1.0.0 that also holds an abandoned 1.1.0 (rolled back)."""
    iid = f.installed(invoke)["installationId"]
    f.ready(table, iid)
    assert f.upgrade(invoke, iid, f.upgrade_preview(invoke, iid)["previewId"])["statusCode"] == 202
    return iid


# -- delete-version ------------------------------------------------------------------


def test_delete_version_in_use_is_409(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    f.ready(runtime_api, iid)
    resp = invoke(
        "DELETE", f"/models/runtime/{iid}/versions/1.0.0", permissions=PLATFORM_ADMIN, key="d1"
    )
    assert _error(resp) == (409, "VERSION_IN_USE")


def test_delete_version_of_an_open_rollout_target_is_409_then_accepted(
    invoke, runtime_api, worker, audit
) -> None:
    iid = _with_upgrade_target(invoke, runtime_api)
    path = f"/models/runtime/{iid}/versions/{V2}"
    assert _error(invoke("DELETE", path, permissions=PLATFORM_ADMIN, key="d1")) == (
        409,
        "VERSION_IN_USE",
    )
    f.close_rollouts(runtime_api, iid, RolloutStatus.ROLLED_BACK)
    resp = invoke("DELETE", path, permissions=PLATFORM_ADMIN, key="d2")
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"] == {"installationId": iid, "version": V2, "status": "removing"}
    v2 = next(v for v in runtime_api.read_model(iid).versions if v.version == V2)
    assert v2.status == VersionStatus.REMOVING
    assert worker.commands[-1] == {
        "action": "delete_version",
        "installationId": iid,
        "toVersion": V2,
        "idempotencyKey": "d2",
    }
    (event,) = audit.of("ModelVersionDeleteRequested")
    assert event["actor_id"] == USER_ID and event["version"] == V2
    assert event["location_id"] == "home" and event["driver_id"] == "sagemaker-async"
    assert event["driver_version"] == "1.0.0" and event["deployment_id"]


def test_delete_unknown_version_is_404(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    resp = invoke(
        "DELETE", f"/models/runtime/{iid}/versions/9.9.9", permissions=PLATFORM_ADMIN, key="d1"
    )
    assert _error(resp) == (404, "NOT_FOUND")


# -- uninstall -------------------------------------------------------------------------


def test_uninstall_sets_removing_and_hands_off(invoke, runtime_api, worker, audit) -> None:
    data = f.installed(invoke)
    iid = data["installationId"]
    resp = invoke("DELETE", f"/models/runtime/{iid}", permissions=PLATFORM_ADMIN, key="u1")
    assert resp["statusCode"] == 202
    assert resp["body"]["data"] == {"installationId": iid, "status": "removing"}
    assert runtime_api.get_model(iid).aggregate_status == ModelStatus.REMOVING
    assert worker.commands[-1] == {
        "action": "uninstall",
        "installationId": iid,
        "idempotencyKey": "u1",
    }
    (event,) = audit.of("ModelUninstallRequested")
    assert event["deployment_id"] == data["deploymentId"] and event["actor_id"] == USER_ID
    assert event["driver_id"] == "sagemaker-async" and event["location_id"] == "home"


def test_uninstall_is_allowed_while_rollback_failed(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    f.close_rollouts(runtime_api, iid, RolloutStatus.ROLLBACK_FAILED)  # open, blocks the rest
    resp = invoke("DELETE", f"/models/runtime/{iid}", permissions=PLATFORM_ADMIN, key="u1")
    assert resp["statusCode"] == 202


def test_a_second_uninstall_key_while_removing_is_accepted(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    for key in ("u1", "u2"):
        resp = invoke("DELETE", f"/models/runtime/{iid}", permissions=PLATFORM_ADMIN, key=key)
        assert resp["statusCode"] == 202, resp


# -- retry -----------------------------------------------------------------------------


def test_retry_hands_failed_deployments_to_the_worker(invoke, runtime_api, worker, audit) -> None:
    data = f.installed(invoke)
    iid = data["installationId"]
    f.fail_deployments(runtime_api, iid)
    f.close_rollouts(runtime_api, iid, RolloutStatus.ABORTED)
    resp = invoke(
        "POST", f"/models/runtime/{iid}/retry", permissions=PLATFORM_ADMIN, key="r1", body={}
    )
    assert resp["statusCode"] == 202, resp
    assert resp["body"]["data"] == {"installationId": iid, "deploymentIds": [data["deploymentId"]]}
    assert worker.commands[-1] == {"action": "retry", "installationId": iid, "idempotencyKey": "r1"}
    (event,) = audit.of("ModelRetryRequested")
    assert event["deployment_id"] == data["deploymentId"] and event["from_status"] == "failed"
    assert event["driver_version"] == "1.0.0" and event["error_code"] == "PROVISION_FAILED"


def test_retry_after_a_failed_build_runs_the_build_again(
    invoke, runtime_api, worker, builds
) -> None:
    """Found in a gate run: a Deployment failed by its ArtifactSet build cannot be fixed by the
    worker; retry re-queues the ArtifactSet and starts modelctl-build again."""
    data = f.installed(invoke)
    iid, did = data["installationId"], data["deploymentId"]
    (aset,) = runtime_api.read_model(iid).artifact_sets
    runtime_api.set_artifact_set_status(
        iid,
        aset.version,
        aset.profile,
        expected=(aset.status,),
        to=ArtifactSetStatus.FAILED,
        now=f.NOW,
        error_code="UPSTREAM_REFUSED",
        image_statuses=dict.fromkeys(aset.images, ImageBuildStatus.FAILED),
    )
    runtime_api.transition_deployment(
        iid,
        did,
        expected=(DeploymentStatus.WAITING_FOR_ARTIFACTS,),
        to=DeploymentStatus.FAILED,
        now=f.NOW,
        error_code="BUILD_FAILED",
    )
    f.close_rollouts(runtime_api, iid, RolloutStatus.ABORTED)
    started = len(builds.started)
    resp = invoke(
        "POST", f"/models/runtime/{iid}/retry", permissions=PLATFORM_ADMIN, key="r-build", body={}
    )
    assert resp["statusCode"] == 202, resp
    part = runtime_api.read_model(iid)
    (aset,) = part.artifact_sets
    assert aset.status == ArtifactSetStatus.QUEUED
    assert {i.status for i in aset.images.values()} == {ImageBuildStatus.QUEUED}
    (d,) = part.deployments
    assert d.status == DeploymentStatus.WAITING_FOR_ARTIFACTS and d.deadline_at is not None
    (request,) = builds.started[started:]
    assert request["deploymentIds"] == [did] and request["operation"] == "install"
    assert request["runId"] == build_run_id("install", iid, aset.version, aset.profile, "r-build")
    # The build hands the Deployment on; the worker is not asked to retry it.
    assert not [c for c in worker.commands if c.get("action") == "retry"]
    # An exact replay starts nothing new and changes nothing.
    again = invoke(
        "POST", f"/models/runtime/{iid}/retry", permissions=PLATFORM_ADMIN, key="r-build", body={}
    )
    assert again["statusCode"] == 202 and again["body"]["data"] == resp["body"]["data"]
    # The replay re-sends the same run (a duplicate execution name is a no-op).
    assert all(r["runId"] == request["runId"] for r in builds.started[started:])


def test_retry_with_nothing_to_retry_is_409(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]  # waiting_for_artifacts is not retryable
    resp = invoke("POST", f"/models/runtime/{iid}/retry", permissions=PLATFORM_ADMIN, key="r1")
    assert _error(resp) == (409, "STATE_CONFLICT")


def test_retry_is_refused_while_rollback_failed(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    f.fail_deployments(runtime_api, iid)
    f.close_rollouts(runtime_api, iid, RolloutStatus.ROLLBACK_FAILED)
    resp = invoke("POST", f"/models/runtime/{iid}/retry", permissions=PLATFORM_ADMIN, key="r1")
    assert _error(resp) == (409, "ROLLOUT_IN_PROGRESS")


def test_retry_names_one_deployment(invoke, runtime_api, worker) -> None:
    data = f.installed(invoke)
    iid = data["installationId"]
    f.fail_deployments(runtime_api, iid)
    path = f"/models/runtime/{iid}/retry"
    missing = invoke(
        "POST",
        path,
        permissions=PLATFORM_ADMIN,
        key="r0",
        body={"deploymentId": "01JC00000000000000000000ZZ"},
    )
    assert _error(missing) == (404, "NOT_FOUND")
    resp = invoke(
        "POST",
        path,
        permissions=PLATFORM_ADMIN,
        key="r1",
        body={"deploymentId": data["deploymentId"]},
    )
    assert resp["statusCode"] == 202
    assert worker.commands[-1]["deploymentId"] == data["deploymentId"]


# -- the Idempotency-Key contract, for every mutation ------------------------------------


def _install_call(invoke, table):  # noqa: ANN001, ANN202
    preview_id = f.create_preview(invoke)["previewId"]

    def call(key: str | None, variant: int = 0) -> dict[str, Any]:
        return f.install(invoke, key, preview_id=preview_id, acknowledgeBudgetBreach=bool(variant))

    return call


def _upgrade_call(invoke, table):  # noqa: ANN001, ANN202
    iid = f.installed(invoke)["installationId"]
    f.ready(table, iid)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]

    def call(key: str | None, variant: int = 0) -> dict[str, Any]:
        return f.upgrade(invoke, iid, preview_id, key=key, version="1.0.0" if variant else V2)

    return call


def _delete_version_call(invoke, table):  # noqa: ANN001, ANN202
    iid = _with_upgrade_target(invoke, table)
    f.close_rollouts(table, iid, RolloutStatus.ROLLED_BACK)

    def call(key: str | None, variant: int = 0) -> dict[str, Any]:
        version = "1.0.0" if variant else V2
        return invoke(
            "DELETE",
            f"/models/runtime/{iid}/versions/{version}",
            permissions=PLATFORM_ADMIN,
            key=key,
        )

    return call


def _uninstall_call(invoke, table):  # noqa: ANN001, ANN202
    iid = f.installed(invoke)["installationId"]
    other = "01JC0000000000000000000000"

    def call(key: str | None, variant: int = 0) -> dict[str, Any]:
        target = other if variant else iid
        return invoke("DELETE", f"/models/runtime/{target}", permissions=PLATFORM_ADMIN, key=key)

    return call


def _retry_call(invoke, table):  # noqa: ANN001, ANN202
    data = f.installed(invoke)
    f.fail_deployments(table, data["installationId"])

    def call(key: str | None, variant: int = 0) -> dict[str, Any]:
        body = {"deploymentId": data["deploymentId"]} if variant else {}
        return invoke(
            "POST",
            f"/models/runtime/{data['installationId']}/retry",
            permissions=PLATFORM_ADMIN,
            key=key,
            body=body,
        )

    return call


MUTATIONS = {
    "install": _install_call,
    "upgrade": _upgrade_call,
    "delete-version": _delete_version_call,
    "uninstall": _uninstall_call,
    "retry": _retry_call,
}


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_exact_replay_returns_the_stored_result(
    invoke, runtime_api, worker, builds, audit, name
) -> None:
    call = MUTATIONS[name](invoke, runtime_api)
    events_before = len(audit.events)
    first = call("idem-replay")
    assert first["statusCode"] == 202, first
    events_after_first = len(audit.events)
    again = call("idem-replay")
    assert again["statusCode"] == 202, again
    assert again["body"]["data"] == first["body"]["data"]
    assert len(audit.events) == events_after_first > events_before  # the replay audits nothing
    # and re-sends the same hand-off: install and upgrade start the same modelctl-build
    # execution (task 1.1a), the others re-send the same deploy_model command
    sent = builds.started if name in ("install", "upgrade") else worker.commands
    assert sent[-1] == sent[-2]


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_key_reuse_with_another_payload_is_409(invoke, runtime_api, name) -> None:
    call = MUTATIONS[name](invoke, runtime_api)
    assert call("idem-reuse")["statusCode"] == 202
    assert _error(call("idem-reuse", variant=1)) == (409, "IDEMPOTENCY_KEY_REUSED")


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_a_key_is_never_reused_across_operations(invoke, runtime_api, name) -> None:
    call = MUTATIONS[name](invoke, runtime_api)
    assert call("idem-shared")["statusCode"] == 202
    iid = runtime_api.list_installation_ids()[0]
    other = (
        invoke(
            "POST", f"/models/runtime/{iid}/retry", permissions=PLATFORM_ADMIN, key="idem-shared"
        )
        if name != "retry"
        else invoke(
            "DELETE", f"/models/runtime/{iid}", permissions=PLATFORM_ADMIN, key="idem-shared"
        )
    )
    assert _error(other) == (409, "IDEMPOTENCY_KEY_REUSED")


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_every_mutation_requires_an_idempotency_key(invoke, runtime_api, worker, name) -> None:
    call = MUTATIONS[name](invoke, runtime_api)
    commands = len(worker.commands)
    for missing in (None, "", "   ", "k" * 129):
        assert _error(call(missing)) == (400, "VALIDATION_ERROR"), (name, missing)
    assert len(worker.commands) == commands  # nothing was handed off


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_tenant_star_star_is_refused_on_every_mutation(invoke, runtime_api, worker, name) -> None:
    """The in-handler re-assertion refuses a tenant ``*:*`` even on a mis-mapped route."""
    as_tenant = {"on": False}

    def switchable(method, path, **kw):  # noqa: ANN001, ANN003, ANN202
        if as_tenant["on"]:
            kw["permissions"] = TENANT_ADMIN
        return invoke(method, path, **kw)

    call = MUTATIONS[name](switchable, runtime_api)
    ids, commands = runtime_api.list_installation_ids(), len(worker.commands)
    as_tenant["on"] = True
    resp = call("idem-tenant")
    assert resp["statusCode"] == 403, resp
    assert runtime_api.list_installation_ids() == ids and len(worker.commands) == commands
    assert runtime_api.requests_for("idem-tenant") == []


def test_ids_that_are_not_ulids_are_404(invoke, runtime_api) -> None:
    for method, path in (
        ("DELETE", "/models/runtime/not-an-id"),
        ("DELETE", "/models/runtime/not-an-id/versions/1.0.0"),
        ("POST", "/models/runtime/not-an-id/retry"),
    ):
        assert _error(invoke(method, path, permissions=PLATFORM_ADMIN, key="k")) == (
            404,
            "NOT_FOUND",
        )


def test_status_values_round_trip(invoke, runtime_api) -> None:
    """A Deployment moved by the worker shows its status (no stale cache in the API)."""
    data = f.installed(invoke)
    iid, did = data["installationId"], data["deploymentId"]
    f.fail_deployments(runtime_api, iid)
    resp = invoke("GET", f"/models/runtime/{iid}/deployments/{did}", permissions=PLATFORM_ADMIN)
    assert resp["body"]["data"]["status"] == DeploymentStatus.FAILED.value
