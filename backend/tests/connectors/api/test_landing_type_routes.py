"""Create, update and test routes for a type with a landing bucket and a customer setup.

``fake-landing`` is a throwaway declaration (``tests/_support/fake_landing.py``): the routes
decide by what a declaration and a record say, never by a type name.

* the version policy is judged by the declaration (``version_policy_refusal``);
* ``source_storage`` is resolved from the settings at create and again when they change;
* the settings ``setup.outputs`` names are not required at create, and may be set later
  while the connector is ``awaiting_setup`` or ``active``;
* the connectivity test of a ``setup`` type is its setup check, read-only; S3's test stays
  for a connector on a customer's S3 bucket.
"""

from __future__ import annotations

import copy
import json
from unittest.mock import MagicMock

import pytest

from tests._support import fake_landing
from tests.connectors.api.test_create_connector_generic_path import (  # noqa: F401
    S3_BODY,
    STORED_S3,
    _create,
    _error,
    _patch,
    _written,
    route,
)

BODY = {
    "name": "Landing",
    "connectorType": fake_landing.FAKE_TYPE,
    "config": {"sourceBucket": "their-bucket", "projectId": "proj-1"},
}
RETENTION = {"mode": "fixed", "maxVersions": 3}

STORED = {
    "connector_id": "connector-1",
    "connector_type": fake_landing.FAKE_TYPE,
    "status": "awaiting_setup",
    "deployed_version": "fake-landing#1.0.0",
    "lambda_function_name": "fn",
    "config": {"sourceBucket": "their-bucket", "projectId": "proj-1"},
    "source_storage": {"provider": "gcs", "bucket": "their-bucket", "account": "proj-1"},
}


@pytest.fixture
def landing(route, monkeypatch):  # noqa: F811
    """The routes of the generic-path tests, serving ``fake-landing``."""
    declaration = fake_landing.declaration()
    entry = MagicMock(
        connector_type=fake_landing.FAKE_TYPE,
        version="1.0.0",
        status="available",
        template=fake_landing.TEMPLATE,
    )
    route.repository.get_latest_version.return_value = entry
    monkeypatch.setattr(route.module, "declaration_for", lambda _item: declaration)
    # The provisioning plan of a landing type belongs to the provisioner, not to these routes.
    monkeypatch.setattr(route.module, "plan_keys_for", lambda _declaration: ())
    route.declaration = declaration
    return route


def _stored(**changes) -> dict:
    stored = copy.deepcopy(STORED)
    stored.update(changes)
    return stored


# ------------------------------------------------------------------ POST /connectors


class TestCreateOutputsAndSource:
    def test_the_settings_the_customer_types_back_are_not_required_at_create(self, landing):
        response = _create(landing, BODY)

        assert response.status_code == 202, response.body
        _tenant, stored, _user = landing.repository.create_connector.call_args.args
        assert stored["config"] == {"sourceBucket": "their-bucket", "projectId": "proj-1"}

    def test_a_setting_that_is_not_an_output_is_still_required(self, landing):
        response = _create(landing, {**BODY, "config": {"projectId": "proj-1"}})

        assert response.status_code == 400
        assert _error(response)["code"] == "INVALID_CONFIG"
        landing.repository.create_connector.assert_not_called()

    def test_an_output_may_still_be_given_at_create(self, landing):
        config = {**BODY["config"], "clientId": "c-1", "audience": "a-1"}

        response = _create(landing, {**BODY, "config": config})

        assert response.status_code == 202, response.body
        assert landing.repository.create_connector.call_args.args[1]["config"] == config

    def test_the_record_carries_the_resolved_source_storage(self, landing):
        _create(landing, BODY)

        fields = landing.repository.create_connector.call_args.kwargs["extra_fields"]
        assert fields["source_storage"] == {
            "provider": "gcs",
            "bucket": "their-bucket",
            "account": "proj-1",
        }

    def test_the_first_lifecycle_event_carries_it(self, landing):
        _create(landing, BODY)

        ((detail_type, detail),) = landing.published
        assert detail_type == "ConnectorCreated"
        assert detail["source_storage"] == {
            "provider": "gcs",
            "bucket": "their-bucket",
            "account": "proj-1",
        }

    def test_a_type_that_declares_no_source_storage_stores_none(self, route):  # noqa: F811
        response = _create(route, S3_BODY)

        assert response.status_code == 202
        fields = route.repository.create_connector.call_args.kwargs["extra_fields"]
        assert "source_storage" not in fields


