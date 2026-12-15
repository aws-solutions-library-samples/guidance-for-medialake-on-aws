"""``deploy_model`` as a driver dispatcher: install, failure, retry, removal.

``fake-local`` (:class:`.support.ScriptedFakeDriver`) against the moto runtime table.
The SageMaker-specific paths (capacity classification, upgrade outcomes) are in
``test_deploy_model_sagemaker.py``; the reconcile job is in ``test_reconcile.py``.
"""

from __future__ import annotations

import ast
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from models.runtime.drivers.base import Observed
from models.runtime.errors import ErrorCode
from models.runtime.infra.runtime_table import _marshal, to_item
from models.runtime.state.entities import LocationDriver
from models.runtime.state.enums import (
    ArtifactSetStatus,
    DeploymentStatus,
    ImageBuildStatus,
    ModelStatus,
    RolloutStatus,
    VersionStatus,
)
from models.runtime.workers.deploy_model import handler as worker
from models.runtime.workers.deploy_model.dispatcher import capacity_backoff
from models.runtime.workers.deploy_model.events import (
    DeployCommand,
    EndpointStateChangeEvent,
    ReconcileEvent,
    parse_event,
)
from models.runtime.workers.deploy_model.ports import ACTOR_DEPLOY, EventBridgeAuditSink

from .. import state_builders as b
from ..paths import RUNTIME_SRC
from .support import World, install

DS = DeploymentStatus
RS = RolloutStatus

ENDPOINT_EVENT: dict[str, Any] = {
    "version": "0",
    "id": "e-1",
    "source": "aws.sagemaker",
    "detail-type": "SageMaker Endpoint State Change",
    "account": "123456789012",
    "region": "eu-west-1",
    "detail": {"EndpointName": "ml-dev-model-moss-01h", "EndpointStatus": "IN_SERVICE"},
}


def cmd(action: str, iid: str, **kw: Any) -> DeployCommand:
    return DeployCommand.model_validate({"action": action, "installationId": iid, **kw})


def endpoint_event(name: str, status: str = "IN_SERVICE") -> EndpointStateChangeEvent:
    event = {**ENDPOINT_EVENT, "detail": {"EndpointName": name, "EndpointStatus": status}}
    parsed = parse_event(event)
    assert isinstance(parsed, EndpointStateChangeEvent)
    return parsed


def ready(world: World) -> tuple[Any, Any, Any]:
    m, d, r = install(world)
    out = world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert out.status == "ok", out
    return m, world.deployment(d), r


# ---------------------------------------------------------------------------
# Event shapes
# ---------------------------------------------------------------------------


def test_the_three_event_shapes_parse() -> None:
    assert isinstance(parse_event(ENDPOINT_EVENT), EndpointStateChangeEvent)
    assert isinstance(parse_event({"action": "reconcile"}), ReconcileEvent)
    c = parse_event(
        {
            "action": "upgrade",
            "installationId": "01HX",
            "deploymentId": "01HY",
            "idempotencyKey": "k-1",
            "toVersion": "1.1.0",
        }
    )
    assert isinstance(c, DeployCommand)
    assert (c.action, c.installation_id, c.deployment_id, c.idempotency_key, c.to_version) == (
        "upgrade",
        "01HX",
        "01HY",
        "k-1",
        "1.1.0",
    )


@pytest.mark.parametrize(
    "event",
    [
        {**ENDPOINT_EVENT, "source": "aws.lambda"},
        {**ENDPOINT_EVENT, "detail-type": "SageMaker Model State Change"},
        {**ENDPOINT_EVENT, "detail": {"EndpointStatus": "FAILED"}},
        {"action": "install"},
        {"action": "install", "installationId": "01HX", "extra": "x"},
        {"action": "Install Now", "installationId": "01HX"},
        {"action": "explode", "installationId": "01HX"},
        {"action": "upgrade", "installationId": "01HX"},
        {"action": "delete_version", "installationId": "01HX"},
        {"action": "remove", "installationId": "01HX"},
        {"action": "reconcile", "installationId": "01HX"},
        {},
        [],
        "reconcile",
    ],
)
def test_unknown_or_malformed_events_are_refused(event: Any) -> None:
    with pytest.raises(ValueError):
        parse_event(event)


