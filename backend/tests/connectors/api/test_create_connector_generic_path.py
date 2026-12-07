"""Every connector type is created and edited through one path.

``POST /connectors`` takes a type and its settings (``config``) and validates them against
the declaration of the type's newest version; nothing in the route knows a type's
settings. ``PATCH /connectors/{id}`` merges a settings patch over the stored settings,
validates the result against the version the connector runs, refuses a change to an
immutable setting, and applies the change to the worker before recording it.
"""

from __future__ import annotations

import copy
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import DEFAULT, MagicMock

import pytest

from tests._support.connector_templates import template, version_entry

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

S3_BODY = {
    "name": "Media",
    "connectorType": "s3",
    "config": {"bucketName": "media-bucket", "bucketRegion": "us-east-1"},
}
S3_DEFAULTS = {
    "uploadPermission": "read_only",
    "prefixFilter": {"include": [], "exclude": []},
    "dedupStrategy": "link_and_review",
}


class _FakeApp:
    def __init__(self, body: dict) -> None:
        self.current_event = SimpleNamespace(json_body=body)

    @staticmethod
    def _route(_path):
        return lambda function: function

    get = _route
    post = _route
    patch = _route
    delete = _route


@pytest.fixture
def route(monkeypatch):
    """The real create and update routes and the real provisioning flow over a mock
    repository."""
    for path in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
        monkeypatch.syspath_prepend(path)
    for name in ("CONFIG_TABLE", "AWS_ACCOUNT_ID"):
        monkeypatch.delenv(name, raising=False)

    from connectors.api import backlog, models
    from connectors.domain import (
        connectivity,
        declaration,
        deletion_disposition,
        external_id_rotation,
        naming,
        prefix_scope,
        satellite_mapping,
        worker_settings,
    )

    for name, module in {
        "backlog": backlog,
        "domain": sys.modules["connectors.domain"],
        "domain.connectivity": connectivity,
        "domain.declaration": declaration,
        "domain.deletion_disposition": deletion_disposition,
        "domain.external_id_rotation": external_id_rotation,
        "domain.naming": naming,
        "domain.prefix_scope": prefix_scope,
        "domain.satellite_mapping": satellite_mapping,
        "domain.worker_settings": worker_settings,
        "models": models,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    provisioner_module = ModuleType("provisioner")
    provisioner_module.ConnectorProvisioner = type("ConnectorProvisioner", (), {})
    provisioner_module.CONNECTOR_ROLE_BOUNDARY_ENV = "CONNECTOR_ROLE_BOUNDARY_ARN"
    monkeypatch.setitem(sys.modules, "provisioner", provisioner_module)

    worker_config = ModuleType("infra.worker_config")
    worker_config.push_worker_config = MagicMock(return_value=True)
    worker_config.set_worker_max_concurrency = MagicMock(return_value=True)
    worker_config.worker_variables = MagicMock(return_value={})
    monkeypatch.setitem(sys.modules, "infra.worker_config", worker_config)

    from connectors.domain.lifecycle_events import connector_event_detail

    # Lifecycle events go through main's transactional outbox: the route asks
    # ``handler.recording`` for a builder, the repository calls it with the record after
    # the write, and the route publishes what it built through ``connector_outbox``.
    # ``published`` collects ``(detail_type, detail)`` of every event the route publishes.
    published: list[tuple[str, dict]] = []

    def recording(detail_type, performed_by, *, extra=None):
        entries: list = []

        def record_events(after):
            detail = connector_event_detail(
                detail_type, after, performed_by=performed_by, extra=extra
            )
            entries[:] = [(detail_type, detail)]
            return list(entries)

        return record_events, entries

    def create_connector(tenant_id, data, user_id, *, record_events=None, **_kwargs):
        item = {
            "connector_id": "connector-1",
            "tenant_id": tenant_id,
            "name": data["name"],
            "connector_type": data["connector_type"],
            "status": "active",
            "config": data["config"],
        }
        if record_events:
            record_events(item)
        return item

    def apply_change(tenant_id, connector_id, changes, user_id, *, current=None, **kwargs):
        record_events = kwargs.get("record_events")
        if record_events:
            after = {"tenant_id": tenant_id, "connector_id": connector_id}
            record_events({**after, **(current or {}), **changes})
        return DEFAULT

    repository = MagicMock()
    repository.get_latest_version.return_value = version_entry("s3")
    repository.list_connectors.return_value = ([], None)
    repository.create_connector.side_effect = create_connector
    repository.apply_change.side_effect = apply_change
    handler = ModuleType("handler")
    handler.recording = recording
    handler.app = _FakeApp(S3_BODY)
    handler.idempotency = None
    handler.logger = MagicMock()
    handler.metrics = MagicMock()
    handler.provisioner = MagicMock()
    handler.repository = repository
    handler.tracer = SimpleNamespace(capture_method=lambda function: function)
    handler.CONNECTOR_PRESERVE_KEYS = frozenset({"config"})
    handler.config_of = worker_settings.config_of
    handler.declaration_for = lambda item: declaration.declaration_of(template("s3", "1.0.0"))
    handler._get_sqs_client = MagicMock()
    handler._parse_lambda_layers = MagicMock(return_value=[])
    handler._publish_event = MagicMock()
    handler._to_detail = MagicMock(return_value={"connectorId": "connector-1"})
    handler._to_summary = MagicMock()
    monkeypatch.setitem(sys.modules, "handler", handler)

    for name in (
        "provisioning_flow",
        "webhook_flow",
        "connectors.api.routes.manage_connectors",
    ):
        monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module("connectors.api.routes.manage_connectors")
    monkeypatch.setattr(
        module,
        "get_current_context",
        lambda: SimpleNamespace(tenant_id="tenant-test", user_id="user-test"),
    )
    monkeypatch.setattr(
        module.connector_outbox,
        "publish",
        MagicMock(side_effect=lambda entries: published.extend(entries) or 0),
    )
    flow = sys.modules["provisioning_flow"]
    monkeypatch.setattr(flow, "CONNECTORS_TABLE", "connectors")
    for name, value in {
        "EVENT_BUS_NAME": "bus",
        "ASSET_API_EXECUTE_ARN": "arn:aws:execute-api:us-east-1:1:api/v1/*/assets*",
    }.items():
        monkeypatch.setenv(name, value)
    handler.provisioner.account_id = "1"
    # The S3 provisioning flow is exercised in test_async_provisioning; here it is the
    # call the route makes once the settings are stored.
    provision = MagicMock()
    monkeypatch.setattr(module, "provision_connector_infrastructure", provision)
    # The integrations service's answer about an integration a setting names
    # (``integration_lookup.lookup_integration``): by default one that fits the TAMS
    # TAMS 1.0.0 declaration, so a poll-connector create goes through.
    from connectors.domain.integration_fit import IntegrationFit

    lookup = MagicMock(
        return_value=IntegrationFit(
            provider="tams",
            auth_method="oauth2_client_credentials",
            integration_type="storage_connector",
        )
    )
    monkeypatch.setattr(module, "lookup_integration", lookup)
    # The integrations service's connection test a declared integration check asks
    # (``integration_lookup.test_integration``): by default a pass.
    tester = MagicMock(return_value=SimpleNamespace(passed=True, reason="OK", message="ok"))
    monkeypatch.setattr(module, "test_integration", tester)
    return SimpleNamespace(
        module=module,
        repository=repository,
        handler=handler,
        worker_config=worker_config,
        provision=provision,
        lookup=lookup,
        tester=tester,
        published=published,
    )


def _create(route, body: dict):
    route.handler.app.current_event = SimpleNamespace(json_body=body)
    return route.module.create_connector()


def _error(response) -> dict:
    return json.loads(response.body)["error"]


# --------------------------------------------------------------------------- #
# POST /connectors
# --------------------------------------------------------------------------- #


def test_a_create_stores_the_declared_settings_with_their_defaults(route) -> None:
    response = _create(route, S3_BODY)

    assert response.status_code == 201, response.body
    _tenant, stored, _user = route.repository.create_connector.call_args.args
    assert stored == {
        "name": "Media",
        "description": None,
        "connector_type": "s3",
        "config": {**S3_BODY["config"], **S3_DEFAULTS},
    }


def test_a_created_connector_is_provisioned_and_announced(route) -> None:
    response = _create(route, S3_BODY)

    assert response.status_code == 201, response.body
    kwargs = route.provision.call_args.kwargs
    assert kwargs["connector_id"] == "connector-1"
    assert kwargs["item"]["config"] == {**S3_BODY["config"], **S3_DEFAULTS}
    ((detail_type, detail),) = route.published
    assert detail_type == "ConnectorCreated"
    assert detail["connectorId"] == "connector-1"
    assert detail["name"] == "Media"
    assert detail["connectorType"] == "s3"


def test_invalid_settings_are_refused_by_path_before_anything_exists(route) -> None:
    response = _create(
        route,
        {**S3_BODY, "config": {**S3_BODY["config"], "maxConcurrency": 1, "colour": "red"}},
    )

    assert response.status_code == 400
    error = _error(response)
    assert error["code"] == "INVALID_CONFIG"
    assert {d["field"] for d in error["details"]} == {"", "maxConcurrency"}
    route.repository.create_connector.assert_not_called()


def test_settings_too_large_for_a_worker_are_refused(route) -> None:
    oversized = {"bucketName": "media-bucket", "prefixFilter": {"exclude": ["p" * 40] * 90}}
    response = _create(route, {"name": "S3", "connectorType": "s3", "config": oversized})

    assert response.status_code == 400
    assert "at most 3000" in _error(response)["details"][0]["message"]
    route.repository.create_connector.assert_not_called()


def test_a_type_without_a_published_version_is_unknown(route) -> None:
    route.repository.get_latest_version.return_value = None

    response = _create(route, S3_BODY)

    assert response.status_code == 400
    assert _error(response)["code"] == "UNKNOWN_CONNECTOR_TYPE"
    route.repository.create_connector.assert_not_called()


def test_a_type_whose_newest_version_declares_nothing_cannot_be_created(route) -> None:
    route.repository.get_latest_version.return_value = version_entry(
        "s3", "1.0.0", template={"name": "s3-connector"}
    )

    response = _create(route, S3_BODY)

    assert response.status_code == 400
    assert _error(response)["code"] == "UNDECLARED_CONNECTOR_TYPE"
    route.repository.create_connector.assert_not_called()


def test_a_failed_provisioning_answers_with_its_classified_shape(route) -> None:
    flow = sys.modules["provisioning_flow"]

    def fail_after_the_announcement(**_kwargs):
        # The record (and its ConnectorCreated) committed before provisioning ran.
        assert [detail_type for detail_type, _ in route.published] == ["ConnectorCreated"]
        raise flow.ProvisioningFailedError("rolled back")

    route.provision.side_effect = fail_after_the_announcement

    response = _create(route, S3_BODY)

    assert response.status_code == 500
    assert _error(response)["code"] == "PROVISIONING_FAILED"
    route.provision.assert_called_once()
    # ConnectorCreated is recorded in the write that stored the record (the
    # transactional outbox), so it is published before provisioning runs; the failure
    # announces nothing further.
    assert [detail_type for detail_type, _ in route.published] == ["ConnectorCreated"]
    # The only direct publish is the retention evaluated at create (main's asset
    # versions, before provisioning runs); the failure itself announces nothing.
    assert [c.args[0] for c in route.handler._publish_event.call_args_list] in (
        [],
        ["ConnectorVersionRetentionChanged"],
    )


def test_an_s3_connector_cannot_overlap_another_on_its_bucket(route) -> None:
    route.repository.get_latest_version.return_value = version_entry("s3")
    route.repository.list_connectors.return_value = (
        [
            {
                "connector_id": "other",
                "name": "Archive",
                "status": "active",
                "config": {"bucketName": "media-bucket", "prefix": "media/"},
            }
        ],
        None,
    )

    response = _create(
        route,
        {
            "name": "S3",
            "connectorType": "s3",
            "config": {"bucketName": "media-bucket", "prefix": "media/clips/"},
        },
    )

    assert response.status_code == 409
    error = _error(response)
    assert error["code"] == "CONNECTOR_OVERLAP"
    assert error["details"][0]["field"] == "prefix"
    route.repository.create_connector.assert_not_called()


# --------------------------------------------------------------------------- #
# PATCH /connectors/{id}
# --------------------------------------------------------------------------- #

STORED_S3 = {
    "connector_id": "connector-1",
    "connector_type": "s3",
    "status": "active",
    "deployed_version": "s3#1.0.0",
    "lambda_function_name": "fn",
    "config": {
        **S3_BODY["config"],
        **S3_DEFAULTS,
        "prefixFilter": {"include": ["media/"], "exclude": []},
        "maxConcurrency": 4,
    },
}


def _patch(route, body: dict, current: dict | None = None):
    route.handler.app.current_event = SimpleNamespace(json_body=body)
    route.repository.get_connector.return_value = copy.deepcopy(current or STORED_S3)
    route.repository.update_connector.return_value = {"connector_id": "connector-1"}
    return route.module.update_connector_config("connector-1")


def _written(route) -> dict:
    (_tenant, _connector, updates, _user) = route.repository.update_connector.call_args.args
    return updates


def test_a_settings_patch_is_merged_over_the_stored_settings(route) -> None:
    response = _patch(
        route, {"config": {"prefixFilter": {"exclude": ["*.tmp"]}, "dedupStrategy": "prevent"}}
    )

    assert response.status_code == 200, response.body
    assert _written(route) == {
        "config": {
            **STORED_S3["config"],
            "prefixFilter": {"include": ["media/"], "exclude": ["*.tmp"]},
            "dedupStrategy": "prevent",
        }
    }


def test_the_worker_gets_the_change_before_the_record_does(route) -> None:
    order: list[str] = []
    route.worker_config.push_worker_config.side_effect = lambda item, config: order.append("push")
    route.repository.update_connector.side_effect = lambda *a, **_kw: (
        order.append("record") or {"connector_id": "connector-1"}
    )

    _patch(route, {"config": {"dedupStrategy": "prevent"}})

    assert order == ["push", "record"]
    pushed = route.worker_config.push_worker_config.call_args.args[1]
    assert pushed["dedupStrategy"] == "prevent"


def test_a_change_the_worker_cannot_take_is_not_recorded(route) -> None:
    route.worker_config.push_worker_config.side_effect = RuntimeError("throttled")

    response = _patch(route, {"config": {"dedupStrategy": "prevent"}})

    assert response.status_code == 502
    assert _error(response)["code"] == "WORKER_UPDATE_FAILED"
    route.repository.update_connector.assert_not_called()


def test_a_change_too_large_for_the_workers_environment_is_a_settings_refusal(route) -> None:
    # The push checks the worker's WHOLE environment before writing it; that refusal
    # is the person's to fix, so it reads as invalid settings, not a failed worker.
    route.worker_config.push_worker_config.side_effect = route.module.ConfigInvalid(
        [{"path": "", "message": "the worker's environment would be 4200 bytes"}]
    )

    response = _patch(route, {"config": {"dedupStrategy": "prevent"}})

    assert response.status_code == 400
    assert _error(response)["code"] == "INVALID_CONFIG"
    route.repository.update_connector.assert_not_called()


def test_a_null_resets_a_setting_to_its_default(route) -> None:
    current = copy.deepcopy(STORED_S3)
    current["config"]["dedupStrategy"] = "prevent"
    _patch(route, {"config": {"dedupStrategy": None, "maxConcurrency": None}}, current=current)

    written = _written(route)["config"]
    assert written["dedupStrategy"] == "link_and_review"
    assert "maxConcurrency" not in written
    assert written["bucketName"] == "media-bucket"


def test_an_immutable_setting_cannot_change(route) -> None:
    response = _patch(route, {"config": {"bucketName": "other-bucket"}})

    assert response.status_code == 400
    error = _error(response)
    assert error["code"] == "IMMUTABLE_SETTING"
    assert error["details"] == [
        {"field": "bucketName", "message": "fixed when the connector was created"}
    ]
    route.worker_config.push_worker_config.assert_not_called()
    route.repository.update_connector.assert_not_called()


def test_a_patch_cannot_leave_settings_create_would_refuse(route) -> None:
    response = _patch(route, {"config": {"maxConcurrency": 1}})

    assert response.status_code == 400
    assert _error(response)["details"][0]["field"] == "maxConcurrency"
    route.repository.update_connector.assert_not_called()


def test_a_patch_that_changes_nothing_records_nothing(route) -> None:
    response = _patch(route, {"config": {"dedupStrategy": "link_and_review"}})

    assert response.status_code == 200
    route.worker_config.push_worker_config.assert_not_called()
    route.repository.update_connector.assert_not_called()


def test_a_connector_on_an_undeclared_version_cannot_change_its_settings(
    route, monkeypatch
) -> None:
    monkeypatch.setattr(
        route.module,
        "declaration_for",
        lambda item: sys.modules["domain.declaration"].ConnectorDeclaration(),
    )

    response = _patch(route, {"config": {"dedupStrategy": "prevent"}})

    assert response.status_code == 409
    assert _error(response)["code"] == "UNDECLARED_VERSION"


def test_platform_settings_are_applied_when_they_change(route, monkeypatch) -> None:
    monkeypatch.setenv("SYNC_LAMBDA_ARN", "arn:aws:lambda:us-east-1:1:function:sync")
    monkeypatch.setenv("SCHEDULER_ROLE_ARN", "arn:aws:iam::1:role/scheduler")
    stored_s3 = {
        "connector_id": "connector-1",
        "connector_type": "s3",
        "status": "active",
        "deployed_version": "s3#1.0.0",
        "lambda_function_name": "fn",
        "event_source_mapping_uuid": "esm-1",
        "config": {
            "bucketName": "media-bucket",
            "uploadPermission": "read_only",
            "prefixFilter": {"include": [], "exclude": []},
            "dedupStrategy": "link_and_review",
        },
    }
    flow = sys.modules["provisioning_flow"]
    calls: list = []
    route.module.apply_full_sync_schedule = lambda **kwargs: calls.append(kwargs)

    response = _patch(
        route,
        {"config": {"maxConcurrency": 8, "fullSyncSchedule": "0 3 * * ? *"}},
        current=stored_s3,
    )

    assert response.status_code == 200, response.body
    route.worker_config.set_worker_max_concurrency.assert_called_once()
    assert route.worker_config.set_worker_max_concurrency.call_args.args[1] == 8
    assert calls == [
        {
            "tenant_id": "tenant-test",
            "connector_id": "connector-1",
            "bucket_name": "media-bucket",
            "schedule": "0 3 * * ? *",
            "user_id": "user-test",
        }
    ]
    assert flow is not None


def _stored_s3() -> dict:
    return {
        "connector_id": "connector-1",
        "connector_type": "s3",
        "status": "active",
        "deployed_version": "s3#1.0.0",
        "lambda_function_name": "fn",
        "event_source_mapping_uuid": "esm-1",
        "config": {
            "bucketName": "media-bucket",
            "uploadPermission": "read_only",
            "prefixFilter": {"include": [], "exclude": []},
            "dedupStrategy": "link_and_review",
            "maxConcurrency": 4,
        },
    }


def test_a_failed_platform_setting_puts_the_worker_back(route) -> None:
    """All or nothing: the worker took the new settings, the concurrency change failed,
    so the worker gets its previous settings back and nothing is recorded."""
    route.worker_config.set_worker_max_concurrency.side_effect = [RuntimeError("throttled"), True]

    response = _patch(route, {"config": {"maxConcurrency": 8}}, current=_stored_s3())

    assert response.status_code == 502
    pushes = [c.args[1] for c in route.worker_config.push_worker_config.call_args_list]
    assert [p["maxConcurrency"] for p in pushes] == [8, 4]
    caps = [c.args[1] for c in route.worker_config.set_worker_max_concurrency.call_args_list]
    assert caps == [8, 4]
    route.repository.update_connector.assert_not_called()


def test_a_prefix_filter_change_refilters_the_connector_routes(route) -> None:
    """Main's re-filter in the settings model: the route (classic rule or EventsV2
    subscribers) matches by bucket and prefix, so a route-field change moves it."""
    stored = {
        **_stored_s3(),
        "event_bridge_rule_name": "",
        "event_bridge_subscriber_arns": "arn:aws:events:us-east-1:1:subscriber/s/x",
    }
    response = _patch(
        route, {"config": {"prefixFilter": {"include": ["media/"], "exclude": []}}}, current=stored
    )

    assert response.status_code == 200, response.body
    route.handler.provisioner.update_connector_filter.assert_called_once_with(
        rule_name="",
        bucket_name="media-bucket",
        prefix=None,
        subscriber_arns="arn:aws:events:us-east-1:1:subscriber/s/x",
        part_ingest=False,
    )


def test_a_change_that_is_not_a_route_field_does_not_refilter(route) -> None:
    stored = {
        **_stored_s3(),
        "event_bridge_subscriber_arns": "arn:aws:events:us-east-1:1:subscriber/s/x",
    }
    response = _patch(route, {"config": {"maxConcurrency": 8}}, current=stored)

    assert response.status_code == 200, response.body
    route.handler.provisioner.update_connector_filter.assert_not_called()


def test_a_schedule_this_deployment_cannot_run_changes_nothing(route, monkeypatch) -> None:
    monkeypatch.delenv("SYNC_LAMBDA_ARN", raising=False)

    response = _patch(route, {"config": {"fullSyncSchedule": "0 3 * * ? *"}}, current=_stored_s3())

    assert response.status_code == 502
    route.worker_config.push_worker_config.assert_not_called()
    route.repository.update_connector.assert_not_called()


# --------------------------------------------------------------------------- #
# Declared integration checks on create
# --------------------------------------------------------------------------- #

TAMS_WRITE_BODY = {
    "name": "Studio store",
    "connectorType": "tams",
    "config": {
        "integrationId": "int-read",
        "createDerivedAssetSources": True,
        "writeIntegrationId": "int-write",
    },
}


@pytest.fixture
def checked(route):
    """A type whose newest version declares a check on its write integration."""
    route.repository.get_latest_version.return_value = version_entry("tams", "1.0.0")
    return route


def test_a_missing_checked_integration_is_refused_and_nothing_exists(checked) -> None:
    body = copy.deepcopy(TAMS_WRITE_BODY)
    del body["config"]["writeIntegrationId"]

    response = _create(checked, body)

    assert response.status_code == 400, response.body
    error = _error(response)
    assert error["code"] == "WRITE_INTEGRATION_INVALID"
    assert error["details"] == [
        {
            "field": "writeIntegrationId",
            "reason": "MISSING",
            "message": "A write integration is required when this option is on",
        }
    ]
    checked.tester.assert_not_called()
    checked.repository.create_connector.assert_not_called()
    checked.provision.assert_not_called()


def test_a_failing_connection_test_refuses_the_create_with_its_reason(checked) -> None:
    checked.tester.return_value = SimpleNamespace(
        passed=False, reason="SCOPE_MISSING", message="The granted scopes lack tams-api/write"
    )

    response = _create(checked, TAMS_WRITE_BODY)

    assert response.status_code == 400, response.body
    error = _error(response)
    assert error["code"] == "WRITE_INTEGRATION_INVALID"
    assert error["details"][0]["field"] == "writeIntegrationId"
    assert error["details"][0]["reason"] == "SCOPE_MISSING"
    assert "tams-api/write" in error["message"]
    checked.tester.assert_called_once_with(
        "tenant-test", "int-write", {"purpose": "write", "sameEndpointAs": "int-read"}
    )
    checked.repository.create_connector.assert_not_called()


def test_a_passing_connection_test_creates(checked) -> None:
    response = _create(checked, TAMS_WRITE_BODY)

    assert response.status_code == 201, response.body
    checked.tester.assert_called_once()
    checked.provision.assert_called_once()


def test_an_unanswered_connection_test_refuses_the_create(checked) -> None:
    checked.tester.side_effect = checked.module.IntegrationLookupUnavailable("timeout")

    response = _create(checked, TAMS_WRITE_BODY)

    assert response.status_code == 503, response.body
    assert _error(response)["code"] == "INTEGRATIONS_UNAVAILABLE"
    checked.repository.create_connector.assert_not_called()


def test_a_type_without_checks_makes_no_connection_test(route) -> None:
    assert _create(route, S3_BODY).status_code == 201
    route.tester.assert_not_called()
