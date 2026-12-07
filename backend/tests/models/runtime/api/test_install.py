"""``POST /models/runtime/install``."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from models.runtime.api import service
from models.runtime.api.requests import InstallBody
from models.runtime.errors import ErrorCode, SourceConflictError
from models.runtime.infra.runtime_table import RemovalOutcome, _marshal
from models.runtime.state.enums import (
    ArtifactSetStatus,
    DeploymentStatus,
    ImageBuildStatus,
    ModelStatus,
    RolloutOperation,
    RolloutStatus,
)
from models.runtime.state.identity import is_ulid, new_id
from models.runtime.workers.build_events import build_run_id

from .. import state_builders as b
from . import flows as f
from .conftest import PLATFORM_ADMIN, TENANT_ADMIN, USER_ID


def _error(resp: dict) -> tuple[int, str]:
    return resp["statusCode"], resp["body"].get("error", {}).get("code")


def test_install_writes_everything_in_one_transaction(invoke, runtime_api, worker, builds) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    resp = f.install(invoke, preview_id=preview_id)
    assert resp["statusCode"] == 202, resp
    data = resp["body"]["data"]
    iid, did, rid = data["installationId"], data["deploymentId"], data["rolloutId"]
    assert all(is_ulid(x) for x in (iid, did, rid))

    part = runtime_api.read_model(iid)
    model = part.model
    assert model.source_key == "package:moss-transcribe-diarize-0-9b#default"
    assert model.provider_model_id == "moss-transcribe-diarize-0-9b"
    assert model.aggregate_status == ModelStatus.INSTALLING and model.installed_by == USER_ID
    assert model.placement.members[0].location_id == "home"
    # The Model part the Models Service reads is written in the same transaction.
    desc = model.descriptor
    assert desc is not None
    assert desc["installation_id"] == iid and desc["provider_model_id"] == model.provider_model_id
    assert desc["desired_version"] == "1.0.0" and desc["capability"] == "transcribe"
    assert desc["catalog"]["modalities"] == {"in": ["audio"], "out": ["text"]}
    assert desc["catalog"]["speech"]["diarization"] == "native"
    assert desc["catalog"]["limits"] == {"max_input_duration_seconds": 21600}
    assert desc["catalog"]["billing"] == {"basis": "instance_hour"}
    assert desc["catalog"]["trust"] == "tested" and desc["catalog"]["locations"] == ["home"]
    assert desc["placement"] == {"strategy": "single", "min_ready": 1}
    (version,) = part.versions
    assert version.version == "1.0.0" and version.license == "Apache-2.0"
    assert version.source_commit == "704aa4a9c304e8520be88901e0d1960158ef5b15"
    (aset,) = part.artifact_sets
    assert aset.status == ArtifactSetStatus.QUEUED and aset.profile == "package"
    assert set(aset.images) == {f.SM_IMAGE}
    assert aset.images[f.SM_IMAGE].status == ImageBuildStatus.QUEUED
    (rollout,) = part.rollouts
    assert rollout.rollout_id == rid and rollout.status == RolloutStatus.RUNNING
    assert rollout.operation == RolloutOperation.INSTALL and rollout.preview_id == preview_id
    assert rollout.deadline_at == b.NOW + timedelta(hours=8)
    (d,) = part.deployments
    assert d.deployment_id == did and d.status == DeploymentStatus.WAITING_FOR_ARTIFACTS
    assert d.location_id == "home" and d.driver_id == "sagemaker-async"
    assert d.driver_version == "1.0.0" and d.image_key == f.SM_IMAGE
    assert d.driver_config["instance_types"] == ["ml.g5.xlarge", "ml.g6.xlarge"]
    assert d.created_by_rollout_id == rid and d.deadline_at is not None
    assert runtime_api.get_source(model.source_key).installation_id == iid
    assert (
        runtime_api.get_deploy_key(iid, "home", "package", "sagemaker-async").deployment_id == did
    )
    preview = runtime_api.get_preview(preview_id)
    assert preview.status.value == "consumed" and preview.consumed_by == "idem-install-1"
    assert runtime_api.get_request("idem-install-1", "install").result["installation_id"] == iid

    # Install hands off to modelctl-build (task 1.1a), never to the worker directly: the
    # Deployment stays waiting_for_artifacts until the build's finalizer hands it on.
    assert worker.commands == []
    assert builds.started == [
        {
            "installationId": iid,
            "version": "1.0.0",
            "profile": "package",
            "imageKeys": [f.SM_IMAGE],
            "runId": build_run_id("install", iid, "1.0.0", "package", "idem-install-1"),
            "deploymentIds": [did],
            "operation": "install",
        }
    ]


def test_install_is_audited(invoke, runtime_api, audit) -> None:
    data = f.installed(invoke)
    (event,) = audit.of("ModelInstallRequested")
    assert event["actor_id"] == USER_ID and event["actor_type"] == "user"
    assert event["location_id"] == "home"
    assert event["driver_id"] == "sagemaker-async" and event["driver_version"] == "1.0.0"
    assert event["installation_id"] == data["installationId"]
    assert event["deployment_id"] == data["deploymentId"]


def test_exact_replay_returns_the_stored_result(invoke, runtime_api, builds, audit) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    first = f.install(invoke, preview_id=preview_id)
    again = f.install(invoke, preview_id=preview_id)
    assert first["statusCode"] == again["statusCode"] == 202
    assert first["body"]["data"] == again["body"]["data"]
    assert len(runtime_api.list_installation_ids()) == 1
    assert len(audit.of("ModelInstallRequested")) == 1  # a replay changes nothing
    # the replay re-starts the SAME execution (same run ID: Step Functions treats it as
    # the existing one), so a lost hand-off is recovered and nothing runs twice
    assert len(builds.started) == 2 and builds.started[0] == builds.started[1]


def test_key_reuse_with_another_payload_is_409(invoke, runtime_api) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    assert f.install(invoke, preview_id=preview_id)["statusCode"] == 202
    other = f.install(invoke, preview_id=preview_id, acknowledgeBudgetBreach=True)
    assert _error(other) == (409, "IDEMPOTENCY_KEY_REUSED")


def test_install_requires_an_idempotency_key(invoke, runtime_api) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    for headerless in (None, "", "   "):
        resp = invoke(
            "POST",
            f.INSTALL,
            permissions=PLATFORM_ADMIN,
            key=headerless,
            body={"previewId": preview_id, "source": f.source()},
        )
        assert _error(resp) == (400, "VALIDATION_ERROR"), resp
    long_key = invoke(
        "POST",
        f.INSTALL,
        permissions=PLATFORM_ADMIN,
        key="k" * 129,
        body={"previewId": preview_id, "source": f.source()},
    )
    assert _error(long_key) == (400, "VALIDATION_ERROR")
    assert runtime_api.list_installation_ids() == []


def test_install_without_a_preview_is_refused(invoke, runtime_api) -> None:
    resp = invoke(
        "POST", f.INSTALL, permissions=PLATFORM_ADMIN, key="k1", body={"source": f.source()}
    )
    assert _error(resp) == (400, "VALIDATION_ERROR")
    assert "previewId" in resp["body"]["error"]["message"]
    assert runtime_api.list_installation_ids() == []


def test_expired_preview_while_retained_is_410(invoke, runtime_api, clock) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    clock.advance(timedelta(hours=1))
    assert _error(f.install(invoke, preview_id=preview_id)) == (410, "PREVIEW_EXPIRED")


def test_expired_preview_after_ttl_deletion_is_410_by_ulid_age(invoke, runtime_api, clock) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    runtime_api.client.delete_item(
        TableName=runtime_api.table_name,
        Key=_marshal({"PK": f"PREVIEW#{preview_id}", "SK": "PREVIEW"}),
    )
    clock.advance(timedelta(days=7, hours=1, seconds=1))
    assert _error(f.install(invoke, preview_id=preview_id)) == (410, "PREVIEW_EXPIRED")


@pytest.mark.parametrize("kind", ["malformed", "never-issued"])
def test_unknown_preview_is_404(invoke, runtime_api, clock, kind) -> None:
    preview_id = "not-a-preview" if kind == "malformed" else new_id(at=clock.now)
    assert _error(f.install(invoke, preview_id=preview_id)) == (404, "PREVIEW_NOT_FOUND")


def test_location_record_change_makes_the_preview_stale(invoke, runtime_api) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    runtime_api.put_location(b.home(network_profile="other"), expected_record_version=1)
    assert _error(f.install(invoke, preview_id=preview_id)) == (409, "PREVIEW_STALE")
    assert runtime_api.list_installation_ids() == []


def test_location_change_inside_the_transaction_window_is_stale(
    invoke, runtime_api, monkeypatch
) -> None:
    """The record version is re-checked in the transaction, not only before it."""
    preview_id = f.create_preview(invoke)["previewId"]
    real_install = runtime_api.install

    def racing(request):  # noqa: ANN001, ANN202
        f.bump(runtime_api, "LOCATION#home", "LOCATION")
        return real_install(request)

    monkeypatch.setattr(runtime_api, "install", racing)
    assert _error(f.install(invoke, preview_id=preview_id)) == (409, "PREVIEW_STALE")


def test_preview_for_another_operation_is_mismatch(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]
    f.ready(runtime_api, iid)
    upgrade_preview = f.upgrade_preview(invoke, iid)["previewId"]
    resp = f.install(invoke, "idem-install-2", preview_id=upgrade_preview)
    assert _error(resp) == (409, "PREVIEW_MISMATCH")


def test_preview_for_another_source_is_mismatch(invoke, runtime_api) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    resp = f.install(invoke, preview_id=preview_id, source=f.source("1.1.0"))
    assert _error(resp) == (409, "PREVIEW_MISMATCH")


def test_consumed_preview_under_another_key_is_409(invoke, runtime_api) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    first = f.install(invoke, "idem-a", preview_id=preview_id)
    assert first["statusCode"] == 202
    assert _error(f.install(invoke, "idem-b", preview_id=preview_id)) == (409, "PREVIEW_CONSUMED")
    # ...while the consuming call's exact replay still returns its stored result
    again = f.install(invoke, "idem-a", preview_id=preview_id)
    assert again["statusCode"] == 202 and again["body"]["data"] == first["body"]["data"]


def test_refused_preview_returns_its_recorded_refusal(invoke, runtime_api) -> None:
    placement = {"members": [f.member()], "rollout": {"planDeadline": "PT25H"}}
    preview_id = f.create_preview(invoke, f.install_preview_body(placement=placement))["previewId"]
    assert _error(f.install(invoke, preview_id=preview_id)) == (422, "ROLLOUT_DEADLINE_INVALID")


def test_an_existing_source_returns_its_installation(invoke, runtime_api) -> None:
    iid = f.installed(invoke, "idem-a")["installationId"]
    resp = f.install(invoke, "idem-b")
    assert _error(resp) == (409, "SOURCE_CONFLICT")
    assert resp["body"]["error"]["details"] == {"installationId": iid}


def test_concurrent_duplicate_source_installs_create_one_installation(
    invoke, runtime_api, clock, builds, audit
) -> None:
    """Two confirmations of two previews of one sourceKey race; one installation wins."""
    previews = [f.create_preview(invoke)["previewId"] for _ in range(2)]
    rt = service.runtime()
    barrier = threading.Barrier(2)
    real_install = runtime_api.install
    outcomes: dict[int, object] = {}

    def gated(request):  # noqa: ANN001, ANN202
        barrier.wait(timeout=10)  # both have passed every pre-check before either commits
        return real_install(request)

    runtime_api.install = gated  # type: ignore[method-assign]

    def run(i: int) -> None:
        body = InstallBody.model_validate({"previewId": previews[i], "source": f.source()})
        try:
            outcomes[i] = service.install(rt, body, f"idem-race-{i}", actor=USER_ID)
        except Exception as exc:  # noqa: BLE001 — recorded and asserted below
            outcomes[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    del runtime_api.install

    results = [o for o in outcomes.values() if not isinstance(o, Exception)]
    errors = [o for o in outcomes.values() if isinstance(o, Exception)]
    assert len(results) == 1 and len(errors) == 1, outcomes
    (winner,) = results
    (loser,) = errors
    assert isinstance(loser, SourceConflictError) and loser.code == ErrorCode.SOURCE_CONFLICT
    assert loser.existing_installation_id == winner.installation_id
    assert runtime_api.list_installation_ids() == [winner.installation_id]
    assert len(builds.started) == 1


def _drive_uninstall_to_removed(table, iid: str) -> None:  # noqa: ANN001
    """What deploy_model does after ``DELETE``: remove the Deployment, Versions, Model."""
    now = b.NOW
    for d in table.read_model(iid).deployments:
        table.transition_deployment(
            iid,
            d.deployment_id,
            expected=(d.status,),
            to=DeploymentStatus.FAILED,
            now=now,
            error_code="PROVISION_FAILED",
        )
        table.finalize_removal(iid, d.deployment_id, outcome=RemovalOutcome.VERIFIED, now=now)
    f.close_rollouts(table, iid, RolloutStatus.ABORTED)
    for v in table.read_model(iid).versions:
        if v.status.value == "available":
            table.begin_delete_version(iid, v.version, now=now)
        table.mark_version_removed(iid, v.version, now=now)
    table.finalize_uninstall(iid, now=now)


def test_uninstall_then_reinstall_releases_and_reacquires_the_source(invoke, runtime_api) -> None:
    first = f.installed(invoke, "idem-a")["installationId"]
    resp = invoke("DELETE", f"/models/runtime/{first}", permissions=PLATFORM_ADMIN, key="idem-u")
    assert resp["statusCode"] == 202, resp
    _drive_uninstall_to_removed(runtime_api, first)
    source_key = "package:moss-transcribe-diarize-0-9b#default"
    assert runtime_api.get_source(source_key) is None  # released by the final transaction

    second = f.installed(invoke, "idem-b")["installationId"]
    assert second != first and is_ulid(second)
    assert runtime_api.get_source(source_key).installation_id == second
    assert runtime_api.get_model(first).aggregate_status == ModelStatus.REMOVED
    listed = invoke("GET", "/models/runtime", permissions=PLATFORM_ADMIN)["body"]["data"]["items"]
    assert [i["installationId"] for i in listed] == [second]


def test_a_failed_hand_off_is_503_and_the_replay_recovers_it(invoke, runtime_api, builds) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    builds.fail = True
    assert _error(f.install(invoke, preview_id=preview_id)) == (503, "WORKER_UNAVAILABLE")
    assert len(runtime_api.list_installation_ids()) == 1  # the transaction committed
    builds.fail = False
    again = f.install(invoke, preview_id=preview_id)
    assert again["statusCode"] == 202
    assert [b["operation"] for b in builds.started] == ["install"]


@pytest.mark.parametrize("permissions", [TENANT_ADMIN, "platform.models:read", "models:*", ""])
def test_install_needs_platform_models_manage(invoke, runtime_api, permissions) -> None:
    preview_id = f.create_preview(invoke)["previewId"]
    resp = invoke(
        "POST",
        f.INSTALL,
        permissions=permissions,
        key="k",
        body={"previewId": preview_id, "source": f.source()},
    )
    assert resp["statusCode"] == 403
    assert runtime_api.list_installation_ids() == []