def test_the_handler_refuses_a_malformed_event_before_touching_anything() -> None:
    with pytest.raises(ValueError):
        worker.handler([], MagicMock())


def test_the_worker_imports_no_aws_sdk_and_calls_no_creation_api() -> None:
    for path in (RUNTIME_SRC / "workers" / "deploy_model").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        roots = {
            alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {
            (node.module or "").split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.level == 0
        }
        assert not roots & {"boto3", "botocore"}, path.name
        calls = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert not {c for c in calls if c.startswith(("create_", "put_metric_alarm"))}, path.name


def test_capacity_backoff_is_15_30_60_minutes_capped_at_6_hours() -> None:
    minutes = [capacity_backoff(i).total_seconds() / 60 for i in range(8)]
    assert minutes == [15, 30, 60, 120, 240, 360, 360, 360]


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------


def test_install_reaches_ready_with_the_descriptor_and_aggregate_status(world: World) -> None:
    m, d, r = install(world)
    out = world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert out.status == "ok" and out.deployments == {d.deployment_id: "ready"}

    got = world.deployment(d)
    assert got.status == DS.READY and got.deadline_at is None and got.error_code is None
    assert got.current_version == b.VERSION
    endpoint = got.physical_names["endpoint"]
    assert got.physical_names["endpointName"] == endpoint  # endpoint-index maps it
    assert got.target_descriptor is not None
    assert got.target_descriptor["endpoint_name"] == endpoint
    assert got.target_descriptor["driver_id"] == "fake-local"
    assert got.target_descriptor["location_id"] == "home"
    assert world.table.deployment_for_endpoint(endpoint)["deployment_id"] == d.deployment_id

    assert world.rollout(r).status == RS.COMPLETED
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.READY
    assert world.audit.transitions() == [("queued", "provisioning"), ("provisioning", "ready")]
    rollout_events = world.audit.of("ModelRolloutStatusChanged")
    assert [(e["from_status"], e["to_status"]) for e in rollout_events] == [
        ("running", "completed")
    ]
    # The Model lock is released.
    assert world.table.read_model(m.installation_id).lock is None


def test_every_audit_event_carries_the_required_fields(world: World) -> None:
    m, d, _ = ready(world)
    assert world.audit.events
    for detail_type, detail in world.audit.events:
        assert detail["actor_id"] == ACTOR_DEPLOY and detail["actor_type"] == "system"
        assert detail["location_id"] == "home"
        assert detail["installation_id"] == m.installation_id
        for key in (
            "driver_id",
            "driver_version",
            "deployment_id",
            "from_status",
            "to_status",
            "error_code",
        ):
            assert key in detail, (detail_type, key)
        assert detail["driver_id"] == "fake-local" and detail["driver_version"] == "1.0.0"
        assert detail["deployment_id"] == d.deployment_id


def test_the_eventbridge_audit_sink_writes_tenant_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[Any, ...]] = []

    def publish_detail(source, detail_type, detail, *, tenant_id, event_bus_name):  # noqa: ANN001
        sent.append((source, detail_type, dict(detail), tenant_id))
        return "event-1"

    import shared_utilities.events as events

    monkeypatch.setattr(events, "publish_detail", publish_detail)
    EventBridgeAuditSink().emit("ModelDeploymentStatusChanged", {"deployment_id": "d"})
    assert sent == [
        ("media-lake.models", "ModelDeploymentStatusChanged", {"deployment_id": "d"}, "PLATFORM")
    ]


