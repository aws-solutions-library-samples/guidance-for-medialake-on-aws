"""A poll connector through the generic connector routes: create, pause, settings, delete.

Reuses the real create/update/delete routes over a mock repository
(``test_create_connector_generic_path.route``) with a TAMS 1.0.0 catalog entry.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests._support.connector_templates import template, version_entry
from tests.connectors.api.test_create_connector_generic_path import route  # noqa: F401

POLL_ITEM = {
    "connector_id": "connector-1",
    "tenant_id": "tenant-test",
    "name": "Studio store",
    "connector_type": "tams",
    "status": "active",
    "deployed_version": "tams#1.0.0",
    "config": {"integrationId": "int-1", "completeAfterSeconds": 3600},
    "lambda_function_name": "ml-dev-connector-connecto-poll",
    "lambda_function_arn": "arn:aws:lambda:us-east-1:1:function:ml-dev-connector-connecto-poll",
    "connector_role_arn": "arn:aws:iam::1:role/ml-dev-connector-connecto-role",
    "tick_schedule_name": "ml-dev-connector-connecto-tick",
}


@pytest.fixture
def tams(route):  # noqa: F811
    from connectors.domain.declaration import declaration_of

    route.repository.get_latest_version.return_value = version_entry("tams", "1.0.0")
    route.module.declaration_for = lambda item: declaration_of(template("tams", "1.0.0"))
    route.repository.get_connector.return_value = dict(POLL_ITEM)
    route.repository.update_connector.side_effect = lambda tenant, cid, updates, user, **_kw: {
        **POLL_ITEM,
        **updates,
    }
    route.repository.soft_delete_connector.return_value = {**POLL_ITEM, "status": "deleted"}
    route.repository.delete_source_rows.return_value = 3
    return route


def _send(connector_route, body: dict) -> None:
    connector_route.handler.app.current_event = SimpleNamespace(json_body=body)


def test_a_tams_connector_is_created_through_the_generic_path(tams) -> None:
    _send(tams, {"name": "Studio store", "connectorType": "tams", "config": {"integrationId": "i"}})

    response = tams.module.create_connector()

    assert response.status_code == 201, response.body
    stored = tams.repository.create_connector.call_args.args[1]
    assert stored["connector_type"] == "tams"
    assert stored["config"] == {
        "integrationId": "i",
        "completeAfterSeconds": 3600,
        "pollIntervalMinutes": 1,
        "createDerivedAssetSources": False,
        "ingestMode": "poll",
        "reconcileIntervalMinutes": 5,
    }
    tams.provision.assert_called_once()


def test_a_tams_store_is_fixed_at_create(tams) -> None:
    _send(tams, {"config": {"integrationId": "another"}})
    response = tams.module.update_connector_config("connector-1")
    assert response.status_code == 400
    assert json.loads(response.body)["error"]["code"] == "IMMUTABLE_SETTING"


def test_a_settings_edit_reaches_the_worker_without_an_event_source(tams) -> None:
    _send(tams, {"config": {"completeAfterSeconds": 600}})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 200, response.body
    pushed_item, pushed_config = tams.worker_config.push_worker_config.call_args.args
    assert pushed_item["lambda_function_name"] == POLL_ITEM["lambda_function_name"]
    assert pushed_config == {
        "integrationId": "int-1",
        "completeAfterSeconds": 600,
        "pollIntervalMinutes": 1,
        "createDerivedAssetSources": False,
        "ingestMode": "poll",
        "reconcileIntervalMinutes": 5,
    }
    tams.worker_config.set_worker_max_concurrency.assert_not_called()


def _with_write_integration(tams, monkeypatch) -> MagicMock:
    """The shipped TAMS declaration, whose write integration is a mutable setting, and a
    stub role refresh."""
    from connectors.domain.declaration import declaration_of

    declared = declaration_of(template("tams", "1.0.0"))
    tams.module.declaration_for = lambda item: declared
    refresh = MagicMock(return_value=True)
    monkeypatch.setattr(tams.module, "refresh_connector_role_policy", refresh)
    return refresh


def test_setting_a_write_integration_refreshes_the_worker_roles_grants(tams, monkeypatch) -> None:
    refresh = _with_write_integration(tams, monkeypatch)
    _send(tams, {"config": {"writeIntegrationId": "int-write"}})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 200, response.body
    (refreshed,) = refresh.call_args.args
    assert refreshed["connector_id"] == "connector-1"
    assert refreshed["config"]["writeIntegrationId"] == "int-write"
    assert refreshed["config"]["integrationId"] == "int-1"


def test_an_edit_that_keeps_the_integrations_leaves_the_role_alone(tams, monkeypatch) -> None:
    refresh = _with_write_integration(tams, monkeypatch)
    _send(tams, {"config": {"completeAfterSeconds": 600}})

    assert tams.module.update_connector_config("connector-1").status_code == 200
    refresh.assert_not_called()


def test_a_poll_interval_edit_reschedules_the_tick(tams) -> None:
    _send(tams, {"config": {"pollIntervalMinutes": 10}})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 200, response.body
    tams.handler.provisioner.set_tick_interval.assert_called_once_with(
        POLL_ITEM["tick_schedule_name"], minutes=10
    )


def test_an_edit_that_keeps_the_interval_leaves_the_tick_alone(tams) -> None:
    _send(tams, {"config": {"completeAfterSeconds": 600}})
    assert tams.module.update_connector_config("connector-1").status_code == 200
    tams.handler.provisioner.set_tick_interval.assert_not_called()


def test_an_interval_out_of_range_is_refused(tams) -> None:
    _send(tams, {"config": {"pollIntervalMinutes": 0}})
    assert tams.module.update_connector_config("connector-1").status_code == 400
    tams.handler.provisioner.set_tick_interval.assert_not_called()


def test_a_failed_reschedule_puts_the_worker_settings_back(tams) -> None:
    tams.handler.provisioner.set_tick_interval.side_effect = [RuntimeError("throttled"), True]
    _send(tams, {"config": {"pollIntervalMinutes": 10}})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 502
    pushed = [c.args[1] for c in tams.worker_config.push_worker_config.call_args_list]
    assert pushed[-1].get("pollIntervalMinutes", 1) == 1
    tams.repository.update_connector.assert_not_called()


def _with_ingest_mode(tams, monkeypatch, *, webhook_state: str | None) -> None:
    """The shipped TAMS declaration, and a record in ``webhook_state``."""
    from connectors.domain.declaration import declaration_of

    declared = declaration_of(template("tams", "1.0.0"))
    tams.module.declaration_for = lambda item: declared
    monkeypatch.setattr(tams.module.webhook_flow, "hooks_available", lambda: True)
    record = {
        **POLL_ITEM,
        "config": {
            **POLL_ITEM["config"],
            "ingestMode": "poll",
            "reconcileIntervalMinutes": 5,
            # Webhook mode needs a write integration of its own.
            "writeIntegrationId": "int-write",
        },
    }
    if webhook_state:
        record["webhook"] = {"state": webhook_state, "attempt_id": "a1"}
    tams.repository.get_connector.return_value = record
    tams.repository.update_connector.side_effect = lambda tenant, cid, updates, user, **_kw: {
        **record,
        **updates,
    }


def test_asking_for_webhook_mode_leaves_the_tick_at_the_poll_interval(tams, monkeypatch) -> None:
    # The worker still polls until the activation commit moves the tick.
    _with_ingest_mode(tams, monkeypatch, webhook_state=None)
    _send(tams, {"config": {"ingestMode": "webhook"}})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 200, response.body
    tams.handler.provisioner.set_tick_interval.assert_not_called()


def test_a_reconcile_interval_edit_reschedules_a_committed_webhooks_tick(tams, monkeypatch) -> None:
    _with_ingest_mode(tams, monkeypatch, webhook_state="active")
    _send(tams, {"config": {"ingestMode": "webhook", "reconcileIntervalMinutes": 15}})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 200, response.body
    tams.handler.provisioner.set_tick_interval.assert_called_once_with(
        POLL_ITEM["tick_schedule_name"], minutes=15
    )


def test_a_reconcile_interval_edit_leaves_a_polling_connectors_tick_alone(
    tams, monkeypatch
) -> None:
    _with_ingest_mode(tams, monkeypatch, webhook_state="activation_failed")
    _send(tams, {"config": {"reconcileIntervalMinutes": 15}})

    assert tams.module.update_connector_config("connector-1").status_code == 200
    tams.handler.provisioner.set_tick_interval.assert_not_called()


def test_pausing_a_poll_connector_pauses_its_tick(tams) -> None:
    _send(tams, {"status": "inactive"})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 200, response.body
    tams.handler.provisioner.set_tick_schedule_enabled.assert_called_once_with(
        POLL_ITEM["tick_schedule_name"], enabled=False
    )


def test_a_tick_that_cannot_be_paused_leaves_the_connector_active(tams) -> None:
    """The record never says "paused" while the worker keeps ticking."""
    tams.handler.provisioner.set_tick_schedule_enabled.side_effect = RuntimeError("throttled")
    _send(tams, {"status": "inactive"})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 502, response.body
    assert "CONNECTOR_TRIGGER_FAILED" in response.body
    tams.repository.update_connector.assert_not_called()


def test_deleting_tears_down_the_tick_and_the_source_rows(tams) -> None:
    _send(tams, {"confirm": True})

    response = tams.module.delete_connector("connector-1")

    assert response.status_code == 200, response.body
    connector_id, resources = tams.handler.provisioner.deprovision_connector.call_args.args
    assert connector_id == "connector-1"
    assert resources["tickScheduleName"] == POLL_ITEM["tick_schedule_name"]
    assert resources["lambdaFunctionName"] == POLL_ITEM["lambda_function_name"]
    assert resources["sqsQueueUrl"] == ""
    tams.repository.delete_source_rows.assert_called_once_with("tenant-test", "connector-1")


def test_the_delete_event_names_what_the_connector_could_do(tams) -> None:
    _send(tams, {"confirm": True})
    tams.module.delete_connector("connector-1")

    detail_type, detail = tams.published[-1]
    assert detail_type == "ConnectorDeleted"
    assert detail["capabilities"] == [
        "notify",
        "poll",
        "publish_events",
        "read_range",
        "source_preview",
        "sources",
    ]
    assert detail["connector_id"] == "connector-1"


def test_what_the_teardown_could_not_delete_keeps_its_registry_row(tams) -> None:
    registry = MagicMock()
    tams.handler.provisioner.deprovision_connector.return_value = [
        ("lambda", POLL_ITEM["lambda_function_name"])
    ]
    _send(tams, {"confirm": True})
    with patch.object(tams.module, "_connector_registry", return_value=registry):
        assert tams.module.delete_connector("connector-1").status_code == 200

    removed = {c.kwargs["physical_id"] for c in registry.deregister.call_args_list}
    assert POLL_ITEM["lambda_function_name"] not in removed  # still there: the sweeper's
    assert f"/aws/lambda/{POLL_ITEM['lambda_function_name']}" in removed
    assert POLL_ITEM["tick_schedule_name"] in removed
    assert "ml-dev-connector-connecto-role" in removed


def test_a_failed_source_row_sweep_does_not_fail_the_delete(tams) -> None:
    tams.repository.delete_source_rows.side_effect = RuntimeError("throttled")
    _send(tams, {"confirm": True})
    assert tams.module.delete_connector("connector-1").status_code == 200


# --------------------------------------------------------------------------- #
# The integration a setting names must fit the declaration
# --------------------------------------------------------------------------- #


def test_the_named_integration_is_asked_about_as_this_tenant(tams) -> None:
    _send(tams, {"name": "Studio store", "connectorType": "tams", "config": {"integrationId": "i"}})

    tams.module.create_connector()

    tams.lookup.assert_called_once_with("tenant-test", "i")


def test_an_integration_of_another_provider_is_refused(tams) -> None:
    from connectors.domain.integration_fit import IntegrationFit

    tams.lookup.return_value = IntegrationFit(
        provider="openai",
        auth_method="oauth2_client_credentials",
        integration_type="storage_connector",
    )
    _send(tams, {"name": "Studio store", "connectorType": "tams", "config": {"integrationId": "i"}})

    response = tams.module.create_connector()

    assert response.status_code == 400, response.body
    error = json.loads(response.body)["error"]
    assert error["code"] == "INTEGRATION_MISMATCH"
    assert error["details"][0]["field"] == "integrationId"
    assert "'tams'" in error["message"] and "'openai'" in error["message"]
    tams.repository.create_connector.assert_not_called()
    tams.provision.assert_not_called()


def test_an_integration_with_another_auth_method_is_refused(tams) -> None:
    from connectors.domain.integration_fit import IntegrationFit

    tams.lookup.return_value = IntegrationFit(
        provider="tams", auth_method="api_key", integration_type="storage_connector"
    )
    _send(tams, {"name": "Studio store", "connectorType": "tams", "config": {"integrationId": "i"}})

    response = tams.module.create_connector()

    assert response.status_code == 400, response.body
    error = json.loads(response.body)["error"]
    assert error["code"] == "INTEGRATION_MISMATCH"
    assert "oauth2_client_credentials" in error["message"]


def test_a_missing_integration_is_refused_by_its_field(tams) -> None:
    # The route's own (flat-imported) exception class, as the module raises it.
    tams.lookup.side_effect = tams.module.IntegrationLookupError(
        "INTEGRATION_NOT_FOUND", "no such integration"
    )
    _send(tams, {"name": "Studio store", "connectorType": "tams", "config": {"integrationId": "i"}})

    response = tams.module.create_connector()

    assert response.status_code == 400, response.body
    error = json.loads(response.body)["error"]
    assert error["code"] == "INTEGRATION_NOT_FOUND"
    assert error["details"][0]["field"] == "integrationId"


def test_an_unanswered_lookup_refuses_the_create(tams) -> None:
    tams.lookup.side_effect = tams.module.IntegrationLookupUnavailable("timeout")
    _send(tams, {"name": "Studio store", "connectorType": "tams", "config": {"integrationId": "i"}})

    response = tams.module.create_connector()

    assert response.status_code == 503, response.body
    assert json.loads(response.body)["error"]["code"] == "INTEGRATIONS_UNAVAILABLE"
    tams.repository.create_connector.assert_not_called()


def test_a_settings_edit_that_keeps_the_integration_does_not_ask_again(tams) -> None:
    _send(tams, {"config": {"completeAfterSeconds": 600}})

    response = tams.module.update_connector_config("connector-1")

    assert response.status_code == 200, response.body
    tams.lookup.assert_not_called()


# --------------------------------------------------------------------------- #
# Declared integration checks on update (TAMS 1.0.0)
# --------------------------------------------------------------------------- #

WRITE_ITEM = {
    **POLL_ITEM,
    "deployed_version": "tams#1.0.0",
    "config": {
        "integrationId": "int-1",
        "completeAfterSeconds": 3600,
        "pollIntervalMinutes": 1,
        "createDerivedAssetSources": True,
        "writeIntegrationId": "int-write",
    },
}


@pytest.fixture
def checked(tams, monkeypatch):
    from connectors.domain.declaration import declaration_of

    declared = declaration_of(template("tams", "1.0.0"))
    tams.module.declaration_for = lambda item: declared
    tams.repository.get_connector.return_value = json.loads(json.dumps(WRITE_ITEM))
    tams.repository.update_connector.side_effect = lambda tenant, cid, updates, user, **_kw: {
        **WRITE_ITEM,
        **updates,
    }
    monkeypatch.setattr(tams.module, "refresh_connector_role_policy", MagicMock(return_value=True))
    return tams


def _update(connector_route, config: dict):
    _send(connector_route, {"config": config})
    return connector_route.module.update_connector_config("connector-1")


def test_the_read_integration_as_the_write_one_is_refused(checked) -> None:
    response = _update(checked, {"writeIntegrationId": "int-1"})

    assert response.status_code == 400, response.body
    error = json.loads(response.body)["error"]
    assert error["code"] == "WRITE_INTEGRATION_INVALID"
    assert error["details"][0] == {
        "field": "writeIntegrationId",
        "reason": "SAME_INTEGRATION",
        "message": "The write integration must be a different integration from integrationId",
    }
    checked.tester.assert_not_called()
    checked.repository.update_connector.assert_not_called()
    checked.worker_config.push_worker_config.assert_not_called()


def test_a_changed_write_integration_that_fails_its_test_is_refused(checked) -> None:
    checked.tester.return_value = SimpleNamespace(
        passed=False, reason="ENDPOINT_MISMATCH", message="another store"
    )

    response = _update(checked, {"writeIntegrationId": "int-other"})

    assert response.status_code == 400, response.body
    error = json.loads(response.body)["error"]
    assert error["details"][0]["reason"] == "ENDPOINT_MISMATCH"
    checked.tester.assert_called_once_with(
        "tenant-test", "int-other", {"purpose": "write", "sameEndpointAs": "int-1"}
    )
    checked.repository.update_connector.assert_not_called()


def test_a_changed_write_integration_that_passes_is_accepted(checked) -> None:
    response = _update(checked, {"writeIntegrationId": "int-other"})

    assert response.status_code == 200, response.body
    checked.tester.assert_called_once()


def test_turning_the_switch_on_tests_the_unchanged_write_integration(checked) -> None:
    switched_off = json.loads(json.dumps(WRITE_ITEM))
    switched_off["config"]["createDerivedAssetSources"] = False
    checked.repository.get_connector.return_value = switched_off
    response = _update(checked, {"createDerivedAssetSources": True})

    assert response.status_code == 200, response.body
    checked.tester.assert_called_once_with(
        "tenant-test", "int-write", {"purpose": "write", "sameEndpointAs": "int-1"}
    )


def test_a_poll_interval_edit_makes_no_connection_test(checked) -> None:
    response = _update(checked, {"pollIntervalMinutes": 5, "writeIntegrationId": "int-write"})

    assert response.status_code == 200, response.body
    checked.tester.assert_not_called()


def test_an_unanswered_connection_test_refuses_the_update(checked) -> None:
    checked.tester.side_effect = checked.module.IntegrationLookupUnavailable("HTTP 500")

    response = _update(checked, {"writeIntegrationId": "int-other"})

    assert response.status_code == 503, response.body
    assert json.loads(response.body)["error"]["code"] == "INTEGRATIONS_UNAVAILABLE"
    checked.repository.update_connector.assert_not_called()