class TestCreateVersionPolicy:
    def test_version_retention_follows_the_declaration_of_the_type(self, landing):
        """A landing type has S3 storage: it keeps a version policy."""
        response = _create(landing, {**BODY, "versionRetention": RETENTION})

        assert response.status_code == 202, response.body
        stored = landing.repository.create_connector.call_args.args[1]
        assert stored["version_retention"] == {"mode": "fixed", "maxVersions": 3}

    def test_import_history_is_refused_for_a_landing_bucket(self, landing):
        response = _create(landing, {**BODY, "importHistory": True})

        assert response.status_code == 400
        assert _error(response)["code"] == "VERSION_POLICY_NOT_APPLICABLE"
        landing.repository.create_connector.assert_not_called()

    def test_a_type_with_no_s3_storage_refuses_version_retention(self, landing, monkeypatch):
        no_storage = fake_landing.declaration_without_blocks()
        monkeypatch.setattr(landing.module, "declaration_of", lambda _t: no_storage)

        response = _create(landing, {**BODY, "versionRetention": RETENTION})

        assert response.status_code == 400
        assert _error(response)["code"] == "VERSION_POLICY_NOT_APPLICABLE"
        landing.repository.create_connector.assert_not_called()

    def test_a_type_with_no_s3_storage_refuses_import_history(self, landing, monkeypatch):
        monkeypatch.setattr(
            landing.module, "declaration_of", lambda _t: fake_landing.declaration_without_blocks()
        )

        response = _create(landing, {**BODY, "importHistory": True})

        assert response.status_code == 400
        assert _error(response)["code"] == "VERSION_POLICY_NOT_APPLICABLE"

    def test_a_type_with_no_s3_storage_takes_a_create_without_a_policy(self, landing, monkeypatch):
        monkeypatch.setattr(
            landing.module, "declaration_of", lambda _t: fake_landing.declaration_without_blocks()
        )

        config = {**BODY["config"], "clientId": "c-1", "audience": "a-1"}

        assert _create(landing, {**BODY, "config": config}).status_code == 202

    def test_an_s3_bucket_type_takes_both_as_before(self, route):  # noqa: F811
        response = _create(route, {**S3_BODY, "versionRetention": RETENTION, "importHistory": True})

        assert response.status_code == 202, response.body


# ------------------------------------------------------------------ PATCH /connectors


class TestUpdate:
    def test_an_awaiting_connector_takes_its_outputs_later(self, landing):
        response = _patch(
            landing,
            {"config": {"clientId": "c-1", "audience": "a-1"}},
            current=_stored(),
        )

        assert response.status_code == 200, response.body
        assert _written(landing)["config"] == {
            "sourceBucket": "their-bucket",
            "projectId": "proj-1",
            "clientId": "c-1",
            "audience": "a-1",
        }

    def test_an_awaiting_connector_may_change_another_setting_with_outputs_unset(self, landing):
        response = _patch(landing, {"config": {"note": "hello"}}, current=_stored())

        assert response.status_code == 200, response.body
        assert _written(landing)["config"]["note"] == "hello"

    def test_an_active_connector_without_outputs_may_set_them(self, landing):
        response = _patch(
            landing,
            {"config": {"clientId": "c-1", "audience": "a-1"}},
            current=_stored(status="active"),
        )

        assert response.status_code == 200, response.body

    @pytest.mark.parametrize("status", ["error", "inactive"])
    def test_a_connector_in_another_status_must_still_satisfy_the_form(self, landing, status):
        """The relaxation is for the two statuses the customer sets outputs in."""
        response = _patch(landing, {"config": {"note": "x"}}, current=_stored(status=status))

        assert response.status_code == 400
        assert _error(response)["code"] == "INVALID_CONFIG"
        landing.repository.update_connector.assert_not_called()

    def test_a_setting_that_is_not_an_output_cannot_be_removed(self, landing):
        response = _patch(landing, {"config": {"projectId": None}}, current=_stored())

        assert response.status_code == 400
        assert _error(response)["details"][0]["field"] == ""
        landing.repository.update_connector.assert_not_called()

    def test_changed_settings_resolve_the_source_storage_again(self, landing):
        _patch(landing, {"config": {"projectId": "proj-2"}}, current=_stored())

        assert _written(landing)["source_storage"] == {
            "provider": "gcs",
            "bucket": "their-bucket",
            "account": "proj-2",
        }

    def test_an_unrelated_update_leaves_the_source_storage_alone(self, landing):
        _patch(landing, {"name": "Renamed"}, current=_stored())

        assert "source_storage" not in _written(landing)

    def test_an_output_that_is_immutable_may_be_set_once_and_not_changed(
        self, landing, monkeypatch
    ):
        fixed = fake_landing.declaration(immutable_parameters=["clientId", "projectId"])
        monkeypatch.setattr(landing.module, "declaration_for", lambda _item: fixed)

        first = _patch(landing, {"config": {"clientId": "c-1"}}, current=_stored())
        assert first.status_code == 200, first.body

        landing.repository.update_connector.reset_mock()
        current = _stored(status="active")
        current["config"]["clientId"] = "c-1"
        second = _patch(landing, {"config": {"clientId": "c-2"}}, current=current)

        assert second.status_code == 400
        assert _error(second)["code"] == "IMMUTABLE_SETTING"
        landing.repository.update_connector.assert_not_called()

    def test_an_immutable_setting_that_is_not_an_output_is_still_fixed(self, landing, monkeypatch):
        fixed = fake_landing.declaration(immutable_parameters=["projectId"])
        monkeypatch.setattr(landing.module, "declaration_for", lambda _item: fixed)

        response = _patch(landing, {"config": {"projectId": "other"}}, current=_stored())

        assert response.status_code == 400
        assert _error(response)["code"] == "IMMUTABLE_SETTING"


