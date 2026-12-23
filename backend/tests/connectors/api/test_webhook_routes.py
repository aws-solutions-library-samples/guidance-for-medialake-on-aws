"""The connectors routes for a webhook-mode connector.

The real create, update and delete routes over a mock repository (the fixture of
``test_create_connector_generic_path``), with a TAMS declaration that declares
``notify`` and ``ingestMode``. What the provisioning worker does is covered in
``test_webhook_flow``; here, what each route decides, refuses and orders.
"""

from __future__ import annotations

import copy
import importlib
import json
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from connectors.domain import webhook_lifecycle as hooks
from tests._support.connector_templates import template, version_entry
from tests.connectors.api.test_create_connector_generic_path import route  # noqa: F401

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def _ago(minutes: float) -> str:
    return hooks.iso(NOW - timedelta(minutes=minutes))


def webhook_template() -> dict:
    """The shipped TAMS template: it declares ``notify``, ``ingestMode``,
    ``reconcileIntervalMinutes`` and the ``webhook`` check on the write integration."""
    return copy.deepcopy(template("tams", "1.0.0"))


CONFIG = {
    "integrationId": "int-read",
    "writeIntegrationId": "int-write",
    "completeAfterSeconds": 3600,
    "pollIntervalMinutes": 2,
    "createDerivedAssetSources": False,
    "ingestMode": "webhook",
    "reconcileIntervalMinutes": 5,
}
ITEM = {
    "connector_id": "connector-1",
    "tenant_id": "tenant-test",
    "name": "Studio store",
    "connector_type": "tams",
    "status": "active",
    "deployed_version": "tams#1.0.0",
    "config": CONFIG,
    "lambda_function_name": "ml-dev-connector-connecto-poll",
    "lambda_function_arn": "arn:aws:lambda:us-east-1:1:function:ml-dev-connector-connecto-poll",
    "connector_role_arn": "arn:aws:iam::1:role/ml-dev-connector-connecto-role",
    "tick_schedule_name": "ml-dev-connector-connecto-tick",
}


def _item(state: str | None = "active", minutes: float = 30, **fields) -> dict:
    item = copy.deepcopy(ITEM)
    if state is not None:
        item["webhook"] = {"state": state, "attempt_id": "a1", "requested_at": _ago(minutes)}
        item["webhook_endpoint_id"] = "ep_1"
    item.update(fields)
    return item


@pytest.fixture
def tams(route, monkeypatch):  # noqa: F811
    from connectors.domain.declaration import declaration_of

    declared = declaration_of(webhook_template())
    entry = version_entry("tams", "1.0.0")
    entry.template = webhook_template()
    route.repository.get_latest_version.return_value = entry
    route.module.declaration_for = lambda item: declared
    route.repository.update_connector.side_effect = lambda tenant, cid, updates, user, **kw: {
        **route.repository.get_connector.return_value,
        **updates,
    }
    route.repository.soft_delete_connector.return_value = {**ITEM, "status": "deleted"}
    route.repository.delete_source_rows.return_value = 0
    flow = route.module.webhook_flow
    monkeypatch.setattr(flow, "now_utc", lambda: NOW)
    monkeypatch.setattr(flow, "hooks_available", MagicMock(return_value=True))
    monkeypatch.setattr(
        flow,
        "request_activation",
        MagicMock(side_effect=lambda item, **kw: {**item, "webhook": {"state": "activating"}}),
    )
    monkeypatch.setattr(
        flow,
        "request_deactivation",
        MagicMock(
            side_effect=lambda item, **kw: ({**item, "webhook": {"state": "deactivating"}}, None)
        ),
    )
    monkeypatch.setattr(flow, "begin_delete", MagicMock(return_value={}))
    route.endpoints = MagicMock()
    monkeypatch.setattr(route.module, "webhook_endpoints", route.endpoints)
    route.invoke = MagicMock()
    monkeypatch.setattr(route.module, "invoke_worker", route.invoke)
    route.flow = flow
    return route


def _send(tams, body: dict) -> None:
    tams.handler.app.current_event = SimpleNamespace(json_body=body)


def _error(response) -> dict:
    return json.loads(response.body)["error"]


