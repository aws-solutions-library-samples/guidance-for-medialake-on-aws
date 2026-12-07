"""Same-account satellite Lambdas, queues and rules are registered for teardown.

The DeprovisionStack sweeper deletes registry rows in their own region, so the
satellite manager records the redrive Lambda, forwarding DLQ and forwarding rule
of a same-account satellite (spec: runtime-iam-follow-ups), removes the rows on
decommission, and re-points existing satellites' forwarding on SYNC.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

_CONFIG_SRC = Path(__file__).resolve().parents[3] / "src" / "config"
if str(_CONFIG_SRC) not in sys.path:
    sys.path.insert(0, str(_CONFIG_SRC))

import workers.satellite_manager.decommission as decom  # noqa: E402
import workers.satellite_manager.provision as prov  # noqa: E402
import workers.satellite_manager.satellite_roles as roles  # noqa: E402

ACCOUNT = "111122223333"
REGION = "eu-west-1"
PRIMARY_REGION = "us-east-1"
BUS = "ml-dev-events"
FORWARDING_ROLE = f"arn:aws:iam::{ACCOUNT}:role/ml-dev-satellite-event-forwarding"
STEM = "ml-dev"
QUEUE = f"{STEM}-satellite-fwd-dlq-{ACCOUNT}-{REGION}"
QUEUE_URL = f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{QUEUE}"
QUEUE_ARN = f"arn:aws:sqs:{REGION}:{ACCOUNT}:{QUEUE}"
SAT_BUS = f"{STEM}-satellite-bus-{ACCOUNT}-{REGION}"
SAT_BUS_ARN = f"arn:aws:events:{REGION}:{ACCOUNT}:event-bus/{SAT_BUS}"
RULE = f"{STEM}-satellite-fwd-{ACCOUNT}-{REGION}"
RULE_ARN = f"arn:aws:events:{REGION}:{ACCOUNT}:rule/{SAT_BUS}/{RULE}"
FUNCTION = f"{STEM}-satellite-redrive-{ACCOUNT}-{REGION}"
FUNCTION_ARN = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{FUNCTION}"

EXPECTED_ROWS = [
    ("sqs_queue", QUEUE, QUEUE_ARN, REGION, ACCOUNT, {"queue_url": QUEUE_URL}),
    ("eventbridge_rule", RULE, RULE_ARN, REGION, ACCOUNT, {"event_bus_name": SAT_BUS}),
    ("lambda", FUNCTION, FUNCTION_ARN, REGION, ACCOUNT),
]


def _not_found(code: str = "ResourceNotFoundException") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("SATELLITE_FORWARDING_ROLE_ARN", FORWARDING_ROLE)
    for mod in (prov, decom):
        monkeypatch.setattr(mod, "RESOURCE_PREFIX", "ml")
        monkeypatch.setattr(mod, "ENVIRONMENT", "dev")
        monkeypatch.setattr(mod, "PRIMARY_ACCOUNT_ID", ACCOUNT)
        monkeypatch.setattr(mod, "PRIMARY_REGION", PRIMARY_REGION)
        monkeypatch.setattr(mod, "PRIMARY_EVENT_BUS_NAME", BUS)


def _rows(register: MagicMock) -> list[tuple]:
    return [
        tuple(str(a) if i == 0 else a for i, a in enumerate(c.args))
        for c in register.call_args_list
    ]


# ---------------------------------------------------------------------------
# PROVISION
# ---------------------------------------------------------------------------


def _provision(provisioning_role_arn: str | None = None):
    steps = {
        "create_buckets": {"artifact_bucket": "a", "pipeline_io_bucket": "p"},
        "publish_layers": {},
        "create_event_bus": SAT_BUS_ARN,
        "create_forwarding_dlq": {"queue_url": QUEUE_URL, "queue_arn": QUEUE_ARN},
        "create_forwarding_rule": RULE_ARN,
        "deploy_redrive_lambda": FUNCTION_ARN,
        "update_redrive_dlq_url": None,
        "sync_artifacts": None,
        "update_primary_bus_policy": None,
        "verify_health": {},
        "_get_repository": MagicMock(),
        "publish_event": None,
        "_get_credentials": {"aws_access_key_id": "x"} if provisioning_role_arn else None,
    }
    patches = [patch.object(prov, name, return_value=value) for name, value in steps.items()]
    for p in patches:
        p.start()
    try:
        with patch.object(prov, "register_resource") as register:
            prov.provision_satellite_foundation(
                "sat-1", REGION, ACCOUNT, "t-1", provisioning_role_arn=provisioning_role_arn
            )
    finally:
        for p in patches:
            p.stop()
    return register


def test_same_account_provision_registers_the_queue_rule_and_lambda(env):
    register = _provision()
    assert _rows(register) == EXPECTED_ROWS


def test_cross_account_provision_registers_nothing(env):
    register = _provision(provisioning_role_arn="arn:aws:iam::444455556666:role/p")
    register.assert_not_called()


# ---------------------------------------------------------------------------
# DECOMMISSION
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("already_gone", [False, True])
def test_decommission_deregisters_the_rows(env, monkeypatch, already_gone):
    lam, sqs, events = MagicMock(), MagicMock(), MagicMock()
    sqs.get_queue_url.return_value = {"QueueUrl": QUEUE_URL}
    if already_gone:
        lam.delete_function.side_effect = _not_found()
        sqs.get_queue_url.side_effect = _not_found("QueueDoesNotExist")
        events.delete_rule.side_effect = _not_found()
    by_service = {"lambda": lam, "sqs": sqs, "events": events}
    monkeypatch.setattr(decom, "_boto_client", lambda service, *_a, **_k: by_service[service])
    with patch.object(decom, "deregister_resource") as deregister:
        decom.delete_redrive_lambda(REGION, ACCOUNT, None)
        decom.delete_forwarding_dlq(REGION, ACCOUNT, None)
        decom.delete_forwarding_rule(REGION, ACCOUNT, SAT_BUS_ARN, None)
    assert [(str(c.args[0]), c.args[1]) for c in deregister.call_args_list] == [
        ("lambda", FUNCTION),
        ("sqs_queue", QUEUE),
        ("eventbridge_rule", RULE),
    ]


def test_cross_account_decommission_deregisters_nothing(env, monkeypatch):
    clients = MagicMock()
    clients.get_queue_url.return_value = {"QueueUrl": QUEUE_URL}
    monkeypatch.setattr(decom, "_boto_client", lambda *_a, **_k: clients)
    creds = {"aws_access_key_id": "x"}
    with patch.object(decom, "deregister_resource") as deregister:
        decom.delete_redrive_lambda(REGION, ACCOUNT, creds)
        decom.delete_forwarding_dlq(REGION, ACCOUNT, creds)
        decom.delete_forwarding_rule(REGION, ACCOUNT, SAT_BUS_ARN, creds)
    deregister.assert_not_called()


# ---------------------------------------------------------------------------
# Registry helpers
# ---------------------------------------------------------------------------


def test_register_resource_records_region_and_extra_under_the_platform_tenant(monkeypatch):
    monkeypatch.setenv("CONFIG_TABLE_NAME", "config-table")
    with patch("shared_utilities.runtime_registry.RuntimeResourceRegistry.register") as register:
        roles.register_resource(
            "sqs_queue", QUEUE, QUEUE_ARN, REGION, ACCOUNT, {"queue_url": QUEUE_URL}
        )
    kwargs = register.call_args.kwargs
    assert kwargs["tenant_id"] == "platform"
    assert kwargs["service"] == "config"
    assert kwargs["region"] == REGION
    assert kwargs["extra"] == {"queue_url": QUEUE_URL}


@pytest.mark.parametrize("method", ["register", "deregister"])
def test_a_registry_failure_is_logged_and_does_not_raise(monkeypatch, method):
    monkeypatch.setenv("CONFIG_TABLE_NAME", "config-table")
    with (
        patch(
            f"shared_utilities.runtime_registry.RuntimeResourceRegistry.{method}",
            side_effect=RuntimeError("table unavailable"),
        ),
        patch.object(roles.logger, "warning") as warning,
    ):
        if method == "register":
            roles.register_resource("lambda", FUNCTION, FUNCTION_ARN, REGION, ACCOUNT)
        else:
            roles.deregister_resource("lambda", FUNCTION)
    warning.assert_called_once()


# ---------------------------------------------------------------------------
# SYNC convergence
# ---------------------------------------------------------------------------


@pytest.fixture
def sync_clients(env, monkeypatch):
    events, sqs, lam = MagicMock(name="events"), MagicMock(name="sqs"), MagicMock(name="lambda")
    events.describe_event_bus.return_value = {"Arn": SAT_BUS_ARN}
    events.put_rule.return_value = {"RuleArn": RULE_ARN}
    sqs.get_queue_url.return_value = {"QueueUrl": QUEUE_URL}
    sqs.get_queue_attributes.return_value = {"Attributes": {"QueueArn": QUEUE_ARN}}
    lam.get_function_configuration.return_value = {
        "Environment": {"Variables": {"DLQ_QUEUE_URL": "", "ENVIRONMENT": "dev"}}
    }
    by_service = {"events": events, "sqs": sqs, "lambda": lam}
    monkeypatch.setattr(prov, "_boto_client", lambda service, *_a, **_k: by_service[service])
    return by_service


def test_sync_retargets_the_rule_sets_the_dlq_url_and_reregisters(sync_clients):
    with patch.object(prov, "register_resource") as register:
        assert prov.converge_same_account_satellite(REGION, ACCOUNT) == "converged"
    (target,) = sync_clients["events"].put_targets.call_args.kwargs["Targets"]
    assert target["RoleArn"] == FORWARDING_ROLE
    assert target["DeadLetterConfig"] == {"Arn": QUEUE_ARN}
    env_vars = sync_clients["lambda"].update_function_configuration.call_args.kwargs["Environment"][
        "Variables"
    ]
    assert env_vars["DLQ_QUEUE_URL"] == QUEUE_URL
    assert _rows(register) == EXPECTED_ROWS
    # The queue policy that lets EventBridge dead-letter into the DLQ is re-put.
    sync_clients["sqs"].set_queue_attributes.assert_called_once_with(
        QueueUrl=QUEUE_URL, Attributes={"Policy": prov.forwarding_dlq_policy(REGION, ACCOUNT)}
    )


def test_sync_fails_loudly_on_a_dlq_url_failure_after_registering_the_rows(sync_clients):
    """The resources exist whether or not the DLQ URL lands, so their teardown rows are
    written first; the failure then surfaces instead of reporting "converged"."""
    sync_clients["lambda"].update_function_configuration.side_effect = ClientError(
        {"Error": {"Code": "ResourceConflictException", "Message": "busy"}},
        "UpdateFunctionConfiguration",
    )
    with patch.object(prov, "register_resource") as register, pytest.raises(ClientError):
        prov.converge_same_account_satellite(REGION, ACCOUNT)
    assert _rows(register) == EXPECTED_ROWS


def test_sync_without_a_satellite_bus_is_absent(sync_clients):
    sync_clients["events"].describe_event_bus.side_effect = _not_found()
    with patch.object(prov, "register_resource") as register:
        assert prov.converge_same_account_satellite(REGION, ACCOUNT) == "absent"
    sync_clients["events"].put_rule.assert_not_called()
    register.assert_not_called()


@pytest.mark.parametrize("code", ["AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist"])
def test_sync_with_a_bus_but_no_dlq_is_absent(sync_clients, code):
    sync_clients["sqs"].get_queue_url.side_effect = _not_found(code)
    with patch.object(prov, "register_resource") as register:
        assert prov.converge_same_account_satellite(REGION, ACCOUNT) == "absent"
    sync_clients["events"].put_targets.assert_not_called()
    register.assert_not_called()


def test_sync_still_raises_on_other_dlq_errors(sync_clients):
    sync_clients["sqs"].get_queue_url.side_effect = _not_found("AccessDenied")
    with pytest.raises(ClientError):
        prov.converge_same_account_satellite(REGION, ACCOUNT)


# ---------------------------------------------------------------------------
# Forwarding DLQ queue policy
# ---------------------------------------------------------------------------


def test_the_dlq_policy_admits_only_this_satellites_forwarding_rule():
    policy = json.loads(prov.forwarding_dlq_policy(REGION, ACCOUNT))
    [stmt] = policy["Statement"]
    assert stmt["Effect"] == "Allow"
    assert stmt["Principal"] == {"Service": "events.amazonaws.com"}
    assert stmt["Action"] == "sqs:SendMessage"
    assert stmt["Resource"] == QUEUE_ARN
    assert stmt["Condition"] == {"ArnEquals": {"aws:SourceArn": RULE_ARN}}


def test_a_new_dlq_is_created_with_the_policy(sync_clients):
    prov.create_forwarding_dlq(REGION, ACCOUNT, None)
    attributes = sync_clients["sqs"].create_queue.call_args.kwargs["Attributes"]
    assert attributes["Policy"] == prov.forwarding_dlq_policy(REGION, ACCOUNT)
    sync_clients["sqs"].set_queue_attributes.assert_not_called()


def test_an_existing_dlq_gets_the_policy(sync_clients):
    sync_clients["sqs"].create_queue.side_effect = _not_found("QueueAlreadyExists")
    prov.create_forwarding_dlq(REGION, ACCOUNT, None)
    sync_clients["sqs"].set_queue_attributes.assert_called_once_with(
        QueueUrl=QUEUE_URL, Attributes={"Policy": prov.forwarding_dlq_policy(REGION, ACCOUNT)}
    )


def test_a_regional_same_account_sync_reports_forwarding(sync_clients):
    event = {"action": "SYNC", "region": REGION, "account_id": ACCOUNT}
    with (
        patch.object(prov, "converge_redrive_role", return_value="converged"),
        patch.object(prov, "register_resource"),
    ):
        result = prov.handler(event, MagicMock())
    assert result == {"status": "synced", "redrive_role": "converged", "forwarding": "converged"}


# ---------------------------------------------------------------------------
# Forwarding target role
# ---------------------------------------------------------------------------


def test_same_account_rule_without_the_forwarding_role_fails_before_eventbridge(
    sync_clients, monkeypatch
):
    monkeypatch.delenv("SATELLITE_FORWARDING_ROLE_ARN")
    with pytest.raises(RuntimeError, match="SATELLITE_FORWARDING_ROLE_ARN"):
        prov.create_forwarding_rule(REGION, ACCOUNT, SAT_BUS_ARN, None)
    assert sync_clients["events"].method_calls == []


# ---------------------------------------------------------------------------
# DLQ URL on a just-created redrive Lambda
# ---------------------------------------------------------------------------


def test_dlq_url_update_waits_until_the_new_function_is_active():
    """Provisioning sets the DLQ URL right after create_function, while the function is
    Pending; Lambda rejects that update with ResourceConflictException,
    so the update must wait for Active first."""
    client = MagicMock()
    calls: list[str] = []
    waiter = MagicMock()
    waiter.wait.side_effect = lambda **kw: calls.append(f"wait:{kw['FunctionName']}")
    client.get_waiter.side_effect = lambda name: calls.append(f"waiter:{name}") or waiter
    client.get_function_configuration.side_effect = lambda **kw: (
        calls.append("get") or {"Environment": {"Variables": {"KEEP": "1"}}}
    )
    client.update_function_configuration.side_effect = lambda **kw: calls.append("update")
    with patch.object(prov, "_boto_client", return_value=client):
        prov.update_redrive_dlq_url(REGION, FUNCTION, QUEUE_URL, None)
    assert calls == ["waiter:function_active_v2", f"wait:{FUNCTION}", "get", "update"]
    client.update_function_configuration.assert_called_once_with(
        FunctionName=FUNCTION,
        Environment={"Variables": {"KEEP": "1", "DLQ_QUEUE_URL": QUEUE_URL}},
    )


def test_dlq_url_update_raises_when_the_function_never_becomes_active():
    """A redrive Lambda left without DLQ_QUEUE_URL cannot redrive, so provisioning
    and SYNC must fail loudly rather than report success."""
    from botocore.exceptions import WaiterError

    client = MagicMock()
    client.get_waiter.return_value.wait.side_effect = WaiterError(
        name="FunctionActiveV2", reason="Max attempts exceeded", last_response={}
    )
    with patch.object(prov, "_boto_client", return_value=client), pytest.raises(WaiterError):
        prov.update_redrive_dlq_url(REGION, FUNCTION, QUEUE_URL, None)
    client.update_function_configuration.assert_not_called()


def test_dlq_url_update_raises_when_lambda_refuses_the_update():
    from botocore.exceptions import ClientError

    client = MagicMock()
    client.get_function_configuration.return_value = {"Environment": {"Variables": {}}}
    client.update_function_configuration.side_effect = ClientError(
        {"Error": {"Code": "ResourceConflictException", "Message": "update in progress"}},
        "UpdateFunctionConfiguration",
    )
    with patch.object(prov, "_boto_client", return_value=client), pytest.raises(ClientError):
        prov.update_redrive_dlq_url(REGION, FUNCTION, QUEUE_URL, None)
