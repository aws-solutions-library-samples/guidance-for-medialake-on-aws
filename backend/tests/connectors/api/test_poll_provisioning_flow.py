"""The provisioning flow branches on what a version declares: ``poll`` builds a ticked
worker, not S3's queue machinery — whatever the type is called."""

from __future__ import annotations

import sys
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

    monkeypatch.setattr(provisioning_flow, "CONNECTORS_TABLE", "ml-dev-connectors")
    monkeypatch.setattr(provisioning_flow, "base_url_configured", lambda: True)
    monkeypatch.setattr(provisioning_flow, "get_base_url", lambda: "https://api.example/v1")
    monkeypatch.setattr(provisioning_flow, "_parse_lambda_layers", lambda: ["layer-1"])
    monkeypatch.setenv(
        "CONNECTOR_TICK_ROLE_ARN", "arn:aws:iam::1:role/ml-dev-connector-scheduler-tick"
    )
    monkeypatch.setenv(
        "ASSET_API_EXECUTE_ARN", "arn:aws:execute-api:us-east-1:123456789012:api1/v1/*/assets*"
    )
    monkeypatch.delenv("INTEGRATION_API_EXECUTE_ARN", raising=False)
    monkeypatch.delenv("INTEGRATIONS_CMK_ARN", raising=False)
    return provisioning_flow


def _item(**overrides):
    item = {
        "connector_id": "c-1",
        "tenant_id": "t-1",
        "name": "Studio store",
        "connector_type": "tams",
        "status": "active",
        "config": {"integrationId": "int-1"},
    }
    item.update(overrides)
    return item


def _run(flow, item, *, provision=None):
    with (
        patch.object(flow, "repository") as repo,
        patch.object(flow, "provisioner") as prov,
        patch.object(flow, "_register_connector_runtime_resources") as register,
        patch.object(flow, "_gate_activation_on_connectivity") as gate,
    ):
        repo.get_latest_version.return_value = version_entry("tams", "1.0.0")
        prov.provision_poll_connector.return_value = dict(INFRA)
        if provision is not None:
            prov.provision_poll_connector.side_effect = provision
        result = flow.provision_connector_infrastructure(
            tenant_id="t-1", connector_id="c-1", user_id="u-1", item=item
        )
        return result, repo, prov, register, gate


def test_a_poll_version_provisions_a_ticked_worker(flow) -> None:
    item = _item()
    result, repo, prov, register, gate = _run(flow, item)

    prov.provision_connector.assert_not_called()
    gate.assert_not_called()
    kwargs = prov.provision_poll_connector.call_args.kwargs
    assert kwargs["connector_id"] == "c-1"
    assert kwargs["tenant_id"] == "t-1"
    assert kwargs["connector_config"] == {
        "integrationId": "int-1",
        "completeAfterSeconds": 3600,
        "pollIntervalMinutes": 1,
        "createDerivedAssetSources": False,
        "ingestMode": "poll",
        "reconcileIntervalMinutes": 5,
    }
    assert kwargs["state_pk"] == "TENANT#t-1#CONNECTOR#c-1"
    assert kwargs["connectors_table"] == "ml-dev-connectors"
    assert kwargs["integration_ids"] == ["int-1"]
    assert kwargs["execute_api_arns"] == [
        "arn:aws:execute-api:us-east-1:123456789012:api1/v1/*/assets*",
        "arn:aws:execute-api:us-east-1:123456789012:api1/v1/POST/integrations/*/resolve",
    ]
    assert kwargs["platform_api_base_url"] == "https://api.example/v1"
    assert kwargs["lambda_layers"] == ["layer-1"]
    assert kwargs["tick_role_arn"].endswith("connector-scheduler-tick")
    assert kwargs["deployed_version"] == "tams#1.0.0"
    assert kwargs["version_s3_key"] == "connectors/tams/1.0.0/handler.zip"
    assert kwargs["lambda_settings"]["memory_mb"] == 512
    assert "CONNECTOR_STATE_PK" in kwargs["required_environment"]

    assert result["tick_schedule_name"] == "ml-dev-connector-c-1-tick"
    assert result["lambda_function_arn"] == INFRA["lambdaFunctionArn"]
    assert result["status"] == "active"
    assert item["status"] == "active"
    assert item["lambda_function_name"] == INFRA["lambdaFunctionName"]
    register.assert_called_once()
    assert register.call_args.kwargs["resources"]["tick_schedule_name"] == INFRA["tickScheduleName"]


