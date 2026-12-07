"""``cleanup_abandoned`` and its manual reconciliation."""

from __future__ import annotations

from models.runtime.errors import ErrorCode, StateError
from models.runtime.state.enums import DeploymentStatus as DS

from .. import state_builders as b
from .support import World
from .test_deploy_model import cmd, ready


def _abandoned(world: World):  # noqa: ANN202
    m, d, _ = ready(world)
    endpoint = d.physical_names["endpoint"]
    world.driver.cloud.fail_delete.add(endpoint)
    world.dispatcher.handle_command(cmd("remove", m.installation_id, deploymentId=d.deployment_id))
    assert world.deployment(d).status == DS.CLEANUP_PENDING
    world.table.abandon_cleanup(
        m.installation_id, d.deployment_id, now=b.NOW, reason="the endpoint is stuck, ticket T-1"
    )
    got = world.deployment(d)
    assert got.status == DS.CLEANUP_ABANDONED
    assert got.error_code == ErrorCode.CLEANUP_ABANDONED.value
    return m, got, endpoint


def test_abandoned_keeps_the_deploykey_and_reconcile_or_reconciler_never_touch_it(
    world: World,
) -> None:
    m, d, _ = _abandoned(world)
    key = world.table.get_deploy_key(m.installation_id, "home", b.PROFILE, "fake-local")
    assert key is not None and key.deployment_id == d.deployment_id
    # The reconcile job never retries it: it carries no deadline.
    assert d.deadline_at is None
    world.clock.advance(hours=12)
    world.reconciler.run()
    assert world.deployment(d).status == DS.CLEANUP_ABANDONED
    # A re-add of the same member is refused while the key is held.
    again = b.fake_deployment(m, status=DS.QUEUED)
    token = world.table.get_model(m.installation_id).version_token
    try:
        world.table.add_deployment(again, expected_version_token=token, now=b.NOW)
    except StateError as exc:
        assert exc.code == ErrorCode.DEPLOYMENT_EXISTS
    else:  # pragma: no cover - the assertion above is the test
        raise AssertionError("a re-add was accepted while DEPLOYKEY was held")


def test_reconcile_with_resources_still_present_stays_abandoned(world: World) -> None:
    m, d, endpoint = _abandoned(world)
    out = world.dispatcher.handle_command(
        cmd("reconcile_abandoned", m.installation_id, deploymentId=d.deployment_id, actor="admin")
    )
    assert out.status == "refused" and endpoint in (out.message or "")
    assert world.deployment(d).status == DS.CLEANUP_ABANDONED
    assert world.audit.of("ModelCleanupReconcileFailed")


def test_reconcile_after_manual_cleanup_removes_and_releases_the_key(world: World) -> None:
    m, d, _ = _abandoned(world)
    world.driver.cloud.fail_delete.clear()  # an operator removed it by hand, or it now deletes
    out = world.dispatcher.handle_command(
        cmd("reconcile_abandoned", m.installation_id, deploymentId=d.deployment_id, actor="admin")
    )
    assert out.status == "ok", out
    got = world.deployment(d)
    assert got.status == DS.REMOVED and got.removed_by == "admin"
    assert world.table.get_deploy_key(m.installation_id, "home", b.PROFILE, "fake-local") is None
    (event,) = world.audit.of("ModelCleanupReconciled")
    assert event["released_deploy_key"] is True and event["actor_type"] == "user"


def test_reconcile_of_a_deployment_that_is_not_abandoned_is_ignored(world: World) -> None:
    m, d, _ = ready(world)
    out = world.dispatcher.handle_command(
        cmd("reconcile_abandoned", m.installation_id, deploymentId=d.deployment_id)
    )
    assert out.status == "ignored"
    assert world.deployment(d).status == DS.READY
