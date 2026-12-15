"""The provisioning flow and delete route carry a type's declared worker functions."""

from __future__ import annotations

import copy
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

BASE = "ml-dev-connector-c-1"
QUEUE = f"https://sqs.us-east-1.amazonaws.com/123456789012/{BASE}-fn-copy"
INFRA = {
    "lambdaFunctionName": f"{BASE}-poll",
    "lambdaFunctionArn": f"arn:aws:lambda:us-east-1:123456789012:function:{BASE}-poll",
    "connectorRoleArn": f"arn:aws:iam::123456789012:role/{BASE}-role",
    "tickScheduleName": f"{BASE}-tick",
    "deployedVersion": "tams#1.0.0",
    "workerFunctionNames": f"{BASE}-fn-copy",
    "workerFunctionQueueUrls": f"{QUEUE}-dlq,{QUEUE}",
    "workerFunctionMappingUUIDs": "esm-copy",
}
COPY = {
    "name": "copy",
    "handler": "copy_handler.handler",
    "timeout_seconds": 1800,
    "memory_mb": 3008,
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
    return provisioning_flow


def _entry_with_copy():
    entry = version_entry("tams", "1.0.0")
    template = copy.deepcopy(entry.template)
    template["resources"] = {"functions": [COPY]}
    entry.template = template
    return entry


def _item():
    return {
        "connector_id": "c-1",
        "tenant_id": "t-1",
        "name": "Drive",
        "connector_type": "tams",
        "status": "active",
        "config": {"integrationId": "int-1"},
    }


def test_declared_functions_reach_the_provisioner_and_the_record(flow) -> None:
    item = _item()
    with (
        patch.object(flow, "repository") as repo,
        patch.object(flow, "provisioner") as prov,
        patch.object(flow, "_register_connector_runtime_resources") as register,
    ):
        prov.account_id = "123456789012"
        prov._region = "us-east-1"
        repo.get_latest_version.return_value = _entry_with_copy()
        prov.provision_poll_connector.return_value = dict(INFRA)
        result = flow.provision_connector_infrastructure(
            tenant_id="t-1", connector_id="c-1", user_id="u-1", item=item
        )

    kwargs = prov.provision_poll_connector.call_args.kwargs
    (fn,) = kwargs["functions"]
    assert (fn.name, fn.handler, fn.timeout_seconds) == ("copy", "copy_handler.handler", 1800)
    # Provisioning derives its function queues itself.
    assert "function_queue_arns" not in kwargs
    assert result["worker_function_names"] == f"{BASE}-fn-copy"
    assert result["worker_function_queue_urls"] == f"{QUEUE}-dlq,{QUEUE}"
    assert result["worker_function_mapping_uuids"] == "esm-copy"
    assert register.call_args.kwargs["resources"]["worker_function_names"] == f"{BASE}-fn-copy"


def test_a_role_refresh_grants_the_declared_function_queues(flow) -> None:
    from domain.declaration import declaration_of
    from domain.naming import ConnectorResourceNames

    with patch.object(flow, "provisioner") as prov:
        prov.account_id = "123456789012"
        prov._region = "us-east-1"
        prov._names = ConnectorResourceNames("ml", "dev")
        inputs = flow.poll_role_inputs(_item(), declaration_of(_entry_with_copy().template))
    assert inputs["function_queue_arns"] == [
        "arn:aws:sqs:us-east-1:123456789012:ml-dev-connector-c-1-fn-copy"
    ]


def test_every_worker_function_resource_is_registered_for_the_sweeper(flow, monkeypatch) -> None:
    registry = MagicMock()
    monkeypatch.setattr(flow, "_connector_registry", lambda: registry)
    flow._register_connector_runtime_resources(
        tenant_id="t-1",
        connector_id="c-1",
        user_id="u-1",
        resources={
            "worker_function_names": f"{BASE}-fn-copy",
            "worker_function_queue_urls": f"{QUEUE}-dlq,{QUEUE}",
            "worker_function_mapping_uuids": "esm-copy",
        },
    )
    rows = {
        (c.kwargs["resource_type"], c.kwargs["physical_id"])
        for c in registry.register.call_args_list
    }
    assert {
        ("lambda", f"{BASE}-fn-copy"),
        ("log_group", f"/aws/lambda/{BASE}-fn-copy"),
        ("event_source_mapping", "esm-copy"),
        ("sqs_queue", f"{BASE}-fn-copy-dlq"),
        ("sqs_queue", f"{BASE}-fn-copy"),
    } <= rows


def test_the_record_maps_back_to_the_teardown_keys(flow) -> None:
    item = {
        "worker_function_names": f"{BASE}-fn-copy",
        "worker_function_queue_urls": QUEUE,
        "worker_function_mapping_uuids": "",
    }
    assert flow.worker_function_resources(item) == {
        "workerFunctionNames": f"{BASE}-fn-copy",
        "workerFunctionQueueUrls": QUEUE,
    }