class TestCreate:
    BODY = {"name": "Studio store", "connectorType": "tams", "config": dict(CONFIG)}

    def test_webhook_mode_is_refused_without_the_hooks_api(self, tams) -> None:
        tams.flow.hooks_available.return_value = False
        _send(tams, self.BODY)
        response = tams.module.create_connector()
        assert response.status_code == 503
        assert _error(response)["code"] == "WEBHOOKS_UNAVAILABLE"
        tams.repository.create_connector.assert_not_called()

    def test_a_webhook_connector_is_created_provisioning_and_activated_by_the_worker(
        self, tams
    ) -> None:
        _send(tams, self.BODY)
        response = tams.module.create_connector()
        assert response.status_code == 202, response.body
        tams.dispatch.assert_called_once()
        # The store webhook is requested once the worker has provisioned the connector
        # (``provisioning_flow.request_webhook_activation``), not on the request.
        tams.flow.request_activation.assert_not_called()

    def test_the_webhook_check_runs_on_the_write_integration(self, tams) -> None:
        _send(tams, self.BODY)
        tams.module.create_connector()
        expectations = [c.args[2] for c in tams.tester.call_args_list]
        assert {"purpose": "webhook", "sameEndpointAs": "int-read"} in expectations

    def test_a_failed_webhook_check_creates_nothing(self, tams) -> None:
        def refuse(tenant, integration, expect):
            passed = expect.get("purpose") != "webhook"
            return SimpleNamespace(passed=passed, reason="SCOPE", message="needs write")

        tams.tester.side_effect = refuse
        _send(tams, self.BODY)
        response = tams.module.create_connector()
        assert response.status_code == 400
        assert _error(response)["code"] == "WRITE_INTEGRATION_INVALID"
        tams.repository.create_connector.assert_not_called()

    def test_a_poll_connector_requests_no_activation(self, tams) -> None:
        _send(tams, {**self.BODY, "config": {**CONFIG, "ingestMode": "poll"}})
        assert tams.module.create_connector().status_code == 202
        tams.flow.request_activation.assert_not_called()


