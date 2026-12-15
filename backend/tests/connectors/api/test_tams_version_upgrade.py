"""TAMS 1.0.0 -> 1.1.0 goes through the existing upgrade and rollback routes, in place.

1.1.0 is a refactor: the settings, capabilities, resource names and the events the role
may publish are the same, so a connector keeps its function, its settings and its role
grants across the move, and a rollback returns to 1.0.0 the same way.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest

from connectors.domain.declaration import declaration_of
from connectors.domain.published_events import published_detail_types
from tests._support.connector_templates import template
from tests.connectors.api.test_manage_versions import (
    CONNECTOR_ID,
    FUNCTION_NAME,
    TENANT_ID,
    USER_ID,
    _models,
    _patch_route,
    _refusals,
    manage_versions,
)

#: A webhook-mode connector with every setting set, as stored by the create route.
STORED = {
    "integrationId": "int-1",
    "completeAfterSeconds": 600,
    "ingestMode": "webhook",
    "pollIntervalMinutes": 2,
    "reconcileIntervalMinutes": 10,
    "createDerivedAssetSources": True,
    "writeIntegrationId": "int-write",
    "renditionRefreshMinutes": 30,
}


def _entry(version: str):
    key = f"connectors/tams/{version}/digest-{version}/handler.zip"
    return _models.VersionCatalogEntry(
        connector_type="tams",
        version=version,
        release_date="2026-12-09T00:00:00Z",
        status="available",
        s3_location=f"s3://connector-artifacts/{key}",
        s3_bucket="connector-artifacts",
        s3_key=key,
        s3_hash=f"sha256:digest-{version}",
        template=template("tams", version),
    )


def _lambda_client() -> MagicMock:
    client = MagicMock()
    client.get_function_configuration.return_value = {
        "Environment": {"Variables": {"CONNECTOR_ID": "c-1", "DEPLOYED_VERSION": "tams#1.0.0"}}
    }
    return client


def _move(direction: str, deployed: str, target: str, refresh: MagicMock):
    repository = MagicMock()
    repository.get_connector.return_value = {
        "deployed_version": f"tams#{deployed}",
        "lambda_function_name": FUNCTION_NAME,
        "config": dict(STORED),
        "tenant_id": TENANT_ID,
    }
    repository.get_previous_versions.return_value = [
        _models.PreviousVersion(
            version=f"tams#{target}", deployed_at="2026-12-09T00:00:00Z", deployed_by="someone"
        )
    ]
    repository.get_version_from_catalog.return_value = _entry(target)
    lambda_client = _lambda_client()
    with ExitStack() as stack:
        for route_patch in _patch_route(repository, lambda_client):
            stack.enter_context(route_patch)
        stack.enter_context(_refusals())
        stack.enter_context(patch.object(manage_versions, "refresh_connector_role_policy", refresh))
        if direction == "upgrade":
            stack.enter_context(
                patch.object(
                    manage_versions,
                    "parse_request_body",
                    return_value=_models.UpgradeRequest(targetVersion=target),
                )
            )
            response = manage_versions.upgrade_connector(CONNECTOR_ID)
        else:
            response = manage_versions.rollback_connector(CONNECTOR_ID)
    return response, repository, lambda_client


def test_the_two_versions_declare_the_same_connector() -> None:
    old = declaration_of(template("tams", "1.0.0"), strict=True)
    new = declaration_of(template("tams", "1.1.0"), strict=True)

    assert new.parameters == old.parameters
    assert new.source_parameters == old.source_parameters
    assert new.capabilities == old.capabilities
    assert new.immutable_parameters == old.immutable_parameters
    assert new.integration_checks == old.integration_checks
    assert new.functions == old.functions
    assert new.copy_target == old.copy_target
    assert new.validate_config(STORED) == old.validate_config(STORED) == STORED


def test_the_role_may_publish_the_same_events_whichever_version_runs() -> None:
    old = declaration_of(template("tams", "1.0.0"))
    new = declaration_of(template("tams", "1.1.0"))

    # 1.0.0 declares none, so the type's table applies; 1.1.0 declares its own list.
    assert old.published_events == ()
    assert len(new.published_events) == 11
    assert set(published_detail_types("tams", old.published_events)) == set(
        published_detail_types("tams", new.published_events)
    )
    assert published_detail_types("tams", new.published_events) == new.published_events


def test_an_upgrade_moves_the_worker_in_place_with_the_same_settings() -> None:
    refresh = MagicMock(return_value=True)

    response, repository, lambda_client = _move("upgrade", "1.0.0", "1.1.0", refresh)

    assert response["body"]["previousVersion"] == "tams#1.0.0"
    assert response["body"]["newVersion"] == "tams#1.1.0"
    # The same function takes the new code: nothing is created, renamed or deleted.
    lambda_client.update_function_code.assert_called_once_with(
        FunctionName=FUNCTION_NAME,
        S3Bucket="connector-artifacts",
        S3Key="connectors/tams/1.1.0/digest-1.1.0/handler.zip",
    )
    lambda_client.create_function.assert_not_called()
    lambda_client.delete_function.assert_not_called()
    # The role is refreshed for 1.1.0 first, from the stored settings unchanged.
    refreshed = refresh.call_args.args[0]
    assert refreshed["deployed_version"] == "tams#1.1.0"
    assert refreshed["config"] == STORED
    assert refreshed["lambda_function_name"] == FUNCTION_NAME
    environment = lambda_client.update_function_configuration.call_args.kwargs["Environment"]
    variables = environment["Variables"]
    assert variables["DEPLOYED_VERSION"] == "tams#1.1.0"
    assert json.loads(variables["CONNECTOR_CONFIG"]) == STORED
    # Every setting was already valid for 1.1.0, so the record's settings are not rewritten.
    repository.update_connector.assert_not_called()
    repository.update_connector_version.assert_called_once_with(
        CONNECTOR_ID, "tams#1.1.0", USER_ID, "tams#1.0.0", TENANT_ID
    )
    repository.increment_deployment_count.assert_called_once_with("tams", "1.1.0")


def test_a_rollback_returns_to_1_0_0_the_same_way() -> None:
    refresh = MagicMock(return_value=True)

    response, repository, lambda_client = _move("rollback", "1.1.0", "1.0.0", refresh)

    assert response["statusCode"] == 200, response
    lambda_client.update_function_code.assert_called_once()
    assert lambda_client.update_function_code.call_args.kwargs["FunctionName"] == FUNCTION_NAME
    assert refresh.call_args.args[0]["deployed_version"] == "tams#1.0.0"
    lambda_client.create_function.assert_not_called()


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0"])
def test_a_default_connector_validates_to_the_same_settings(version: str) -> None:
    declared = declaration_of(template("tams", version), strict=True)
    assert declared.validate_config({"integrationId": "int-1"}) == {
        "integrationId": "int-1",
        "completeAfterSeconds": 3600,
        "pollIntervalMinutes": 1,
        "createDerivedAssetSources": False,
        "ingestMode": "poll",
        "reconcileIntervalMinutes": 5,
    }


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0"])
def test_the_role_inputs_name_the_same_event_bus_and_detail_types(
    version: str, monkeypatch
) -> None:
    from tests.connectors.api.test_manage_versions import _flow

    monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
    item = {
        "connector_id": "c1c1c1c1-0000-4000-8000-000000000000",
        "tenant_id": "t-1",
        "connector_type": "tams",
    }
    with patch.object(_flow, "provisioner", MagicMock()):
        inputs = _flow.poll_role_inputs(item, declaration_of(template("tams", version)))

    assert inputs["event_bus_name"] == "ml-dev-events"
    assert set(inputs["published_detail_types"]) == set(published_detail_types("tams")), version
    assert len(inputs["published_detail_types"]) == 11