def test_install_waits_for_artifacts_then_reconcile_provisions(world: World) -> None:
    m = b.model()
    building = b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY).model_copy(
        update={"status": ArtifactSetStatus.BUILDING}
    )
    building.images[b.FAKE_IMAGE_KEY].status = ImageBuildStatus.BUILDING
    m, d, r = install(world, model=m, artifact_sets=[building])
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    got = world.deployment(d)
    assert got.status == DS.WAITING_FOR_ARTIFACTS
    assert got.deadline_at == b.NOW + capacity_backoff(0)  # ArtifactSet deadline + 15 min
    assert world.driver.calls == []  # nothing was provisioned

    ready_set = b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY)
    world.table.client.put_item(TableName=world.table.table_name, Item=_marshal(to_item(ready_set)))
    world.clock.advance(minutes=16)
    world.reconciler.run()
    assert world.deployment(d).status == DS.READY
    assert world.rollout(r).status == RS.COMPLETED


def test_a_build_stuck_past_its_deadline_fails_instead_of_waiting_forever(world: World) -> None:
    """Found in a gate run: a build whose failure path crashed left its ArtifactSet ``building``
    with no live run. Each reconcile pass moved the Deployment's deadline out by the grace,
    so it would have waited forever. Past the ArtifactSet's own deadline plus the grace,
    both fail with ``DEADLINE_EXCEEDED``, and the failed ArtifactSet is what a retry
    re-queues."""
    m = b.model()
    building = b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY).model_copy(
        update={"status": ArtifactSetStatus.BUILDING, "deadline_at": b.NOW + timedelta(hours=2)}
    )
    building.images[b.FAKE_IMAGE_KEY].status = ImageBuildStatus.BUILDING
    m, d, _ = install(world, model=m, artifact_sets=[building])
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.deployment(d).status == DS.WAITING_FOR_ARTIFACTS

    world.clock.advance(hours=2, minutes=10)  # past the build deadline, within the grace
    world.reconciler.run()
    assert world.deployment(d).status == DS.WAITING_FOR_ARTIFACTS

    world.clock.advance(minutes=10)  # past the build deadline and the 15 min grace
    world.reconciler.run()
    got = world.deployment(d)
    assert got.status == DS.FAILED and got.error_code == ErrorCode.DEADLINE_EXCEEDED.value
    aset = world.table.get_artifact_set(m.installation_id, building.version, building.profile)
    assert aset is not None and aset.status == ArtifactSetStatus.FAILED
    assert aset.error_code == ErrorCode.DEADLINE_EXCEEDED.value
    assert world.driver.calls == []


def test_an_image_contract_the_driver_does_not_declare_fails_the_install(world: World) -> None:
    m = b.model()
    key = "other-contract-v1#amd64"
    m, d, r = install(
        world, model=m, artifact_sets=[b.artifact_set(m.installation_id, key)], image_key=key
    )
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    got = world.deployment(d)
    assert got.status == DS.FAILED and got.error_code == ErrorCode.IMAGE_CONTRACT_MISMATCH.value
    assert world.driver.calls == []
    assert world.rollout(r).status == RS.ABORTED


def test_a_driver_the_location_does_not_enable_is_refused(world: World) -> None:
    world.table.put_location(
        b.home(drivers=[LocationDriver(id=b.SM_DRIVER, version_range=">=1 <2")]),
        expected_record_version=1,
    )
    m, d, r = install(world)
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    got = world.deployment(d)
    assert got.status == DS.FAILED and got.error_code == ErrorCode.DRIVER_NOT_ACCEPTED.value
    assert world.rollout(r).status == RS.ABORTED


def test_another_failure_sets_failed_with_the_driver_reason_and_aborts_the_rollout(
    world: World,
) -> None:
    m, d, r = install(world)
    world.driver.observe_override[d.deployment_id] = Observed(
        phase="failed", reason="failed: the container health check failed"
    )
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    got = world.deployment(d)
    assert got.status == DS.FAILED and got.error_code == ErrorCode.PROVISION_FAILED.value
    assert "health check" in (got.status_reason or "")
    rollout = world.rollout(r)
    assert rollout.status == RS.ABORTED and rollout.error_code == ErrorCode.PROVISION_FAILED.value
    # Failed for retry: the slot is kept.
    assert world.table.get_deploy_key(m.installation_id, "home", b.PROFILE, "fake-local")


