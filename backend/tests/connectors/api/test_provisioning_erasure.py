"""A create still provisioning when its tenant is erased stops itself and deletes what it built.

The erasure deletes the connector's row. The run checks that row before each resource-creating
step (the step's own write on the record is conditional on it existing) and once more after
the plan, so nothing it makes outlives the connector: it deletes what it created and stops.
"""

from __future__ import annotations

import sys
import types
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests._support.connector_templates import version_entry

SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"
for _p in (str(SRC / "api"), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_handler_stub = MagicMock()
_handler_stub._parse_lambda_layers = lambda: []
sys.modules.setdefault("handler", _handler_stub)

INFRA = {
    "lambdaFunctionName": "ml-dev-connector-c-1-poll",
    "lambdaFunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:ml-dev-connector-c-1-poll",
    "connectorRoleArn": "arn:aws:iam::123456789012:role/ml-dev-connector-c-1-role",
    "tickScheduleName": "ml-dev-connector-c-1-tick",
    "deployedVersion": "tams#1.0.0",
}


@pytest.fixture
def flow(monkeypatch):
    import provisioning_flow

    monkeypatch.setattr(provisioning_flow, "base_url_configured", lambda: True)
    monkeypatch.setattr(provisioning_flow, "get_base_url", lambda: "https://api.example/v1")
    monkeypatch.setattr(provisioning_flow, "_parse_lambda_layers", lambda: [])
    monkeypatch.setenv("CONNECTOR_TICK_ROLE_ARN", "arn:aws:iam::1:role/tick")
    return provisioning_flow


@pytest.fixture
def teardown(monkeypatch):
    """The shared teardown, recording what it is asked to delete."""
    calls: list[dict] = []

    def fake(tenant_id, connector_id, item, *, keep_worker=False):
        calls.append({"connector": connector_id, "function": item.get("lambda_function_name")})
        return []

    routes = types.ModuleType("routes")
    manage = types.ModuleType("routes.manage_connectors")
    manage.teardown_connector_runtime = fake
    routes.manage_connectors = manage
    monkeypatch.setitem(sys.modules, "routes", routes)
    monkeypatch.setitem(sys.modules, "routes.manage_connectors", manage)
    return calls


def _item(**overrides):
    item = {
        "connector_id": "c-1",
        "tenant_id": "t-1",
        "name": "Studio store",
        "connector_type": "tams",
        "status": "provisioning",
        "config": {"integrationId": "int-1"},
    }
    item.update(overrides)
    return item


def _provision(flow, item, *, provision=None, update=None):
    """Run the poll flow with the connector row's writes answering as ``update`` says."""
    with (
        patch.object(flow, "repository") as repo,
        patch.object(flow, "provisioner") as prov,
        patch.object(flow, "_register_connector_runtime_resources") as register,
        patch.object(flow, "_deregister_connector_schedule") as dereg,
        patch.object(flow, "_gate_activation_on_connectivity"),
        patch.object(flow, "publish_progress"),
    ):
        repo.get_latest_version.return_value = version_entry("tams", "1.0.0")
        prov.provision_poll_connector.return_value = dict(INFRA)
        if provision is not None:
            prov.provision_poll_connector.side_effect = provision
        if update is not None:
            repo.update_connector.side_effect = update
        try:
            return flow.provision_connector_infrastructure(
                tenant_id="t-1", connector_id="c-1", user_id="u-1", item=item
            ), (prov, register, dereg)
        except flow.ConnectorErased:
            return "erased", (prov, register, dereg)


def test_a_step_stops_the_run_when_the_connectors_row_is_gone(flow) -> None:
    run = flow.ProvisioningRun(
        tenant_id="t-1", connector_id="c-1", user_id="u-1", item=_item(), plan_keys=["role"]
    )
    with (
        patch.object(flow, "repository") as repo,
        patch.object(flow, "publish_progress") as publish,
    ):
        repo.update_connector.return_value = {"connector_id": "c-1"}
        run.step("role")  # the row is there: the step goes on
        repo.update_connector.return_value = None  # the erasure deleted it
        with pytest.raises(flow.ConnectorErased):
            run.step("function")
    assert publish.call_count == 1  # nothing is pushed for the step that did not start


def test_a_run_stopped_between_steps_deletes_what_it_built(flow, teardown, monkeypatch) -> None:
    """The plan's step hook raises: the plan rolls back its own resources, and the flow
    then runs the shared teardown over the registry rows of what the run recorded."""
    hooks: list = []

    @contextmanager
    def capture(hook):
        hooks.append(hook)
        yield

    monkeypatch.setattr(flow, "step_hook", capture)

    def plan(**_kwargs):
        hooks[0]("create_function")  # the row was deleted: this step's write is refused

    outcome, (_prov, register, dereg) = _provision(
        flow, _item(), provision=plan, update=lambda *_a, **_k: None
    )

    assert outcome == "erased"
    assert teardown == [{"connector": "c-1", "function": None}]
    dereg.assert_called_once_with(tenant_id="t-1", connector_id="c-1")
    register.assert_not_called()  # nothing is registered for a connector that is gone


def test_a_plan_that_finishes_after_the_row_is_gone_is_deleted_whole(flow, teardown) -> None:
    writes = iter([{"connector_id": "c-1"}] * 100)

    def update(_tenant, _connector, fields, _user):
        # Step writes still find the row; the write that records the plan's output does not.
        return None if "lambda_function_name" in fields else next(writes)

    outcome, (prov, register, _dereg) = _provision(flow, _item(), update=update)

    assert outcome == "erased"
    # The teardown is given the record with what the plan made, so it names the function.
    assert teardown == [{"connector": "c-1", "function": INFRA["lambdaFunctionName"]}]
    prov.remove_scheduled_sync.assert_called_once_with("c-1")
    register.assert_not_called()


def test_a_run_whose_row_stays_is_not_stopped(flow, teardown) -> None:
    result, (_prov, register, _dereg) = _provision(flow, _item(status="active"))
    assert result != "erased"
    assert teardown == []
    register.assert_called_once()


def test_a_cleanup_that_fails_is_logged_and_the_run_still_stops(flow, monkeypatch) -> None:
    def broken(*_a, **_k):
        raise RuntimeError("iam is down")

    routes = types.ModuleType("routes")
    manage = types.ModuleType("routes.manage_connectors")
    manage.teardown_connector_runtime = broken
    routes.manage_connectors = manage
    monkeypatch.setitem(sys.modules, "routes", routes)
    monkeypatch.setitem(sys.modules, "routes.manage_connectors", manage)

    with patch.object(flow, "logger") as log:
        outcome, _ = _provision(flow, _item(), update=lambda *_a, **_k: None)

    assert outcome == "erased"
    assert "could not delete what it built" in log.error.call_args.args[0]
    assert log.error.call_args.kwargs["extra"]["connector_id"] == "c-1"


def test_no_store_webhook_is_requested_for_a_connector_that_is_gone(flow, monkeypatch) -> None:
    webhook = MagicMock()
    monkeypatch.setitem(sys.modules, "webhook_flow", webhook)
    monkeypatch.setitem(sys.modules, "handler", MagicMock(declaration_for=MagicMock()))
    monkeypatch.setitem(
        sys.modules, "repository", MagicMock(WebhookTransitionRefused=type("W", (Exception,), {}))
    )
    with patch.object(flow, "repository") as repo:
        repo.get_connector.return_value = None
        flow.request_webhook_activation(_item(status="active"), "u-1")
    webhook.request_activation.assert_not_called()


def test_the_worker_answers_skipped_for_an_erased_connector() -> None:
    import provisioning_flow
    import provisioning_worker as worker

    with (
        patch.object(worker, "repository") as repo,
        patch.object(worker, "provision_connector_infrastructure") as provision,
        patch.object(worker, "request_webhook_activation") as webhook,
    ):
        repo.get_connector.return_value = _item()
        repo.claim_provisioning.return_value = True
        provision.side_effect = provisioning_flow.ConnectorErased("c-1")
        result = worker.handler(
            {"tenantId": "t-1", "connectorId": "c-1", "runId": "r-1"}, MagicMock()
        )

    assert result == {"status": "skipped", "reason": "CONNECTOR_ERASED", "connectorId": "c-1"}
    webhook.assert_not_called()
    repo.update_connector.assert_not_called()  # nothing is recorded on a record that is gone