class TestUpdateVersionPolicy:
    def test_a_landing_connector_takes_version_retention(self, landing):
        response = _patch(landing, {"versionRetention": RETENTION}, current=_stored())

        assert response.status_code == 200, response.body
        # The first write is the change; a later one records the retention in force.
        first_write = landing.repository.update_connector.call_args_list[0].args[2]
        assert first_write["version_retention"] == {"mode": "fixed", "max_versions": 3}

    def test_a_landing_connector_refuses_import_history(self, landing):
        response = _patch(landing, {"importHistory": True}, current=_stored())

        assert response.status_code == 400
        assert _error(response)["code"] == "VERSION_POLICY_NOT_APPLICABLE"
        landing.repository.update_connector.assert_not_called()

    def test_a_type_with_no_s3_storage_refuses_a_policy(self, landing, monkeypatch):
        bare = fake_landing.declaration_without_blocks()
        monkeypatch.setattr(landing.module, "declaration_for", lambda _item: bare)

        response = _patch(landing, {"versionRetention": RETENTION}, current=_stored())

        assert response.status_code == 400
        assert _error(response)["code"] == "VERSION_POLICY_NOT_APPLICABLE"

    def test_an_s3_connector_takes_both(self, route):  # noqa: F811
        response = _patch(route, {"versionRetention": RETENTION, "importHistory": True})

        assert response.status_code == 200, response.body

    def test_a_connector_that_predates_declared_settings_keeps_its_policy(self, route, monkeypatch):  # noqa: F811
        """No declaration to read: the record's own customer bucket decides."""
        monkeypatch.setattr(
            route.module,
            "declaration_for",
            lambda _item: fake_landing.ConnectorDeclaration(),
        )

        response = _patch(route, {"versionRetention": RETENTION})

        assert response.status_code == 200, response.body

    def test_an_undeclared_record_without_a_bucket_is_refused(self, route, monkeypatch):  # noqa: F811
        monkeypatch.setattr(
            route.module,
            "declaration_for",
            lambda _item: fake_landing.ConnectorDeclaration(),
        )
        current = {**STORED_S3, "config": {}}

        response = _patch(route, {"versionRetention": RETENTION}, current=current)

        assert response.status_code == 400
        assert _error(response)["code"] == "VERSION_POLICY_NOT_APPLICABLE"


class TestPatchStatusOfAnAwaitingConnector:
    @pytest.mark.parametrize("status", ["active", "inactive"])
    def test_a_status_change_is_refused_with_a_stable_code(self, landing, status):
        response = _patch(landing, {"status": status}, current=_stored())

        assert response.status_code == 409
        assert _error(response)["code"] == "CONNECTOR_AWAITING_SETUP"
        landing.repository.update_connector.assert_not_called()
        landing.worker_config.push_worker_config.assert_not_called()

    def test_a_status_change_together_with_a_setting_changes_nothing(self, landing):
        response = _patch(
            landing, {"status": "active", "config": {"clientId": "c-1"}}, current=_stored()
        )

        assert response.status_code == 409
        landing.repository.update_connector.assert_not_called()
        landing.worker_config.push_worker_config.assert_not_called()

    def test_a_name_change_is_taken(self, landing):
        response = _patch(landing, {"name": "Renamed"}, current=_stored())

        assert response.status_code == 200, response.body

    @pytest.mark.parametrize("status", ["active", "inactive"])
    def test_an_active_connector_still_pauses_and_resumes(self, landing, status):
        response = _patch(landing, {"status": status}, current=_stored(status="active"))

        assert response.status_code == 200, response.body


# ----------------------------------------------------------------- POST /connectors/{id}/test


def _test_route(landing, item):
    landing.repository.get_connector.return_value = item
    return landing.module.test_connectivity(item["connector_id"])


