"""An upgrade or rollback brings a poll connector's worker functions to the target
version's declaration: it builds the missing, updates the kept, removes the dropped."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from types import SimpleNamespace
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

ACCOUNT = "123456789012"
BASE = "ml-dev-connector-c1c1c1c1"
CONNECTOR_ID = "c1c1c1c1-0000-4000-8000-000000000000"
QUEUE = f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/{BASE}-fn-copy"
COPY = {"name": "copy", "handler": "copy_handler.handler", "timeout_seconds": 1800}


@pytest.fixture
def flow(monkeypatch):
    import provisioning_flow
    from domain.naming import ConnectorResourceNames

    lam = MagicMock()
    lam.list_event_source_mappings.return_value = {"EventSourceMappings": [{"UUID": "esm-old"}]}
    lam.get_function.return_value = {"Configuration": {"State": "Active"}}
    lam.create_event_source_mapping.return_value = {"UUID": "esm-new"}
    sqs = MagicMock()
    sqs.create_queue.side_effect = lambda QueueName, **_kw: {
        "QueueUrl": f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/{QueueName}"
    }
    sqs.get_queue_attributes.side_effect = lambda QueueUrl, **_kw: {
        "Attributes": {"QueueArn": f"arn:aws:sqs:us-east-1:{ACCOUNT}:{QueueUrl.rsplit('/', 1)[-1]}"}
    }
    prov = SimpleNamespace(
        _names=ConnectorResourceNames("ml", "dev"),
        _region="us-east-1",
        account_id=ACCOUNT,
        lambda_client=lam,
        sqs=sqs,
        _wait_for_lambda_active=lambda _name: True,
        _delete_worker_functions=MagicMock(return_value=[]),
        deprovision_connector=MagicMock(return_value=[]),
        _note_retained=lambda *_a: None,
        deployment_name="ml-dev",
    )
    monkeypatch.setattr(provisioning_flow, "provisioner", prov)
    monkeypatch.setattr(provisioning_flow, "_parse_lambda_layers", lambda: ["layer-2"])
    monkeypatch.setattr(provisioning_flow, "_register_connector_runtime_resources", MagicMock())
    return provisioning_flow, prov


def _entry(*functions):
    entry = version_entry("tams", "1.0.0")
    template = copy.deepcopy(entry.template)
    if functions:
        template["resources"] = {"functions": list(functions)}
    entry.template = template
    entry.s3_bucket, entry.s3_key = "artifacts", "connectors/x/1.1.0/handler.zip"
    return entry


def _item(**fields):
    return {
        "connector_id": CONNECTOR_ID,
        "tenant_id": "t-1",
        "tick_schedule_name": f"{BASE}-tick",
        "connector_role_arn": f"arn:aws:iam::{ACCOUNT}:role/{BASE}-role",
        **fields,
    }


def test_an_upgrade_builds_a_function_the_connector_lacks(flow):
    module, prov = flow
    variables = {"CONNECTOR_ID": CONNECTOR_ID}
    fields = module.converge_worker_functions(_item(), _entry(COPY), variables, {})

    created = prov.lambda_client.create_function.call_args.kwargs
    assert created["FunctionName"] == f"{BASE}-fn-copy"
    assert created["Role"] == f"arn:aws:iam::{ACCOUNT}:role/{BASE}-role"
    assert created["Code"] == {"S3Bucket": "artifacts", "S3Key": "connectors/x/1.1.0/handler.zip"}
    assert fields == {
        "worker_function_names": f"{BASE}-fn-copy",
        "worker_function_queue_urls": f"{QUEUE}-dlq,{QUEUE}",
        "worker_function_mapping_uuids": "esm-new",
    }
    # The main worker learns where the new function's queue is.
    assert variables["COPY_QUEUE_URL"] == QUEUE
    module._register_connector_runtime_resources.assert_called_once()


def test_an_upgrade_updates_a_function_it_keeps(flow):
    module, prov = flow
    item = _item(
        worker_function_names=f"{BASE}-fn-copy",
        worker_function_queue_urls=f"{QUEUE}-dlq,{QUEUE}",
        worker_function_mapping_uuids="esm-old",
    )
    fields = module.converge_worker_functions(
        item, _entry({**COPY, "memory_mb": 4096}), {"CONNECTOR_ID": CONNECTOR_ID}, {}
    )
    lam = prov.lambda_client
    lam.create_function.assert_not_called()
    lam.update_function_code.assert_called_once_with(
        FunctionName=f"{BASE}-fn-copy", S3Bucket="artifacts", S3Key="connectors/x/1.1.0/handler.zip"
    )
    config = lam.update_function_configuration.call_args.kwargs
    assert config["MemorySize"] == 4096
    assert config["Layers"] == ["layer-2"]
    assert config["Environment"]["Variables"]["WORKER_FUNCTION"] == "copy"
    lam.update_event_source_mapping.assert_called_once_with(
        UUID="esm-old", BatchSize=1, ScalingConfig={}
    )
    assert fields["worker_function_mapping_uuids"] == "esm-old"


def test_a_rollback_removes_a_function_the_version_does_not_declare(flow):
    module, prov = flow
    item = _item(
        worker_function_names=f"{BASE}-fn-copy",
        worker_function_queue_urls=f"{QUEUE}-dlq,{QUEUE}",
        worker_function_mapping_uuids="esm-old",
    )
    variables = {"CONNECTOR_ID": CONNECTOR_ID}
    fields = module.converge_worker_functions(item, _entry(), variables, {})
    prov._delete_worker_functions.assert_called_once_with(
        {
            "workerFunctionNames": f"{BASE}-fn-copy",
            "workerFunctionQueueUrls": f"{QUEUE}-dlq,{QUEUE}",
            "workerFunctionMappingUUIDs": "esm-old",
        }
    )
    assert fields == {
        "worker_function_names": "",
        "worker_function_queue_urls": "",
        "worker_function_mapping_uuids": "",
    }


def test_a_queue_shape_connector_is_left_alone(flow):
    module, prov = flow
    assert module.converge_worker_functions({"connector_id": "x"}, _entry(COPY), {}, {}) == {}
    prov.lambda_client.create_function.assert_not_called()


def test_a_version_with_no_functions_on_a_connector_without_any_does_nothing(flow):
    module, prov = flow
    assert module.converge_worker_functions(_item(), _entry(), {}, {}) == {}
    prov.lambda_client.list_event_source_mappings.assert_not_called()


def test_a_failed_build_rolls_back_only_what_it_made(flow):
    module, prov = flow
    prov.lambda_client.create_event_source_mapping.side_effect = RuntimeError("no")
    with pytest.raises(RuntimeError):
        module.converge_worker_functions(_item(), _entry(COPY), {"CONNECTOR_ID": "x"}, {})
    connector_id, created = prov.deprovision_connector.call_args.args
    assert connector_id == CONNECTOR_ID
    assert set(created) == {"workerFunctionQueueUrls", "workerFunctionNames"}


def test_deploy_points_the_main_worker_at_declared_queues_only(flow, monkeypatch):
    module, prov = flow
    lam = prov.lambda_client
    lam.get_function_configuration.return_value = {
        "Environment": {"Variables": {"OLD_QUEUE_URL": "x", "HOOKS_QUEUE_URL": "h"}},
        "Timeout": 60,
    }
    monkeypatch.setattr(module, "worker_provisioner", lambda _item: prov)
    with patch.object(module, "converge_worker_functions", return_value={"f": "v"}) as converge:
        fields = module.deploy_connector_version(
            _item(
                lambda_function_name=f"{BASE}-poll",
                worker_function_names=f"{BASE}-fn-old",
            ),
            _entry(COPY),
            "tams#1.1.0",
            {"integrationId": "int-1"},
        )
    assert fields == {"f": "v"}
    variables = converge.call_args.args[2]
    assert "OLD_QUEUE_URL" not in variables
    assert variables["HOOKS_QUEUE_URL"] == "h"
    assert variables["COPY_QUEUE_URL"] == QUEUE


def test_a_changed_concurrency_setting_moves_the_functions_cap(flow):
    from domain.declaration import WorkerFunction

    module, prov = flow
    fn = WorkerFunction(name="copy", handler="a.b", concurrency_setting="maxCopyRuns")
    item = _item(worker_function_names=f"{BASE}-fn-copy")
    module.set_worker_function_concurrency(item, fn, {"maxCopyRuns": 6})
    prov.lambda_client.update_event_source_mapping.assert_called_once_with(
        UUID="esm-old", ScalingConfig={"MaximumConcurrency": 6}
    )


def test_a_function_the_connector_lacks_is_not_capped(flow):
    from domain.declaration import WorkerFunction

    module, prov = flow
    module.set_worker_function_concurrency(
        _item(), WorkerFunction(name="copy", handler="a.b", concurrency_setting="x"), {"x": 4}
    )
    prov.lambda_client.list_event_source_mappings.assert_not_called()


#: A variable the platform set at create (the landing bucket's name) rides along on a
#: version change: it is read back from the worker's own environment, never rebuilt.
COPY_ENV = {"LANDING_BUCKET": "ml-dev-connector-c1-x1234567"}


@pytest.mark.parametrize("version", ["box#1.0.1", "box#1.0.0"], ids=["upgrade", "rollback"])
def test_the_landing_bucket_survives_a_version_change_on_the_main_and_the_copy_function(
    flow, monkeypatch, version
):
    """Upgrade and rollback both run ``deploy_connector_version``: the landing bucket's name
    is read back from the worker's own environment and written to both functions."""
    module, prov = flow
    lam = prov.lambda_client
    lam.get_function_configuration.return_value = {
        "Environment": {"Variables": {"CONNECTOR_ID": CONNECTOR_ID, **COPY_ENV}},
        "Timeout": 60,
    }
    lam.list_event_source_mappings.return_value = {"EventSourceMappings": [{"UUID": "esm-old"}]}
    monkeypatch.setattr(module, "worker_provisioner", lambda _item: prov)
    item = _item(
        lambda_function_name=f"{BASE}-poll",
        worker_function_names=f"{BASE}-fn-copy",
        worker_function_queue_urls=f"{QUEUE}-dlq,{QUEUE}",
        worker_function_mapping_uuids="esm-old",
    )
    module.deploy_connector_version(item, _entry(COPY), version, {"integrationId": "int-1"})

    written = {
        call.kwargs["FunctionName"]: call.kwargs["Environment"]["Variables"]
        for call in lam.update_function_configuration.call_args_list
        if "Environment" in call.kwargs
    }
    assert set(written) == {f"{BASE}-poll", f"{BASE}-fn-copy"}
    for variables in written.values():
        assert {k: variables[k] for k in COPY_ENV} == COPY_ENV