class TestModeSwitch:
    def test_switching_to_webhook_requests_activation_in_the_settings_write(self, tams) -> None:
        tams.repository.get_connector.return_value = _item(
            None, config={**CONFIG, "ingestMode": "poll"}
        )
        _send(tams, {"config": {"ingestMode": "webhook"}})
        response = tams.module.update_connector_config("connector-1")
        assert response.status_code == 200, response.body
        tams.worker_config.push_worker_config.assert_called_once()
        kwargs = tams.flow.request_activation.call_args.kwargs
        assert kwargs["updates"]["config"]["ingestMode"] == "webhook"
        # The settings went in the activation request's own conditional write; the one
        # repository write after it changes nothing but records ConnectorUpdated (and
        # its config_rev increment) through the outbox.
        tams.repository.update_connector.assert_called_once()
        assert tams.repository.update_connector.call_args.args[2] == {}
        assert tams.repository.update_connector.call_args.kwargs["record_events"]

    def test_switching_to_webhook_without_the_hooks_api_changes_nothing(self, tams) -> None:
        tams.flow.hooks_available.return_value = False
        tams.repository.get_connector.return_value = _item(
            None, config={**CONFIG, "ingestMode": "poll"}
        )
        _send(tams, {"config": {"ingestMode": "webhook"}})
        response = tams.module.update_connector_config("connector-1")
        assert response.status_code == 503
        tams.worker_config.push_worker_config.assert_not_called()

    def test_switching_to_poll_deactivates_a_committed_webhook(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("active")
        _send(tams, {"config": {"ingestMode": "poll"}})
        assert tams.module.update_connector_config("connector-1").status_code == 200
        kwargs = tams.flow.request_deactivation.call_args.kwargs
        assert kwargs["reason"] == "mode_switch"
        assert kwargs["updates"]["config"]["ingestMode"] == "poll"

    def test_switching_to_poll_after_a_failed_activation_only_clears_the_record(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("activation_failed")
        _send(tams, {"config": {"ingestMode": "poll"}})
        assert tams.module.update_connector_config("connector-1").status_code == 200
        tams.flow.request_deactivation.assert_not_called()
        updates = tams.repository.update_connector.call_args.args[2]
        assert updates["webhook"] is None
        kwargs = tams.repository.update_connector.call_args.kwargs
        assert kwargs["webhook_guard"] == NOW
        assert kwargs["record_events"]
        assert set(kwargs) == {"webhook_guard", "record_events", "current"}


class TestTransitions:
    @pytest.mark.parametrize("state", ["activating", "deactivating"])
    @pytest.mark.parametrize(
        "body", [{"config": {"pollIntervalMinutes": 3}}, {"status": "inactive"}]
    )
    def test_settings_and_status_wait_for_a_fresh_transition(self, tams, state, body) -> None:
        tams.repository.get_connector.return_value = _item(state, minutes=2)
        _send(tams, body)
        response = tams.module.update_connector_config("connector-1")
        assert response.status_code == 409
        assert _error(response)["code"] == "WEBHOOK_TRANSITION_IN_PROGRESS"
        tams.worker_config.push_worker_config.assert_not_called()
        tams.handler.provisioner.set_tick_schedule_enabled.assert_not_called()
        tams.repository.update_connector.assert_not_called()

    def test_a_name_still_changes_during_a_transition(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("activating", minutes=2)
        _send(tams, {"name": "Renamed"})
        assert tams.module.update_connector_config("connector-1").status_code == 200

    def test_a_transition_ten_minutes_old_does_not_block(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("activating", minutes=10)
        _send(tams, {"config": {"pollIntervalMinutes": 3}})
        assert tams.module.update_connector_config("connector-1").status_code == 200

    def test_a_transition_that_starts_after_the_read_is_refused_and_the_push_undone(
        self, tams
    ) -> None:
        from repository import WebhookTransitionRefused

        tams.repository.get_connector.return_value = _item("active")
        tams.repository.update_connector.side_effect = WebhookTransitionRefused("connector-1")
        _send(tams, {"config": {"pollIntervalMinutes": 3}})
        response = tams.module.update_connector_config("connector-1")
        assert response.status_code == 409
        pushed = [
            c.args[1]["pollIntervalMinutes"]
            for c in tams.worker_config.push_worker_config.call_args_list
        ]
        assert pushed == [3, 2]


class TestPauseResume:
    def _order(self, tams) -> list[str]:
        manager = MagicMock()
        manager.attach_mock(tams.handler.provisioner.set_tick_schedule_enabled, "tick")
        manager.attach_mock(tams.endpoints.set_endpoint_status, "endpoint")
        manager.attach_mock(tams.repository.update_connector, "record")
        manager.attach_mock(tams.invoke, "invoke")
        return manager

    def test_pause_order_with_the_dispatch_last(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("active")
        manager = self._order(tams)
        _send(tams, {"status": "inactive"})
        assert tams.module.update_connector_config("connector-1").status_code == 200
        names = [c[0] for c in manager.mock_calls][:4]
        assert names == ["tick", "endpoint", "record", "invoke"]
        assert manager.mock_calls[0] == call.tick("ml-dev-connector-connecto-tick", enabled=False)
        assert manager.mock_calls[1] == call.endpoint("tenant-test", "ep_1", "paused")
        assert manager.mock_calls[2].kwargs == {"webhook_guard": NOW}
        assert manager.mock_calls[3].args[1] == "webhook_pause"
        assert manager.mock_calls[3].kwargs == {"asynchronous": True}
        # The hooks mapping is never toggled: the worker must consume the pause message.
        tams.handler.provisioner.set_hooks_mapping_enabled.assert_not_called()

    def test_resume_order_with_the_dispatch_last(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("active", status="inactive")
        manager = self._order(tams)
        _send(tams, {"status": "active"})
        assert tams.module.update_connector_config("connector-1").status_code == 200
        assert manager.mock_calls[0] == call.endpoint("tenant-test", "ep_1", "active")
        assert manager.mock_calls[1] == call.tick("ml-dev-connector-connecto-tick", enabled=True)
        assert manager.mock_calls[2][0] == "record"
        assert manager.mock_calls[3].args[1] == "webhook_resume"

    def test_a_failed_tick_toggle_records_nothing(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("active")
        tams.handler.provisioner.set_tick_schedule_enabled.side_effect = RuntimeError("x")
        _send(tams, {"status": "inactive"})
        response = tams.module.update_connector_config("connector-1")
        assert response.status_code == 502
        assert _error(response)["code"] == "CONNECTOR_TRIGGER_FAILED"
        tams.endpoints.set_endpoint_status.assert_not_called()
        tams.repository.update_connector.assert_not_called()
        tams.invoke.assert_not_called()

    def test_a_failed_endpoint_pause_re_enables_the_tick(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("active")
        tams.endpoints.set_endpoint_status.side_effect = RuntimeError("timeout")
        _send(tams, {"status": "inactive"})
        assert tams.module.update_connector_config("connector-1").status_code == 502
        assert tams.handler.provisioner.set_tick_schedule_enabled.call_args_list == [
            call("ml-dev-connector-connecto-tick", enabled=False),
            call("ml-dev-connector-connecto-tick", enabled=True),
        ]
        tams.repository.update_connector.assert_not_called()
        tams.invoke.assert_not_called()

    def test_a_refused_record_write_puts_the_endpoint_and_tick_back(self, tams) -> None:
        from repository import WebhookTransitionRefused

        tams.repository.get_connector.return_value = _item("active")
        tams.repository.update_connector.side_effect = WebhookTransitionRefused("connector-1")
        _send(tams, {"status": "inactive"})
        response = tams.module.update_connector_config("connector-1")
        assert response.status_code == 409
        assert _error(response)["code"] == "WEBHOOK_TRANSITION_IN_PROGRESS"
        assert [c.args[2] for c in tams.endpoints.set_endpoint_status.call_args_list] == [
            "paused",
            "active",
        ]
        assert tams.handler.provisioner.set_tick_schedule_enabled.call_args_list[-1] == call(
            "ml-dev-connector-connecto-tick", enabled=True
        )
        tams.invoke.assert_not_called()

    def test_a_refused_dispatch_puts_the_record_endpoint_and_tick_back(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("active")
        tams.invoke.side_effect = RuntimeError("throttled")
        _send(tams, {"status": "inactive"})
        response = tams.module.update_connector_config("connector-1")
        assert response.status_code == 502
        records = [c.args[2] for c in tams.repository.update_connector.call_args_list]
        assert records == [{"status": "inactive"}, {"status": "active"}]
        assert [c.args[2] for c in tams.endpoints.set_endpoint_status.call_args_list] == [
            "paused",
            "active",
        ]
        assert tams.handler.provisioner.set_tick_schedule_enabled.call_args_list[-1] == call(
            "ml-dev-connector-connecto-tick", enabled=True
        )

    def test_a_failed_resume_endpoint_call_records_nothing(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("active", status="inactive")
        tams.endpoints.set_endpoint_status.side_effect = RuntimeError("timeout")
        _send(tams, {"status": "active"})
        assert tams.module.update_connector_config("connector-1").status_code == 502
        tams.handler.provisioner.set_tick_schedule_enabled.assert_not_called()
        tams.repository.update_connector.assert_not_called()
        tams.invoke.assert_not_called()

    def test_a_refused_resume_dispatch_pauses_everything_again(self, tams) -> None:
        tams.repository.get_connector.return_value = _item("active", status="inactive")
        tams.invoke.side_effect = RuntimeError("throttled")
        _send(tams, {"status": "active"})
        assert tams.module.update_connector_config("connector-1").status_code == 502
        records = [c.args[2] for c in tams.repository.update_connector.call_args_list]
        assert records == [{"status": "active"}, {"status": "inactive"}]
        assert tams.handler.provisioner.set_tick_schedule_enabled.call_args_list[-1] == call(
            "ml-dev-connector-connecto-tick", enabled=False
        )
        assert tams.endpoints.set_endpoint_status.call_args_list[-1].args[2] == "paused"

    def test_a_polling_connector_pauses_as_before(self, tams) -> None:
        tams.repository.get_connector.return_value = _item(None)
        _send(tams, {"status": "inactive"})
        assert tams.module.update_connector_config("connector-1").status_code == 200
        tams.endpoints.set_endpoint_status.assert_not_called()
        tams.invoke.assert_not_called()


class TestDelete:
    def _delete(self, tams, confirm: bool = True):
        _send(tams, {"confirm": confirm, "mode": "keep_assets"})
        return tams.module.delete_connector("connector-1")

    @pytest.mark.parametrize("state", ["activating", "deactivating"])
    @pytest.mark.parametrize("confirm", [False, True])
    def test_a_fresh_transition_refuses_the_preview_and_the_delete(
        self, tams, state, confirm
    ) -> None:
        tams.repository.get_connector.return_value = _item(state, minutes=3)
        response = self._delete(tams, confirm)
        assert response.status_code == 409
        assert _error(response)["code"] == "WEBHOOK_TRANSITION_IN_PROGRESS"
        tams.flow.begin_delete.assert_not_called()
        tams.repository.soft_delete_connector.assert_not_called()

    @pytest.mark.parametrize(
        ("state", "minutes"),
        [
            ("active", 30),
            ("repairing", 30),
            ("degraded", 30),
            ("activating", 10),
            ("deactivating", 11),
        ],
    )
    def test_the_webhook_path_keeps_the_worker_for_the_job(self, tams, state, minutes) -> None:
        tams.repository.get_connector.return_value = _item(state, minutes=minutes)
        deprovision = tams.handler.provisioner.deprovision_connector
        deprovision.return_value = []
        deregister = MagicMock()
        tams.module._deregister_connector_runtime_resources = deregister
        assert self._delete(tams).status_code == 200
        tams.flow.begin_delete.assert_called_once()
        assert tams.flow.begin_delete.call_args.kwargs["now"] == NOW
        assert deprovision.call_args.kwargs == {"keep_worker": True}
        keep = deregister.call_args.kwargs["keep"]
        assert ("lambda", ITEM["lambda_function_name"]) in keep
        assert ("log_group", f"/aws/lambda/{ITEM['lambda_function_name']}") in keep
        assert ("iam_role", "ml-dev-connector-connecto-role") in keep

    @pytest.mark.parametrize("state", ["activation_failed", None])
    def test_a_failed_or_absent_webhook_takes_the_plain_delete(self, tams, state) -> None:
        tams.repository.get_connector.return_value = _item(state)
        tams.handler.provisioner.deprovision_connector.return_value = []
        assert self._delete(tams).status_code == 200
        tams.flow.begin_delete.assert_not_called()
        assert tams.handler.provisioner.deprovision_connector.call_args.kwargs == {}

    def test_a_cancelled_transaction_deletes_nothing(self, tams) -> None:
        from repository import WebhookTransitionRefused

        tams.repository.get_connector.return_value = _item("active")
        tams.flow.begin_delete.side_effect = WebhookTransitionRefused("connector-1")
        response = self._delete(tams)
        assert response.status_code == 409
        tams.repository.soft_delete_connector.assert_not_called()
        tams.handler.provisioner.deprovision_connector.assert_not_called()


@pytest.fixture
def webhook_routes(tams, monkeypatch):
    import connectors.api.routes as routes_package

    monkeypatch.setitem(sys.modules, "routes", routes_package)
    monkeypatch.setitem(sys.modules, "routes.manage_connectors", tams.module)
    monkeypatch.setitem(sys.modules, "webhook_flow", tams.flow)
    monkeypatch.delitem(sys.modules, "connectors.api.routes.manage_webhook", raising=False)
    module = importlib.import_module("connectors.api.routes.manage_webhook")
    monkeypatch.setattr(
        module,
        "get_current_context",
        lambda: SimpleNamespace(tenant_id="tenant-test", user_id="user-test"),
    )
    monkeypatch.setattr(module, "declaration_for", tams.module.declaration_for)
    monkeypatch.setattr(module, "invoke_worker", tams.invoke)
    monkeypatch.setattr(module, "_failed_integration_check", MagicMock(return_value=None))
    tams.webhook = module
    return tams


class TestActivateAndRotate:
    def test_a_failed_activation_is_retried(self, webhook_routes) -> None:
        tams = webhook_routes
        tams.repository.get_connector.return_value = _item("activation_failed")
        response = tams.webhook.activate_webhook("connector-1")
        assert response.status_code == 202, response.body
        tams.flow.request_activation.assert_called_once()
        assert tams.webhook._failed_integration_check.call_args.kwargs == {
            "purposes": {"webhook", "webhook_signing"}
        }

    def test_a_timed_out_activation_is_retried(self, webhook_routes) -> None:
        tams = webhook_routes
        tams.repository.get_connector.return_value = _item("activating", minutes=12)
        assert tams.webhook.activate_webhook("connector-1").status_code == 202

    def test_activate_waits_for_a_fresh_transition(self, webhook_routes) -> None:
        tams = webhook_routes
        tams.repository.get_connector.return_value = _item("deactivating", minutes=1)
        response = tams.webhook.activate_webhook("connector-1")
        assert response.status_code == 409
        assert _error(response)["code"] == "WEBHOOK_TRANSITION_IN_PROGRESS"
        tams.flow.request_activation.assert_not_called()

    def test_activate_refuses_a_poll_mode_connector(self, webhook_routes) -> None:
        tams = webhook_routes
        tams.repository.get_connector.return_value = _item(
            None, config={**CONFIG, "ingestMode": "poll"}
        )
        assert tams.webhook.activate_webhook("connector-1").status_code == 409

    def test_rotate_dispatches_the_worker_and_answers_202(self, webhook_routes) -> None:
        tams = webhook_routes
        tams.repository.get_connector.return_value = _item("active")
        response = tams.webhook.rotate_webhook_key("connector-1")
        assert response.status_code == 202
        assert json.loads(response.body)["data"]["rotation"] == "requested"
        args, kwargs = tams.invoke.call_args
        assert args[1] == "webhook_rotate"
        assert args[2]["requestId"]
        assert kwargs == {"asynchronous": True}

    def test_a_type_whose_keys_are_on_its_integration_has_no_key_to_rotate(
        self, webhook_routes
    ) -> None:
        from connectors.domain.declaration import declaration_of
        from tests._support.connector_templates import template

        tams = webhook_routes
        declared = declaration_of(template("box", "2.0.0"), strict=True)
        tams.webhook.declaration_for = lambda item: declared
        tams.repository.get_connector.return_value = _item("active")
        response = tams.webhook.rotate_webhook_key("connector-1")
        assert response.status_code == 409
        assert _error(response)["code"] == "WEBHOOK_KEY_ON_INTEGRATION"
        tams.invoke.assert_not_called()

    @pytest.mark.parametrize("connector_type", ["gcs", "azure-blob"])
    def test_a_type_with_a_setup_has_no_key_to_rotate_here(
        self, webhook_routes, connector_type
    ) -> None:
        # Found on a live Google connector: the page offered "Rotate key" and the route
        # sent the worker an action it does not answer. Google proves its sender with a
        # signed token; Azure's key is made on the setup route.
        from connectors.domain.declaration import declaration_of
        from tests._support.connector_templates import template

        tams = webhook_routes
        declared = declaration_of(template(connector_type, "1.0.0"), strict=True)
        assert declared.setup is not None
        tams.webhook.declaration_for = lambda item: declared
        tams.repository.get_connector.return_value = _item("active")
        response = tams.webhook.rotate_webhook_key("connector-1")
        assert response.status_code == 409
        assert _error(response)["code"] == "WEBHOOK_KEY_IN_SETUP"
        tams.invoke.assert_not_called()

    @pytest.mark.parametrize(
        ("state", "minutes", "code"),
        [
            ("activating", 2, "WEBHOOK_TRANSITION_IN_PROGRESS"),
            ("deactivating", 2, "WEBHOOK_TRANSITION_IN_PROGRESS"),
            ("activation_failed", 30, "WEBHOOK_NOT_ACTIVE"),
        ],
    )
    def test_rotate_refuses_without_a_working_webhook(
        self, webhook_routes, state, minutes, code
    ) -> None:
        tams = webhook_routes
        tams.repository.get_connector.return_value = _item(state, minutes=minutes)
        response = tams.webhook.rotate_webhook_key("connector-1")
        assert response.status_code == 409
        assert _error(response)["code"] == code
        tams.invoke.assert_not_called()