def test_a_named_integration_execute_arn_wins(flow, monkeypatch) -> None:
    monkeypatch.setenv("INTEGRATION_API_EXECUTE_ARN", "arn:integrations")
    _, _, prov, _, _ = _run(flow, _item())
    assert prov.provision_poll_connector.call_args.kwargs["execute_api_arns"][1] == (
        "arn:integrations"
    )


def test_a_failure_is_the_classified_provisioning_failure(flow) -> None:
    with pytest.raises(flow.ProvisioningFailedError):
        _run(flow, _item(), provision=RuntimeError("no tick role"))


def test_a_provisioned_poll_connector_is_not_provisioned_again(flow) -> None:
    result, _, prov, _, _ = _run(flow, _item(lambda_function_name="fn"))
    assert result == {}
    prov.provision_poll_connector.assert_not_called()


def test_the_role_refresh_of_a_poll_connector_uses_its_own_policy(flow, monkeypatch) -> None:
    from connectors.domain.declaration import declaration_of
    from tests._support.connector_templates import template

    handler = sys.modules["handler"]
    monkeypatch.setattr(
        handler,
        "declaration_for",
        lambda item: declaration_of(template("tams", "1.0.0")),
        raising=False,
    )
    item = _item(lambda_function_name="fn", tick_schedule_name="tick")
    with patch.object(flow, "provisioner") as prov:
        assert flow.refresh_connector_role_policy(item) is True
    kwargs = prov.refresh_poll_role_policy.call_args.kwargs
    assert kwargs["tenant_id"] == "t-1"
    assert kwargs["integration_ids"] == ["int-1"]
    assert kwargs["delete_rows"] is False
    prov.refresh_connector_role_policy.assert_not_called()


def test_a_connector_creating_derived_sources_gets_every_secret(flow, monkeypatch) -> None:
    """Its write integration is a second ``integration_reference``: the refreshed role
    reads both secrets."""
    from connectors.domain.declaration import declaration_of
    from tests._support.connector_templates import template

    declared = declaration_of(template("tams", "1.0.0"))
    handler = sys.modules["handler"]
    monkeypatch.setattr(handler, "declaration_for", lambda item: declared, raising=False)
    item = _item(
        lambda_function_name="fn",
        tick_schedule_name="tick",
        config={
            "integrationId": "int-1",
            "createDerivedAssetSources": True,
            "writeIntegrationId": "int-write",
        },
    )
    with patch.object(flow, "provisioner") as prov:
        assert flow.refresh_connector_role_policy(item) is True
    kwargs = prov.refresh_poll_role_policy.call_args.kwargs
    assert kwargs["integration_ids"] == ["int-1", "int-write"]
    # The shipped declaration does not keep a per-cut row, so there is none to delete.
    assert kwargs["delete_rows"] is False


def test_a_connector_publishing_its_events_gets_the_bus_and_its_detail_types(
    flow, monkeypatch
) -> None:
    """TAMS 1.0.0 declares ``publish_events``: its role may put the TAMS events on the
    platform bus and nothing else; it keeps no row to delete."""
    from connectors.domain.declaration import declaration_of
    from tests._support.connector_templates import template

    monkeypatch.setenv("EVENT_BUS_NAME", "ml-dev-events")
    handler = sys.modules["handler"]
    monkeypatch.setattr(
        handler,
        "declaration_for",
        lambda item: declaration_of(template("tams", "1.0.0")),
        raising=False,
    )
    item = _item(lambda_function_name="fn", tick_schedule_name="tick")
    with patch.object(flow, "provisioner") as prov:
        assert flow.refresh_connector_role_policy(item) is True
    kwargs = prov.refresh_poll_role_policy.call_args.kwargs
    assert kwargs["event_bus_name"] == "ml-dev-events"
    assert "TamsFlowSegmentsAdded" in kwargs["published_detail_types"]
    assert kwargs["delete_rows"] is False


def test_registration_records_the_tick_schedule_for_the_sweeper(flow) -> None:
    registry = MagicMock()
    with patch.object(flow, "_connector_registry", return_value=registry):
        flow._register_connector_runtime_resources(
            tenant_id="t-1",
            connector_id="c-1",
            resources={
                "lambda_function_name": "fn",
                "connector_role_arn": "arn:aws:iam::1:role/r",
                "tick_schedule_name": "tick",
            },
            user_id="u-1",
        )
    calls = {
        (
            c.kwargs["resource_type"].value
            if hasattr(c.kwargs["resource_type"], "value")
            else str(c.kwargs["resource_type"]),
            c.kwargs["physical_id"],
        ): c.kwargs
        for c in registry.register.call_args_list
    }
    schedule = [kw for (kind, pid), kw in calls.items() if pid == "tick"]
    assert len(schedule) == 1
    assert schedule[0]["extra"] == {"group_name": "default"}
    assert {pid for _, pid in calls} == {"fn", "/aws/lambda/fn", "r", "tick"}


