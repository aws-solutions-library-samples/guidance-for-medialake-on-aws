"""``POST /models/runtime/{installationId}/upgrade``."""

from __future__ import annotations

from datetime import timedelta

from models.runtime.infra.runtime_table import _marshal, to_item
from models.runtime.state.enums import RolloutOperation, RolloutStatus, VersionStatus
from models.runtime.workers.build_events import build_run_id

from .. import state_builders as b
from . import flows as f
from .conftest import PLATFORM_ADMIN, USER_ID, V2


def _error(resp: dict) -> tuple[int, str]:
    return resp["statusCode"], resp["body"].get("error", {}).get("code")


def _ready_installation(invoke, table) -> str:  # noqa: ANN001
    iid = f.installed(invoke)["installationId"]
    f.ready(table, iid)
    return iid


def test_upgrade_writes_version_artifacts_and_rollout(
    invoke, runtime_api, worker, builds, audit
) -> None:
    iid = _ready_installation(invoke, runtime_api)
    before = runtime_api.get_model(iid)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    resp = f.upgrade(invoke, iid, preview_id)
    assert resp["statusCode"] == 202, resp
    data = resp["body"]["data"]
    assert data["installationId"] == iid and data["targetVersion"] == V2

    part = runtime_api.read_model(iid)
    assert {v.version: v.status for v in part.versions} == {
        "1.0.0": VersionStatus.AVAILABLE,
        V2: VersionStatus.AVAILABLE,
    }
    assert {(a.version, a.profile) for a in part.artifact_sets} == {
        ("1.0.0", "package"),
        (V2, "package"),
    }
    (rollout,) = [r for r in part.rollouts if r.is_open]
    assert rollout.rollout_id == data["rolloutId"]
    assert rollout.operation == RolloutOperation.UPGRADE and rollout.status == RolloutStatus.RUNNING
    assert (rollout.from_version, rollout.to_version) == ("1.0.0", V2)
    assert rollout.preview_id == preview_id
    # the token rotated; the stable provider model ID did not move
    after = part.model
    assert after.version_token != before.version_token
    assert after.provider_model_id == before.provider_model_id == "moss-transcribe-diarize-0-9b"
    assert after.installation_id == iid and after.source_key == before.source_key
    assert runtime_api.get_preview(preview_id).consumed_by == "idem-upgrade-1"

    # The upgrade starts modelctl-build for the target ArtifactSet (task 1.1a); the
    # finalizer, not the API, sends ``upgrade`` to deploy_model once it is ready.
    assert worker.commands == []
    (did,) = [d.deployment_id for d in part.deployments]
    assert builds.started[-1] == {
        "installationId": iid,
        "version": V2,
        "profile": "package",
        "imageKeys": [part.deployments[0].image_key],
        "runId": build_run_id("upgrade", iid, V2, "package", "idem-upgrade-1"),
        "deploymentIds": [did],
        "operation": "upgrade",
    }
    (event,) = audit.of("ModelUpgradeRequested")
    assert event["actor_id"] == USER_ID and event["location_id"] == "home"
    assert event["driver_id"] == "sagemaker-async" and event["driver_version"] == "1.0.0"
    assert event["deployment_id"] == part.deployments[0].deployment_id
    assert (event["from_version"], event["to_version"]) == ("1.0.0", V2)


def test_get_reports_the_stable_provider_model_id_after_upgrade(invoke, runtime_api) -> None:
    iid = _ready_installation(invoke, runtime_api)
    f.upgrade(invoke, iid, f.upgrade_preview(invoke, iid)["previewId"])
    body = invoke("GET", f"/models/runtime/{iid}", permissions=PLATFORM_ADMIN)["body"]["data"]
    assert body["providerModelId"] == "moss-transcribe-diarize-0-9b"
    assert [v["version"] for v in body["versions"]] == ["1.0.0", V2]


def test_exact_replay_and_payload_mismatch(invoke, runtime_api, builds, audit) -> None:
    iid = _ready_installation(invoke, runtime_api)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    first = f.upgrade(invoke, iid, preview_id)
    again = f.upgrade(invoke, iid, preview_id)
    assert first["statusCode"] == again["statusCode"] == 202
    assert first["body"]["data"] == again["body"]["data"]
    assert len(audit.of("ModelUpgradeRequested")) == 1
    assert len([r for r in runtime_api.read_model(iid).rollouts if r.is_open]) == 1
    upgrades = [b for b in builds.started if b["operation"] == "upgrade"]
    assert len(upgrades) == 2 and upgrades[0] == upgrades[1]  # same execution name
    other = f.upgrade(invoke, iid, preview_id, version="1.0.0")
    assert _error(other) == (409, "IDEMPOTENCY_KEY_REUSED")


def test_upgrade_needs_an_idempotency_key_and_a_preview(invoke, runtime_api) -> None:
    iid = _ready_installation(invoke, runtime_api)
    path = f"/models/runtime/{iid}/upgrade"
    no_key = invoke("POST", path, permissions=PLATFORM_ADMIN, body={"targetVersion": V2})
    assert _error(no_key) == (400, "VALIDATION_ERROR")
    no_preview = invoke(
        "POST", path, permissions=PLATFORM_ADMIN, key="k", body={"targetVersion": V2}
    )
    assert _error(no_preview) == (400, "VALIDATION_ERROR")
    assert "previewId" in no_preview["body"]["error"]["message"]