def test_retry_deletes_the_failed_endpoint_then_provisions_again(world: World) -> None:
    m, d, _ = install(world)
    world.driver.observe_override[d.deployment_id] = Observed(phase="failed", reason="boom")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.deployment(d).status == DS.FAILED
    world.driver.observe_override.clear()
    world.driver.calls.clear()

    out = world.dispatcher.handle_command(cmd("retry", m.installation_id))
    assert out.deployments == {d.deployment_id: "ready"}
    assert world.driver.calls == [("delete", d.deployment_id), ("provision", d.deployment_id)]
    # The first Rollout closed aborted; the retry ran under a new one, now completed.
    rollouts = world.table.read_model(m.installation_id).rollouts
    assert sorted(r.status for r in rollouts) == [RS.ABORTED, RS.COMPLETED]


def test_a_retry_that_waits_for_artifacts_still_joins_its_rollout(world: World) -> None:
    """Found live in a gate run: a location member failed on its replica, the retry
    restarted the replica and waited for it, and the Deployment kept its first, closed
    Rollout. The retry's Rollout then had no member in its wave and never completed."""
    m, d, _ = install(world)
    world.driver.observe_override[d.deployment_id] = Observed(phase="failed", reason="boom")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.deployment(d).status == DS.FAILED
    world.driver.observe_override.clear()
    # The artifacts are being made again (a restarted replica, say) when the retry runs.
    building = b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY).model_copy(
        update={"status": ArtifactSetStatus.BUILDING}
    )
    building.images[b.FAKE_IMAGE_KEY].status = ImageBuildStatus.BUILDING
    world.table.client.put_item(TableName=world.table.table_name, Item=_marshal(to_item(building)))

    world.dispatcher.handle_command(cmd("retry", m.installation_id))
    got = world.deployment(d)
    assert got.status == DS.WAITING_FOR_ARTIFACTS
    retry_rollout = next(r for r in world.table.read_model(m.installation_id).rollouts if r.is_open)
    assert got.created_by_rollout_id == retry_rollout.rollout_id

    ready_set = b.artifact_set(m.installation_id, b.FAKE_IMAGE_KEY)
    world.table.client.put_item(TableName=world.table.table_name, Item=_marshal(to_item(ready_set)))
    world.clock.advance(minutes=16)
    world.reconciler.run()
    assert world.deployment(d).status == DS.READY
    assert world.rollout(retry_rollout).status == RS.COMPLETED


def test_reconcile_resumes_an_uninstall_whose_hand_off_was_lost(world: World) -> None:
    """Found live in a gate run: the uninstall command met the installation's lock,
    exhausted its retries and was dropped, leaving the model removing with a failed member
    that nothing would ever remove."""
    m, d, _ = install(world)
    world.driver.observe_override[d.deployment_id] = Observed(phase="failed", reason="boom")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert world.deployment(d).status == DS.FAILED
    world.driver.observe_override.clear()
    # The API's half of the uninstall ran; the worker's command never arrived.
    model = world.table.get_model(m.installation_id)
    world.table.begin_uninstall(
        m.installation_id, expected_version_token=model.version_token, now=world.clock.now
    )
    report = world.reconciler.run()
    assert world.deployment(d).status == DS.REMOVED, report.as_dict()
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.REMOVED


def test_a_still_provisioning_endpoint_is_finished_by_its_state_change_event(
    world: World,
) -> None:
    m, d, r = install(world)
    world.driver.observe_override[d.deployment_id] = Observed(phase="provisioning")
    world.dispatcher.handle_command(cmd("install", m.installation_id))
    got = world.deployment(d)
    assert got.status == DS.PROVISIONING
    # No provision_timeout_seconds in the fake's config: 30 min default + 30 min grace.
    assert got.deadline_at == b.NOW + capacity_backoff(2)
    world.driver.observe_override.clear()

    out = world.dispatcher.handle_endpoint_event(endpoint_event(got.physical_names["endpointName"]))
    assert out.status == "ok" and out.deployments == {d.deployment_id: "ready"}
    assert world.rollout(r).status == RS.COMPLETED