def test_a_failed_provisioning_registers_what_its_rollback_left_behind(flow) -> None:
    registry = MagicMock()
    failure = RuntimeError("scheduler down")
    failure.retained_resources = [  # provisioner.RETAINED_ATTRIBUTE
        ("lambda", "fn"),
        ("scheduler_schedule", "tick"),
    ]
    with patch.object(flow, "_connector_registry", return_value=registry):
        flow._register_rollback_leftovers(
            tenant_id="t-1", connector_id="c-1", user_id="u-1", failure=failure
        )
    registered = {
        c.kwargs["physical_id"]: (c.kwargs["resource_type"], c.kwargs["extra"])
        for c in registry.register.call_args_list
    }
    assert registered == {
        "fn": ("lambda", None),
        "tick": ("scheduler_schedule", {"group_name": "default"}),
    }
    assert all(c.kwargs["parent_entity_id"] == "c-1" for c in registry.register.call_args_list)


def test_a_clean_rollback_registers_nothing(flow) -> None:
    registry = MagicMock()
    with patch.object(flow, "_connector_registry", return_value=registry):
        flow._register_rollback_leftovers(
            tenant_id="t-1", connector_id="c-1", user_id="u-1", failure=RuntimeError("x")
        )
    registry.register.assert_not_called()


def test_the_attribute_name_matches_the_provisioner() -> None:
    import provisioner

    assert provisioner.RETAINED_ATTRIBUTE == "retained_resources"


@pytest.mark.parametrize(("declares_sync", "expected"), [(True, 3), (False, 2)])
def test_a_worker_running_its_own_sync_may_report_it_on_its_own_route(
    flow, declares_sync, expected
) -> None:
    """The worker engine's report route, for this connector alone, only when the type
    declares ``sync``."""
    declaration = MagicMock()
    declaration.functions = ()
    declaration.integration_references.return_value = []
    declaration.supports.side_effect = lambda c: declares_sync and c == "sync"
    with patch.object(flow, "provisioner"):
        arns = flow.poll_role_inputs(_item(), declaration)["execute_api_arns"]
    assert len(arns) == expected
    if declares_sync:
        assert arns[2] == (
            "arn:aws:execute-api:us-east-1:123456789012:api1/v1/POST/connectors/c-1/sync/*/report"
        )


def test_a_copying_connector_gets_its_target_bucket_and_own_path(flow) -> None:
    """The bucket is the target connector's; the path is the one the copier keeps."""
    declaration = MagicMock()
    declaration.functions = ()
    declaration.integration_references.return_value = []
    declaration.supports.return_value = False
    item = _item(copy_target_connector_id="s3-1", copy_target_prefix="in/box/abcd1234/")
    target = {"connector_id": "s3-1", "config": {"bucketName": "media", "prefix": "in/"}}
    with patch.object(flow, "provisioner"), patch.object(flow, "repository") as repo:
        repo.get_connector.return_value = target
        repo.storage_root.side_effect = lambda record: ("media", "in/")
        inputs = flow.poll_role_inputs(item, declaration)
    repo.get_connector.assert_called_once_with("s3-1", "t-1")
    assert inputs["copy_bucket"] == "media"
    assert inputs["copy_prefix"] == "in/box/abcd1234/"


def test_a_connector_that_copies_nothing_gets_no_bucket(flow) -> None:
    declaration = MagicMock()
    declaration.functions = ()
    declaration.integration_references.return_value = []
    declaration.supports.return_value = False
    declaration.copy_target = None
    with patch.object(flow, "provisioner"):
        inputs = flow.poll_role_inputs(
            _item(copy_target_connector_id="s3-1", copy_target_prefix="p/"), declaration
        )
    assert "copy_bucket" not in inputs


@pytest.mark.parametrize(
    ("capabilities", "owns"), [(("poll", "cleanup"), True), (("poll",), False)]
)
def test_a_type_that_declares_cleanup_owns_its_state_rows(flow, capabilities, owns) -> None:
    declaration = MagicMock()
    declaration.functions = ()
    declaration.integration_references.return_value = []
    declaration.supports.side_effect = lambda capability: capability in capabilities
    declaration.copy_target = None
    with patch.object(flow, "provisioner"):
        inputs = flow.poll_role_inputs(_item(), declaration)
    assert inputs["owns_state"] is owns
