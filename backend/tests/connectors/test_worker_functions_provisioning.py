"""A poll connector's declared worker functions: a queue, a DLQ and a function each.

The Box connector declares a ``copy`` function (``resources.functions`` in its
template). Provisioning builds its queues before the role (the role names them), the
function after the main worker, and the queue's event source mapping last; teardown
and rollback remove all of it.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "true")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "test-connector")

import pytest
from api import provisioner as provisioner_module
from api.provisioner import ConnectorProvisioner
from botocore.exceptions import ClientError
from domain.declaration import WorkerFunction

ACCOUNT = "123456789012"
CONNECTOR_ID = "abc12345-0000-4000-8000-000000000000"
BASE = "ml-dev-connector-abc12345"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/{BASE}-role"
TICK_ROLE = f"arn:aws:iam::{ACCOUNT}:role/ml-dev-connector-scheduler-tick"
COPY = WorkerFunction(
    name="copy",
    handler="copy_handler.handler",
    timeout_seconds=1800,
    memory_mb=3008,
    ephemeral_storage_mb=1024,
    batch_size=1,
    concurrency_setting="maxCopyRuns",
)


@pytest.fixture
def clients():
    iam = MagicMock()
    iam.create_role.return_value = {"Role": {"Arn": ROLE_ARN}}
    iam.exceptions.EntityAlreadyExistsException = type("EntityAlreadyExists", (Exception,), {})
    lam = MagicMock()
    lam.create_function.side_effect = lambda FunctionName, **_kw: {
        "FunctionArn": f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:{FunctionName}"
    }
    lam.get_function.return_value = {"Configuration": {"State": "Active"}}
    lam.create_event_source_mapping.return_value = {"UUID": "esm-copy"}
    sqs = MagicMock()
    sqs.create_queue.side_effect = lambda QueueName, **_kw: {
        "QueueUrl": f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/{QueueName}"
    }
    sqs.get_queue_attributes.side_effect = lambda QueueUrl, **_kw: {
        "Attributes": {"QueueArn": f"arn:aws:sqs:us-east-1:{ACCOUNT}:{QueueUrl.rsplit('/', 1)[-1]}"}
    }
    parent = MagicMock()
    out = {
        "iam": iam,
        "lambda": lam,
        "sqs": sqs,
        "scheduler": MagicMock(),
        "events": MagicMock(),
        "s3": MagicMock(),
        "cloudwatch": MagicMock(),
        "logs": MagicMock(),
    }
    for name, client in out.items():
        parent.attach_mock(client, name)
    out["parent"] = parent
    return out


@pytest.fixture
def prov(clients, monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setattr(provisioner_module.time, "sleep", lambda _s: None)
    return ConnectorProvisioner(
        region="us-east-1",
        account_id=ACCOUNT,
        sqs_client=clients["sqs"],
        events_client=clients["events"],
        s3_client=clients["s3"],
        scheduler_client=clients["scheduler"],
        lambda_client=clients["lambda"],
        cloudwatch_client=clients["cloudwatch"],
        iam_client=clients["iam"],
        logs_client=clients["logs"],
    )


def _provision(prov, **overrides):
    kwargs = {
        "connector_id": CONNECTOR_ID,
        "tenant_id": "t1",
        "state_pk": f"TENANT#t1#CONNECTOR#{CONNECTOR_ID}",
        "connectors_table": "ml-dev-connectors",
        "platform_api_base_url": "https://api.example/v1",
        "connector_config": {"integrationId": "int-1", "maxCopyRuns": 8},
        "integration_ids": ["int-1"],
        "execute_api_arns": [f"arn:aws:execute-api:us-east-1:{ACCOUNT}:api1/v1/*/assets*"],
        "version_s3_bucket": "artifacts",
        "version_s3_key": "connectors/box/1.0.0/handler.zip",
        "deployed_version": "box#1.0.0",
        "lambda_layers": [f"arn:aws:lambda:us-east-1:{ACCOUNT}:layer:shared:1"],
        "tick_role_arn": TICK_ROLE,
        "lambda_settings": {"memory_mb": 512, "timeout_seconds": 60},
        "functions": (COPY,),
    }
    kwargs.update(overrides)
    return prov.provision_poll_connector(**kwargs)


def _created_functions(clients) -> dict[str, dict]:
    return {
        c.kwargs["FunctionName"]: c.kwargs for c in clients["lambda"].create_function.call_args_list
    }


def test_a_declared_function_gets_its_queues_function_and_mapping(prov, clients):
    result = _provision(prov)

    queue_url = f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/{BASE}-fn-copy"
    dlq_url = f"{queue_url}-dlq"
    assert result["workerFunctionNames"] == f"{BASE}-fn-copy"
    assert result["workerFunctionQueueUrls"] == f"{dlq_url},{queue_url}"
    assert result["workerFunctionMappingUUIDs"] == "esm-copy"

    queues = {c.kwargs["QueueName"]: c.kwargs for c in clients["sqs"].create_queue.call_args_list}
    main = queues[f"{BASE}-fn-copy"]["Attributes"]
    assert main["VisibilityTimeout"] == str(6 * 1800)
    redrive = json.loads(main["RedrivePolicy"])
    assert redrive == {
        "deadLetterTargetArn": f"arn:aws:sqs:us-east-1:{ACCOUNT}:{BASE}-fn-copy-dlq",
        "maxReceiveCount": 3,
    }

    functions = _created_functions(clients)
    copy_fn = functions[f"{BASE}-fn-copy"]
    assert copy_fn["Handler"] == "copy_handler.handler"
    assert (copy_fn["Timeout"], copy_fn["MemorySize"]) == (1800, 3008)
    assert copy_fn["EphemeralStorage"] == {"Size": 1024}
    assert copy_fn["Role"] == ROLE_ARN
    assert copy_fn["Environment"]["Variables"]["WORKER_FUNCTION"] == "copy"
    # The main worker reaches the copy function through its queue.
    main_env = functions[f"{BASE}-poll"]["Environment"]["Variables"]
    assert main_env["COPY_QUEUE_URL"] == queue_url
    assert "WORKER_FUNCTION" not in main_env

    mapping = clients["lambda"].create_event_source_mapping.call_args.kwargs
    assert mapping["EventSourceArn"] == f"arn:aws:sqs:us-east-1:{ACCOUNT}:{BASE}-fn-copy"
    assert mapping["FunctionName"] == f"{BASE}-fn-copy"
    assert mapping["BatchSize"] == 1
    assert mapping["ScalingConfig"] == {"MaximumConcurrency": 8}
    assert mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


def test_the_order_is_queues_role_worker_function_mapping_then_tick(prov, clients):
    _provision(prov)
    names = [
        n
        for n, _a, _k in clients["parent"].mock_calls
        if n
        in {
            "sqs.create_queue",
            "iam.create_role",
            "lambda.create_function",
            "lambda.create_event_source_mapping",
            "scheduler.create_schedule",
        }
    ]
    assert names == [
        "sqs.create_queue",
        "sqs.create_queue",
        "iam.create_role",
        "lambda.create_function",
        "lambda.create_function",
        "lambda.create_event_source_mapping",
        "scheduler.create_schedule",
    ]


def test_the_role_may_use_only_its_own_function_queue(prov, clients):
    _provision(prov)
    document = json.loads(clients["iam"].put_role_policy.call_args.kwargs["PolicyDocument"])
    statements = {s["Sid"]: s for s in document["Statement"]}
    assert statements["WorkerFunctionQueues"]["Resource"] == [
        f"arn:aws:sqs:us-east-1:{ACCOUNT}:{BASE}-fn-copy"
    ]


def test_two_functions_each_get_queues_and_reach_each_others_queue(prov, clients):
    """A function may send to a sibling's queue (Box's copy function sends the report
    function its messages): every function's environment names every queue, and the shared
    role may send to every queue."""
    report = WorkerFunction(name="report", handler="report_handler.handler", timeout_seconds=120)
    clients["lambda"].create_event_source_mapping.side_effect = [
        {"UUID": "esm-copy"},
        {"UUID": "esm-report"},
    ]
    result = _provision(prov, functions=(COPY, report))

    assert result["workerFunctionNames"] == f"{BASE}-fn-copy,{BASE}-fn-report"
    assert result["workerFunctionMappingUUIDs"] == "esm-copy,esm-report"
    queues = {c.kwargs["QueueName"]: c.kwargs for c in clients["sqs"].create_queue.call_args_list}
    assert set(queues) == {
        f"{BASE}-fn-copy",
        f"{BASE}-fn-copy-dlq",
        f"{BASE}-fn-report",
        f"{BASE}-fn-report-dlq",
    }
    assert queues[f"{BASE}-fn-report"]["Attributes"]["VisibilityTimeout"] == str(6 * 120)
    assert clients["lambda"].create_event_source_mapping.call_count == 2

    url = f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/{BASE}-fn-"
    functions = _created_functions(clients)
    for name in (f"{BASE}-poll", f"{BASE}-fn-copy", f"{BASE}-fn-report"):
        env = functions[name]["Environment"]["Variables"]
        assert env["COPY_QUEUE_URL"] == f"{url}copy"
        assert env["REPORT_QUEUE_URL"] == f"{url}report"

    document = json.loads(clients["iam"].put_role_policy.call_args.kwargs["PolicyDocument"])
    statements = {s["Sid"]: s for s in document["Statement"]}
    assert statements["WorkerFunctionQueues"]["Resource"] == [
        f"arn:aws:sqs:us-east-1:{ACCOUNT}:{BASE}-fn-copy",
        f"arn:aws:sqs:us-east-1:{ACCOUNT}:{BASE}-fn-report",
    ]
    assert "sqs:SendMessage" in statements["WorkerFunctionQueues"]["Action"]


def test_no_cap_without_a_concurrency_setting(prov, clients):
    scan = WorkerFunction(name="scan", handler="scan.handler")
    _provision(prov, functions=(scan,))
    mapping = clients["lambda"].create_event_source_mapping.call_args.kwargs
    assert "ScalingConfig" not in mapping


def test_a_type_without_functions_creates_no_queue(prov, clients):
    result = _provision(prov, functions=())
    clients["sqs"].create_queue.assert_not_called()
    clients["lambda"].create_event_source_mapping.assert_not_called()
    assert "workerFunctionNames" not in result
    assert (
        "COPY_QUEUE_URL"
        not in (_created_functions(clients)[f"{BASE}-poll"]["Environment"]["Variables"])
    )


def test_a_failed_mapping_rolls_back_the_function_and_both_queues(prov, clients):
    clients["lambda"].create_event_source_mapping.side_effect = ClientError(
        {"Error": {"Code": "InternalFailure", "Message": "x"}}, "CreateEventSourceMapping"
    )
    with pytest.raises(ClientError):
        _provision(prov)
    deleted_functions = [
        c.kwargs["FunctionName"] for c in clients["lambda"].delete_function.call_args_list
    ]
    assert deleted_functions == [f"{BASE}-fn-copy", f"{BASE}-poll"]
    deleted_queues = [c.kwargs["QueueUrl"] for c in clients["sqs"].delete_queue.call_args_list]
    queue_url = f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/{BASE}-fn-copy"
    assert deleted_queues == [f"{queue_url}-dlq", queue_url]
    clients["iam"].delete_role.assert_called_once()


def test_teardown_removes_mapping_before_function_before_queues(prov, clients):
    queue_url = f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/{BASE}-fn-copy"
    retained = prov.deprovision_connector(
        CONNECTOR_ID,
        {
            "lambdaFunctionName": f"{BASE}-poll",
            "tickScheduleName": f"{BASE}-tick",
            "workerFunctionNames": f"{BASE}-fn-copy",
            "workerFunctionMappingUUIDs": "esm-copy",
            "workerFunctionQueueUrls": f"{queue_url}-dlq,{queue_url}",
        },
    )
    assert retained == []
    order = [
        (n, k.get("UUID") or k.get("FunctionName") or k.get("QueueUrl") or k.get("logGroupName"))
        for n, _a, k in clients["parent"].mock_calls
        if n
        in {
            "lambda.delete_event_source_mapping",
            "lambda.delete_function",
            "sqs.delete_queue",
            "logs.delete_log_group",
        }
    ]
    assert order[:5] == [
        ("lambda.delete_event_source_mapping", "esm-copy"),
        ("lambda.delete_function", f"{BASE}-fn-copy"),
        ("logs.delete_log_group", f"/aws/lambda/{BASE}-fn-copy"),
        ("sqs.delete_queue", f"{queue_url}-dlq"),
        ("sqs.delete_queue", queue_url),
    ]


def test_a_worker_function_left_behind_is_reported_for_the_sweeper(prov, clients):
    clients["lambda"].delete_function.side_effect = ClientError(
        {"Error": {"Code": "InternalFailure", "Message": "x"}}, "DeleteFunction"
    )
    retained = prov.deprovision_connector(
        CONNECTOR_ID, {"workerFunctionNames": f"{BASE}-fn-copy"}, keep_worker=True
    )
    assert ("lambda", f"{BASE}-fn-copy") in retained


def test_an_oversized_environment_is_refused_before_anything_is_built(prov, clients):
    from domain.declaration import ConfigInvalid

    big = {"integrationId": "int-1", "maxCopyRuns": 8, "blob": "x" * 4000}
    with pytest.raises(ConfigInvalid):
        _provision(prov, connector_config=big)
    clients["sqs"].create_queue.assert_not_called()
    clients["iam"].create_role.assert_not_called()