def test_upgrade_while_the_rollout_is_open_is_refused_then_accepted(invoke, runtime_api) -> None:
    iid = f.installed(invoke)["installationId"]  # its install Rollout is still running
    refused = f.upgrade_preview(invoke, iid)
    assert refused["refusal"]["code"] == "ROLLOUT_IN_PROGRESS"
    assert _error(f.upgrade(invoke, iid, refused["previewId"])) == (409, "ROLLOUT_IN_PROGRESS")
    f.ready(runtime_api, iid)  # the Rollout closes `completed`
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    assert f.upgrade(invoke, iid, preview_id, key="idem-upgrade-2")["statusCode"] == 202


def test_a_rolled_back_upgrade_does_not_block_a_later_one(invoke, runtime_api) -> None:
    iid = _ready_installation(invoke, runtime_api)
    f.upgrade(invoke, iid, f.upgrade_preview(invoke, iid)["previewId"])
    f.close_rollouts(runtime_api, iid, RolloutStatus.ROLLED_BACK)
    again = f.upgrade(invoke, iid, f.upgrade_preview(invoke, iid)["previewId"], key="idem-2")
    assert again["statusCode"] == 202, again  # the abandoned Version is reused
    versions = runtime_api.read_model(iid).versions
    assert sorted(v.version for v in versions) == ["1.0.0", V2]


def test_version_token_change_makes_the_preview_stale(invoke, runtime_api) -> None:
    iid = _ready_installation(invoke, runtime_api)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    f.rotate_token(runtime_api, iid)
    assert _error(f.upgrade(invoke, iid, preview_id)) == (409, "PREVIEW_STALE")


def test_version_record_change_makes_the_preview_stale(invoke, runtime_api) -> None:
    iid = _ready_installation(invoke, runtime_api)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    f.bump(runtime_api, f"MODEL#{iid}", "VERSION#1.0.0")
    assert _error(f.upgrade(invoke, iid, preview_id)) == (409, "PREVIEW_STALE")


def test_location_record_change_makes_the_preview_stale(invoke, runtime_api) -> None:
    iid = _ready_installation(invoke, runtime_api)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    runtime_api.put_location(b.home(network_profile="other"), expected_record_version=1)
    assert _error(f.upgrade(invoke, iid, preview_id)) == (409, "PREVIEW_STALE")


def test_token_change_inside_the_transaction_window_is_stale(
    invoke, runtime_api, monkeypatch
) -> None:
    iid = _ready_installation(invoke, runtime_api)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    real = runtime_api.begin_upgrade

    def racing(request):  # noqa: ANN001, ANN202
        f.rotate_token(runtime_api, iid)
        return real(request)

    monkeypatch.setattr(runtime_api, "begin_upgrade", racing)
    assert _error(f.upgrade(invoke, iid, preview_id)) == (409, "PREVIEW_STALE")
    assert not [r for r in runtime_api.read_model(iid).rollouts if r.is_open]


def test_preview_for_another_model_or_operation_is_mismatch(invoke, runtime_api) -> None:
    iid = _ready_installation(invoke, runtime_api)
    install_preview = f.create_preview(invoke)["previewId"]
    assert _error(f.upgrade(invoke, iid, install_preview)) == (409, "PREVIEW_MISMATCH")
    other = b.model(model_id="another-model")
    runtime_api.client.put_item(TableName=runtime_api.table_name, Item=_marshal(to_item(other)))
    upgrade_preview = f.upgrade_preview(invoke, iid)["previewId"]
    resp = f.upgrade(invoke, other.installation_id, upgrade_preview, key="idem-other")
    assert _error(resp) == (409, "PREVIEW_MISMATCH")


def test_preview_for_another_target_version_is_mismatch(invoke, runtime_api, package_root) -> None:
    iid = _ready_installation(invoke, runtime_api)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    resp = f.upgrade(invoke, iid, preview_id, version="2.0.0")
    assert _error(resp) == (409, "PREVIEW_MISMATCH")


def test_consumed_upgrade_preview_under_another_key_is_409(invoke, runtime_api) -> None:
    iid = _ready_installation(invoke, runtime_api)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    assert f.upgrade(invoke, iid, preview_id)["statusCode"] == 202
    f.close_rollouts(runtime_api, iid, RolloutStatus.ROLLED_BACK)
    resp = f.upgrade(invoke, iid, preview_id, key="idem-upgrade-other")
    assert _error(resp) == (409, "PREVIEW_CONSUMED")


def test_expired_upgrade_preview_is_410(invoke, runtime_api, clock) -> None:
    iid = _ready_installation(invoke, runtime_api)
    preview_id = f.upgrade_preview(invoke, iid)["previewId"]
    clock.advance(timedelta(hours=1, seconds=1))
    assert _error(f.upgrade(invoke, iid, preview_id)) == (410, "PREVIEW_EXPIRED")


def test_unknown_installation_is_404(invoke, runtime_api) -> None:
    resp = f.upgrade(invoke, "01JC0000000000000000000000", "01JC0000000000000000000001")
    assert _error(resp) == (404, "NOT_FOUND")
    assert _error(f.upgrade(invoke, "not-an-id", "x")) == (404, "NOT_FOUND")