class TestConnectivityTest:
    def _worker(self, landing, monkeypatch, answer):
        invoke = MagicMock(return_value=answer)
        monkeypatch.setattr(sys_module("setup_flow"), "invoke_worker", invoke)
        return invoke

    def test_a_setup_type_runs_its_setup_check_and_only_reports(self, landing, monkeypatch):
        answer = {
            "ok": True,
            "checks": [{"name": "signin", "status": "pass", "code": "", "message": "ok"}],
        }
        invoke = self._worker(landing, monkeypatch, answer)

        response = _test_route(landing, _stored())

        assert response.status_code == 200, response.body
        data = json.loads(response.body)["data"]
        assert (data["passed"], data["status"]) == (True, "awaiting_setup")
        assert invoke.call_args.args[1] == "check_setup"
        landing.repository.update_connector.assert_not_called()
        landing.repository.apply_change.assert_not_called()

    def test_a_failing_check_is_reported(self, landing, monkeypatch):
        answer = {
            "ok": False,
            "checks": [{"name": "read", "status": "fail", "code": "DENIED", "message": "no"}],
        }
        self._worker(landing, monkeypatch, answer)

        data = json.loads(_test_route(landing, _stored()).body)["data"]

        assert data["passed"] is False
        assert data["checks"][0]["code"] == "DENIED"

    def test_an_unreadable_answer_is_a_502(self, landing, monkeypatch):
        self._worker(landing, monkeypatch, {"ok": True})

        response = _test_route(landing, _stored())

        assert response.status_code == 502
        assert _error(response)["code"] == "SETUP_CHECK_ANSWER_INVALID"

    def test_a_connector_still_provisioning_is_refused_first(self, landing, monkeypatch):
        invoke = self._worker(landing, monkeypatch, {})

        response = _test_route(landing, _stored(status="provisioning"))

        assert response.status_code == 409
        invoke.assert_not_called()

    def test_a_type_without_setup_and_without_a_customer_bucket_has_no_test(
        self, landing, monkeypatch
    ):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        bare = fake_landing.declaration_without_blocks()
        monkeypatch.setattr(landing.module, "declaration_for", lambda _item: bare)

        with pytest.raises(BadRequestError):
            _test_route(landing, _stored(status="active"))

    def test_a_landing_connector_without_setup_has_no_s3_test_either(self, landing, monkeypatch):
        """Its bucket is Media Lake's own landing bucket, not a customer's to test."""
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        no_setup = fake_landing.without_setup()
        monkeypatch.setattr(landing.module, "declaration_for", lambda _item: no_setup)

        with pytest.raises(BadRequestError):
            _test_route(
                landing, _stored(status="active", landing_bucket_name="ml-landing", config={})
            )

    def test_an_s3_connector_keeps_the_s3_test(self, route, monkeypatch):  # noqa: F811
        s3 = MagicMock()
        s3.list_objects_v2.return_value = {}
        s3.get_bucket_notification_configuration.return_value = {"EventBridgeConfiguration": {}}
        monkeypatch.setattr(route.module.boto3, "client", lambda *_a, **_k: s3)
        route.repository.get_connector.return_value = copy.deepcopy(STORED_S3)

        response = route.module.test_connectivity("connector-1")

        assert response.status_code == 200, response.body
        data = json.loads(response.body)["data"]
        assert data["canListBucket"] is True
        assert data["eventBridgeConfigured"] is True
        s3.list_objects_v2.assert_called()


class TestAwaitingSetupTakesDeleteAndRetryRules:
    def _delete(self, landing, item):
        from types import SimpleNamespace

        landing.repository.get_connector.return_value = item
        landing.repository.delete_source_rows.return_value = 0
        landing.handler.app.current_event = SimpleNamespace(
            json_body={"confirm": True, "mode": "keep_assets"}
        )
        return landing.module.delete_connector("connector-1")

    def test_an_awaiting_connector_can_be_deleted(self, landing):
        response = self._delete(landing, _stored(tenant_id="tenant-test"))

        assert response.status_code == 200, response.body
        landing.repository.apply_change.assert_called_once()

    def test_a_syncing_connector_cannot(self, landing):
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        with pytest.raises(BadRequestError):
            self._delete(landing, _stored(status="syncing"))

        landing.repository.apply_change.assert_not_called()

    def test_a_connector_with_its_worker_has_nothing_to_provision_again(self, landing):
        landing.repository.get_connector.return_value = _stored()

        response = landing.module.retry_provisioning("connector-1")

        assert response.status_code == 409
        assert _error(response)["code"] == "ALREADY_PROVISIONED"
        landing.dispatch.assert_not_called()


def sys_module(name: str):
    import sys

    return sys.modules[name]