def test_an_endpoint_event_for_an_endpoint_without_a_table_item_is_ignored(world: World) -> None:
    out = world.dispatcher.handle_endpoint_event(endpoint_event("ml-dev-model-unknown-0123456789"))
    assert out.status == "ignored"
    assert world.audit.events == []


def test_a_locked_model_is_skipped_and_the_handler_asks_for_a_retry(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, d, _ = install(world)
    world.table.acquire_lock(m.installation_id, "someone-else", now=b.NOW, ttl=timedelta(hours=1))
    out = world.dispatcher.handle_command(cmd("install", m.installation_id))
    assert out.status == "skipped" and out.error_code == ErrorCode.MODEL_LOCKED.value
    assert world.deployment(d).status == DS.QUEUED
    assert world.driver.calls == []

    monkeypatch.setattr(worker, "build_runtime", lambda: (world.dispatcher, world.reconciler))
    monkeypatch.setattr(worker, "_sleep", lambda _s: None)
    context = MagicMock()
    context.get_remaining_time_in_millis.return_value = 300_000
    with pytest.raises(worker.ModelLockedRetry):
        worker.handler({"action": "install", "installationId": m.installation_id}, context)
    # An event that finds the lock is skipped, not raised: reconcile catches up.
    name = d.physical_names["endpointName"]
    assert world.dispatcher.handle_endpoint_event(endpoint_event(name)).status == "skipped"


def test_a_command_waits_in_process_for_a_lock_that_frees(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lock is held for seconds; raising for Lambda's async retry logged an ERROR each time
    and, once the retries ran out, dropped the command (found in a gate run). The handler now polls
    for the lock within its remaining time and raises only when it never frees."""
    m, d, _ = install(world)
    world.table.acquire_lock(m.installation_id, "someone-else", now=b.NOW, ttl=timedelta(hours=1))
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            world.table.release_lock(m.installation_id, "someone-else")

    monkeypatch.setattr(worker, "build_runtime", lambda: (world.dispatcher, world.reconciler))
    monkeypatch.setattr(worker, "_sleep", sleep)
    context = MagicMock()
    context.get_remaining_time_in_millis.return_value = 300_000
    out = worker.handler({"action": "install", "installationId": m.installation_id}, context)
    assert out["status"] == "ok" and len(slept) == 2
    assert world.deployment(d).status == DS.READY


def test_the_lock_wait_stops_before_the_invocation_runs_out(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, _d, _ = install(world)
    world.table.acquire_lock(m.installation_id, "someone-else", now=b.NOW, ttl=timedelta(hours=1))
    remaining = [200_000]

    def sleep(seconds: float) -> None:
        remaining[0] -= int(seconds * 1000)

    monkeypatch.setattr(worker, "build_runtime", lambda: (world.dispatcher, world.reconciler))
    monkeypatch.setattr(worker, "_sleep", sleep)
    context = MagicMock()
    context.get_remaining_time_in_millis.side_effect = lambda: remaining[0]
    with pytest.raises(worker.ModelLockedRetry):
        worker.handler({"action": "install", "installationId": m.installation_id}, context)
    # It kept a margin for the work itself and never waited past its own budget.
    assert remaining[0] >= worker.LOCK_WAIT_MARGIN_MS - worker.LOCK_POLL_SECONDS * 1000


# ---------------------------------------------------------------------------
# Removal and uninstall
# ---------------------------------------------------------------------------


def test_verified_removal_tombstones_and_releases_the_deploykey(world: World) -> None:
    m, d, _ = ready(world)
    out = world.dispatcher.handle_command(
        cmd("remove", m.installation_id, deploymentId=d.deployment_id)
    )
    assert out.deployments == {d.deployment_id: "removed"}
    got = world.deployment(d)
    assert got.status == DS.REMOVED and got.removed_at is not None
    assert got.physical_names == d.physical_names  # the tombstone keeps its names
    assert world.table.get_deploy_key(m.installation_id, "home", b.PROFILE, "fake-local") is None
    assert not world.driver.cloud.resources
    assert ("ready", "draining") in world.audit.transitions()
    assert ("draining", "removed") in world.audit.transitions()


def test_a_partial_delete_is_cleanup_pending_keeps_the_deploykey_and_reconcile_retries(
    world: World,
) -> None:
    m, d, _ = ready(world)
    endpoint = d.physical_names["endpoint"]
    world.driver.cloud.fail_delete.add(endpoint)
    world.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    got = world.deployment(d)
    assert got.status == DS.CLEANUP_PENDING
    assert got.error_code == ErrorCode.CLEANUP_UNVERIFIED.value
    assert got.deadline_at == b.NOW + timedelta(minutes=5)
    key = world.table.get_deploy_key(m.installation_id, "home", b.PROFILE, "fake-local")
    assert key is not None and key.deployment_id == d.deployment_id

    world.clock.advance(minutes=3)
    world.reconciler.run()
    assert world.deployment(d).deadline_at == b.NOW + timedelta(minutes=5)  # not due yet

    world.clock.advance(minutes=3)
    world.reconciler.run()  # still failing: every 15 min from now on
    got = world.deployment(d)
    assert got.status == DS.CLEANUP_PENDING
    assert got.deadline_at == world.clock.now + timedelta(minutes=15)

    world.driver.cloud.fail_delete.clear()
    world.clock.advance(minutes=15)
    world.reconciler.run()
    assert world.deployment(d).status == DS.REMOVED
    assert world.table.get_deploy_key(m.installation_id, "home", b.PROFILE, "fake-local") is None
    assert world.metrics.last("CleanupPending") == 0


def test_uninstall_removes_deployments_and_versions_and_releases_the_source(
    world: World,
) -> None:
    m, d, _ = ready(world)
    out = world.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    assert out.status == "ok" and out.message == "removed"
    part = world.table.read_model(m.installation_id)
    assert part.model.aggregate_status == ModelStatus.REMOVED
    assert [x.status for x in part.deployments] == [DS.REMOVED]
    assert [v.status for v in part.versions] == [VersionStatus.REMOVED]
    assert world.store.deleted == [part.artifact_sets[0].bundle.bundle_prefix]
    assert world.table.get_source(m.source_key) is None
    assert world.audit.of("ModelVersionRemoved")
    installation = world.audit.of("ModelInstallationStatusChanged")
    assert [(e["from_status"], e["to_status"]) for e in installation] == [
        ("ready", "removing"),
        ("removing", "removed"),
    ]


def test_a_partial_delete_keeps_the_uninstall_removing_until_reconcile_verifies(
    world: World,
) -> None:
    m, d, _ = ready(world)
    world.driver.cloud.fail_delete.add(d.physical_names["endpoint"])
    out = world.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    assert out.message == "removing"
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.REMOVING
    assert world.table.get_source(m.source_key) is not None

    world.driver.cloud.fail_delete.clear()
    world.clock.advance(hours=1, minutes=1)
    world.reconciler.run()
    assert world.table.get_model(m.installation_id).aggregate_status == ModelStatus.REMOVED
    assert world.table.get_source(m.source_key) is None


def test_delete_version_in_use_is_refused(world: World) -> None:
    m, _, _ = ready(world)
    out = world.dispatcher.handle_command(
        cmd("delete_version", m.installation_id, toVersion=b.VERSION)
    )
    assert out.status == "refused" and out.error_code == ErrorCode.VERSION_IN_USE.value
    assert world.store.deleted == []


def test_the_handler_logs_an_outcome_that_carries_a_message(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gate-run regression: a ``message`` in the outcome was passed as a top-level
    log ``extra`` and raised ``KeyError`` (LogRecord reserves it) after the work ran."""
    import logging

    m, d, _ = install(world)
    monkeypatch.setattr(worker, "build_runtime", lambda: (world.dispatcher, world.reconciler))
    monkeypatch.setattr(logging, "raiseExceptions", True)
    name = d.physical_names["endpointName"] if d.physical_names else "no-such-endpoint"
    out = worker.handler(
        {
            "version": "0",
            "id": "gate",
            "detail-type": "SageMaker Endpoint State Change",
            "source": "aws.sagemaker",
            "account": "123456789012",
            "region": "eu-west-1",
            "resources": [],
            "detail": {"EndpointName": "unknown-" + name, "EndpointStatus": "IN_SERVICE"},
        },
        MagicMock(),
    )
    assert out["message"]  # the "no table item" outcome carries one


def test_observe_removes_a_draining_deployment_once_its_bound_passes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deploy worker's follow-up sends ``observe`` after an uninstall; past the drain
    bound it finishes the removal and the uninstall instead of waiting for reconcile."""
    m, d, _ = ready(world)
    real_drain = world.driver.drain

    def drain_with_bound(record):
        result = real_drain(record)
        return SimpleNamespace(**vars(result), in_flight_bound_seconds=120)

    monkeypatch.setattr(world.driver, "drain", drain_with_bound)
    out = world.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    assert out.deployments == {d.deployment_id: "draining"}
    # Before the bound: nothing changes.
    assert (
        world.dispatcher.observe_deployment(m.installation_id, d.deployment_id, actor=ACTOR_DEPLOY)
        == "draining"
    )
    world.clock.advance(seconds=121)
    assert (
        world.dispatcher.observe_deployment(m.installation_id, d.deployment_id, actor=ACTOR_DEPLOY)
        == "removed"
    )
    assert world.table.read_model(m.installation_id).model.aggregate_status == ModelStatus.REMOVED


def test_an_endpoint_event_retries_a_cleanup_pending_removal_before_its_deadline(
    world: World,
) -> None:
    """The endpoint was deleted or failed while the install waited on it: finish now."""
    m, d, _ = ready(world)
    world.driver.cloud.fail_delete.add(d.physical_names["endpoint"])
    world.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    assert world.deployment(d).status == DS.CLEANUP_PENDING
    world.driver.cloud.fail_delete.clear()
    world.clock.advance(minutes=1)  # well before the retry deadline
    assert (
        world.dispatcher.observe_deployment(m.installation_id, d.deployment_id, actor=ACTOR_DEPLOY)
        == "removed"
    )


def test_reconcile_removes_an_idle_draining_deployment_before_its_bound(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, d, _ = ready(world)
    real_drain = world.driver.drain

    def drain_with_bound(record):
        result = real_drain(record)
        return SimpleNamespace(**vars(result), in_flight_bound_seconds=3600)

    idle = {"now": False}
    monkeypatch.setattr(world.driver, "drain", drain_with_bound)
    monkeypatch.setattr(world.driver, "in_flight_idle", lambda record: idle["now"], raising=False)
    world.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    world.reconciler.run()
    assert world.deployment(d).status == DS.DRAINING
    idle["now"] = True
    world.clock.advance(minutes=2)
    world.reconciler.run()
    assert world.deployment(d).status == DS.REMOVED


def test_observe_removes_a_draining_deployment_as_soon_as_the_driver_reports_idle(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request the container failed no longer counts: the drain ends before its bound."""
    m, d, _ = ready(world)
    real_drain = world.driver.drain

    def drain_with_bound(record):
        result = real_drain(record)
        return SimpleNamespace(**vars(result), in_flight_bound_seconds=3600)

    idle = {"now": False}
    monkeypatch.setattr(world.driver, "drain", drain_with_bound)
    monkeypatch.setattr(world.driver, "in_flight_idle", lambda record: idle["now"], raising=False)
    out = world.dispatcher.handle_command(cmd("uninstall", m.installation_id))
    assert out.deployments == {d.deployment_id: "draining"}
    assert (
        world.dispatcher.observe_deployment(m.installation_id, d.deployment_id, actor=ACTOR_DEPLOY)
        == "draining"
    )
    idle["now"] = True
    assert (
        world.dispatcher.observe_deployment(m.installation_id, d.deployment_id, actor=ACTOR_DEPLOY)
        == "removed"
    )
