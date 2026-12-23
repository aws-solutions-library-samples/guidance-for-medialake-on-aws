"""What the platform does for a Box connector: its declaration, the create and change rules
(webhook mode, a versioned target), the worker's environment, the folder rules where a
folder is watched, and the picker's ``parent``."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from connectors.domain.declaration import declaration_of
from connectors.domain.sync_engine import WORKER, platform_schedules_sync, sync_engine
from tests._support.connector_templates import template, version_entry
from tests.connectors.api.test_create_connector_generic_path import route  # noqa: F401
from tests.connectors.api.test_manage_sources import api  # noqa: F401

BOX_CONFIG = {"integrationId": "int-1"}


def error(response) -> dict:
    return json.loads(response.body)["error"]


def test_the_shipped_template_is_a_strict_declaration():
    declaration = declaration_of(template("box", "2.0.0"), strict=True)
    assert declaration.declared and declaration.supports("poll") and declaration.supports("sync")
    assert sync_engine(declaration) == WORKER
    assert not platform_schedules_sync(declaration)  # the worker keeps its own schedule
    assert platform_schedules_sync(declaration_of(template("s3", "1.0.0")))
    copy, report = declaration.functions
    assert copy.memory_mb >= 1536 and copy.max_concurrency({"maxCopyRuns": 8}) == 8
    assert report.name == "report" and report.queue_url_variable == "REPORT_QUEUE_URL"
    assert report.max_concurrency({"maxCopyRuns": 8}) == 2  # a fixed cap, not a setting
    # E21: a landing bucket of its own, run by the published S3 package; no copy target.
    assert declaration.landing_bucket.ingest_connector == "s3"
    assert declaration.landing_bucket.ingest_version == "1.1.0"
    assert declaration.source_storage.provider == "box" and declaration.setup is None
    config = declaration.validate_config(BOX_CONFIG)
    assert config["ingestMode"] == "poll" and config["fullSyncSchedule"] == "off"


def test_the_removed_settings_are_refused_as_unknown():
    from connectors.domain.declaration import ConfigInvalid

    declaration = declaration_of(template("box", "2.0.0"), strict=True)
    for removed in ("destinationConnectorId", "destinationPrefix"):
        with pytest.raises(ConfigInvalid):
            declaration.validate_config({**BOX_CONFIG, removed: "x"})
    assert "copy_target" not in declaration.as_wire()
    assert "copyTarget" not in declaration.as_wire()


def test_the_box_type_has_its_endpoint_by_ingest_mode_not_at_create():
    """E20: a landing type without ``setup`` follows the store-webhook lifecycle."""
    from connectors.domain.declaration import endpoint_made_at_create, uses_store_webhook

    declaration = declaration_of(template("box", "2.0.0"), strict=True)
    assert endpoint_made_at_create(declaration) is False
    assert uses_store_webhook(declaration) is True


def _create(route, monkeypatch=None, **config):  # noqa: F811
    from connectors.domain.integration_fit import IntegrationFit

    route.lookup.return_value = IntegrationFit(
        provider="box",
        auth_method="oauth2_authorization_code",
        integration_type="storage_connector",
    )
    route.repository.get_latest_version.return_value = version_entry("box")
    route.handler.app.current_event = MagicMock(
        json_body={"name": "Box", "connectorType": "box", "config": {**BOX_CONFIG, **config}}
    )
    return route.module.create_connector()


def test_a_box_connector_is_created_with_no_target_to_check(route):  # noqa: F811
    response = _create(route)
    assert response.status_code == 202, response.body
    extra = route.repository.create_connector.call_args.kwargs["extra_fields"]
    assert not [name for name in extra if "copy_target" in name]
    assert extra["source_storage"] == {"provider": "box"}
    stored = route.repository.create_connector.call_args.args[1]["config"]
    assert stored["integrationId"] == "int-1"
    assert not [name for name in stored if name.startswith("destination")]


def test_the_removed_settings_are_refused_on_create(route):  # noqa: F811
    response = _create(route, destinationConnectorId="s3-1", destinationPrefix="p/")
    assert response.status_code == 400
    route.repository.create_connector.assert_not_called()


def _webhook_ready(route, monkeypatch, available=True):  # noqa: F811
    monkeypatch.setattr(route.module.webhook_flow, "hooks_available", lambda: available)


def test_webhook_mode_is_created_after_the_integration_is_checked_for_a_signing_key(
    route,  # noqa: F811
    monkeypatch,
):
    _webhook_ready(route, monkeypatch)
    response = _create(route, ingestMode="webhook")
    assert response.status_code == 202, response.body
    purposes = [call.args[2]["purpose"] for call in route.tester.call_args_list]
    assert purposes == ["read", "webhook_signing"]
    assert route.repository.create_connector.call_args.args[1]["config"]["ingestMode"] == "webhook"


def test_poll_mode_asks_for_no_signing_key(route, monkeypatch):  # noqa: F811
    _webhook_ready(route, monkeypatch)
    assert _create(route).status_code == 202
    assert [call.args[2]["purpose"] for call in route.tester.call_args_list] == ["read"]


@pytest.mark.parametrize(
    ("reason", "text"),
    [("WEBHOOK_KEY_MISSING", "no webhook signing key"), ("SCOPE_MISSING", "manage_webhook")],
)
def test_webhook_mode_is_refused_without_a_key_on_the_integration(
    route,  # noqa: F811
    monkeypatch,
    reason,
    text,  # noqa: F811
):
    _webhook_ready(route, monkeypatch)

    def fail(tenant, integration, expect):
        if expect["purpose"] == "webhook_signing":
            return SimpleNamespace(passed=False, reason=reason, message=text)
        return SimpleNamespace(passed=True, reason="OK", message="ok")

    route.tester.side_effect = fail
    response = _create(route, ingestMode="webhook")
    assert response.status_code == 400
    assert error(response)["code"] == "WEBHOOK_INTEGRATION_INVALID"
    (detail,) = error(response)["details"]
    assert detail["field"] == "integrationId" and detail["reason"] == reason
    assert "webhook integration failed its connection test" in detail["message"]
    route.repository.create_connector.assert_not_called()


def test_webhook_mode_is_refused_when_the_deployment_has_no_hooks_api(route, monkeypatch):  # noqa: F811
    _webhook_ready(route, monkeypatch, available=False)
    response = _create(route, ingestMode="webhook")
    assert response.status_code == 503
    assert error(response)["code"] == "WEBHOOKS_UNAVAILABLE"


def test_switching_a_box_connector_to_webhook_mode_checks_the_key_then(route):  # noqa: F811
    from connectors.domain.integration_checks import due_checks

    declaration = declaration_of(template("box", "2.0.0"), strict=True)
    before = declaration.validate_config(BOX_CONFIG)
    after = {**before, "ingestMode": "webhook"}
    assert [d.check.purpose for d in due_checks(declaration, before, before)] == []
    assert [d.check.purpose for d in due_checks(declaration, before, after)] == ["webhook_signing"]
    assert [d.check.purpose for d in due_checks(declaration, None, after)] == [
        "read",
        "webhook_signing",
    ]
    assert due_checks(declaration, after, {**after, "pollIntervalMinutes": 3}) == []


def test_the_box_declaration_names_its_endpoint_profile_and_where_its_keys_are():
    declaration = declaration_of(template("box", "2.0.0"), strict=True)
    assert declaration.supports("notify")
    assert declaration.webhook.profile == "box"
    assert declaration.webhook.keys_on_integration
    assert declaration.webhook.signing_keys_from == "integrationId"


def test_the_workers_environment_has_no_copy_target_variables():
    from connectors.infra import connector_plans

    spec = SimpleNamespace(
        connector_id="c-1",
        tenant_id="t-1",
        state_pk="pk",
        connectors_table="tbl",
        platform_api_base_url="https://api",
        deployed_version="box#2.0.0",
        connector_config=BOX_CONFIG,
        event_bus_name="",
        published_detail_types=(),
    )
    prov = SimpleNamespace(deployment_name="dep")
    variables = connector_plans.poll_worker_environment(spec, prov)
    assert "COPY_TARGET_BUCKET" not in variables and "COPY_TARGET_PREFIX" not in variables
    assert not hasattr(connector_plans.PollWorkerSpec, "copy_bucket")


# ------------------------------------------------------------------- the folder rules


def test_the_picker_forwards_its_parent(api):  # noqa: F811
    api.invoke.return_value = {"items": [], "nextCursor": None}
    api.event.query = {"parent": "10"}
    api.module.list_available_sources("c1")
    assert api.invoke.call_args.args[2]["parent"] == "10"
    api.event.query = {"parent": "x" * 200}
    assert api.module.list_available_sources("c1").status_code == 400


BOX = {
    "connector_id": "c1",
    "tenant_id": "t1",
    "connector_type": "box",
    "status": "active",
    "deployed_version": "box#2.0.0",
    "lambda_function_name": "ml-dev-connector-c1-poll",
    "config": {"integrationId": "int-1"},
}


def _box_account(api, *, peers=(), placed=("10",)):  # noqa: F811
    """A Box connector watching folder 11 inside 10, beside ``peers`` (connector id, ref,
    ancestors) on the same integration."""
    api.repository.get_connector.return_value = dict(BOX)
    api.repository.list_connectors.return_value = (
        [dict(BOX)] + [{**BOX, "connector_id": cid} for cid, _r, _a in peers],
        None,
    )

    def sources(tenant, connector_id):
        rows = [(cid, r, a) for cid, r, a in peers if cid == connector_id]
        return [({"source_ref": r, "status": "watching"}, {"ancestors": a}) for _c, r, a in rows]

    api.repository.list_sources.side_effect = sources
    api.invoke.return_value = {"sourceRef": "11", "watchable": True, "ancestors": list(placed)}


def _watch(api, ref="11"):  # noqa: F811
    api.event.body = json.dumps({})
    return api.module.watch_source("c1", ref)


def test_a_box_folder_is_placed_by_the_worker_before_it_is_watched(api):  # noqa: F811
    _box_account(api)
    response = _watch(api)
    assert response.status_code == 200, response.body
    first = api.invoke.call_args_list[0]
    assert first.args[1] == "check_watchable" and first.args[2] == {"sourceRef": "11"}
    api.repository.watch_source.assert_called_once()


def test_a_folder_inside_one_watched_by_another_connector_is_refused(api):  # noqa: F811
    _box_account(api, peers=[("c2", "10", [])])
    response = _watch(api)
    assert response.status_code == 409
    assert error(response)["code"] == "FOLDER_OVERLAP"
    api.repository.watch_source.assert_not_called()


def test_a_folder_around_one_watched_by_another_connector_is_refused(api):  # noqa: F811
    _box_account(api, peers=[("c2", "12", ["11"])], placed=())
    assert error(_watch(api))["code"] == "FOLDER_OVERLAP"


def test_a_peer_on_another_integration_does_not_count(api):  # noqa: F811
    _box_account(api, peers=[("c2", "10", [])])
    other = {**BOX, "connector_id": "c2", "config": {"integrationId": "int-2"}}
    api.repository.list_connectors.return_value = ([dict(BOX), other], None)
    assert _watch(api).status_code == 200


def test_the_whole_account_is_watched_when_no_folder_is(api):  # noqa: F811
    _box_account(api, placed=())
    response = _watch(api, "0")
    assert response.status_code == 200, response.body
    assert api.invoke.call_args_list[0].args[2] == {"sourceRef": "0"}
    api.repository.watch_source.assert_called_once()


def test_the_whole_account_is_refused_beside_a_watched_folder(api):  # noqa: F811
    _box_account(api, peers=[("c2", "10", [])], placed=())
    response = _watch(api, "0")
    assert response.status_code == 409 and error(response)["code"] == "ROOT_WATCH_OVERLAP"
    api.repository.watch_source.assert_not_called()


def test_a_folder_is_refused_while_the_whole_account_is_watched(api):  # noqa: F811
    _box_account(api, peers=[("c2", "0", [])])
    response = _watch(api)
    assert response.status_code == 409 and error(response)["code"] == "ROOT_WATCHED"
    api.repository.watch_source.assert_not_called()


def test_a_folder_the_worker_cannot_place_is_not_watched(api):  # noqa: F811
    from infra.worker_dispatch import WorkerCallFailed

    _box_account(api)
    api.invoke.side_effect = WorkerCallFailed(409, "SOURCE_IN_TRASH", "in the trash")
    response = _watch(api, "12")
    assert response.status_code == 409 and error(response)["code"] == "SOURCE_IN_TRASH"
    api.repository.watch_source.assert_not_called()


def test_an_answer_without_ancestors_fails_closed(api):  # noqa: F811
    _box_account(api)
    api.invoke.return_value = {"watchable": True}
    assert _watch(api).status_code == 502


def test_other_connector_types_are_not_asked(api):  # noqa: F811
    api.repository.get_connector.return_value = {
        "connector_id": "c1",
        "tenant_id": "t1",
        "connector_type": "tams",
        "deployed_version": "tams#1.0.0",
        "config": {},
    }
    api.invoke.return_value = None
    _watch(api, "0b9a6c1e-5d4f-4c33-9a3e-8a1f2b3c4d5e")
    assert [call.args[1] for call in api.invoke.call_args_list] == ["observe"]
    api.repository.list_connectors.assert_not_called()
