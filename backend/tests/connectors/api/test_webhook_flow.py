"""Store-webhook activation and deactivation in the provisioning worker.

The record and the ``WEBHOOK#`` row are a real repository over moto's DynamoDB, and the
runtime registry writes real rows into the same table, so every conditional write,
the lease and the registration are what DynamoDB says. AWS resource calls (the
provisioner), the webhooks service, the worker and its environment are stand-ins that
record the order of every call.
"""

from __future__ import annotations

import importlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError, WaiterError
from moto import mock_aws

from connectors.api.repository import ConnectorRepository
from connectors.domain import webhook_lifecycle as hooks
from connectors.domain.declaration import ConnectorDeclaration
from connectors.domain.keys import connector_pk

_SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"
TABLE = "test-connectors"
TENANT, CID = "t1", "c0ffee12-3456-4789-abcd-ef0123456789"
PK = connector_pk(TENANT, CID)
NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
FUNCTION = "ml-dev-connector-c0ffee12-poll"
QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-c0ffee12-hooks.fifo"
QUEUE_ARN = "arn:aws:sqs:us-east-1:1:ml-dev-connector-c0ffee12-hooks.fifo"
DLQ_URL = "https://sqs.us-east-1.amazonaws.com/1/ml-dev-connector-c0ffee12-hooks-dlq.fifo"
DLQ_ARN = "arn:aws:sqs:us-east-1:1:ml-dev-connector-c0ffee12-hooks-dlq.fifo"
SECRET_NAME = f"ml-dev/{TENANT}/connector/{CID}/webhook-key"
SECRET_ARN = f"arn:aws:secretsmanager:us-east-1:1:secret:{SECRET_NAME}-AbC123"
ENDPOINT_URL = "https://hooks.example/hooks/ep_1"
FIELDS = {
    "hooks_queue_url": QUEUE_URL,
    "hooks_dlq_url": DLQ_URL,
    "hooks_event_source_mapping_uuid": "esm-1",
    "webhook_key_secret_arn": SECRET_ARN,
    "webhook_endpoint_id": "ep_1",
    "webhook_endpoint_url": ENDPOINT_URL,
}


def _ago(minutes: float = 0, seconds: float = 0) -> str:
    return hooks.iso(NOW - timedelta(minutes=minutes, seconds=seconds))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("WEBHOOKS_INGRESS_ROLE_NAME", "ml-dev-webhooks-ingress")
    for path in (str(_SRC / "api"), str(_SRC)):
        monkeypatch.syspath_prepend(path)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        table = ddb.Table(TABLE)
        repo = ConnectorRepository(connectors_table_name=TABLE, version_table_name="versions")

        manager = MagicMock()
        prov = manager.prov
        prov.worker_timeout_seconds.return_value = 60
        prov.create_hooks_dlq.return_value = {"url": DLQ_URL, "arn": DLQ_ARN}
        prov.create_hooks_queue.return_value = {"url": QUEUE_URL, "arn": QUEUE_ARN}
        prov.create_webhook_key_secret.return_value = SECRET_ARN
        prov.create_hooks_event_source_mapping.return_value = "esm-1"
        for name in (
            "delete_hooks_mapping",
            "delete_hooks_queue",
            "delete_webhook_key_secret",
            "set_tick_interval",
        ):
            getattr(prov, name).return_value = True
        prov.delete_worker.return_value = []
        prov.hooks_queue_url.return_value = QUEUE_URL
        prov.hooks_dlq_url.return_value = DLQ_URL

        handler = ModuleType("handler")
        handler.logger = manager.logger
        handler.provisioner = prov
        handler.repository = repo
        handler._parse_lambda_layers = MagicMock(return_value=[])
        # A connector type with no ``webhook`` declaration (TAMS): the platform's own key.
        handler.declaration_for = lambda _item: ConnectorDeclaration()
        # provisioning_flow imports the lifecycle-event builder; these flows record none.
        handler.recording = lambda detail_type, performed_by, **_kw: (lambda after: [], [])
        monkeypatch.setitem(sys.modules, "handler", handler)
        worker_config = ModuleType("infra.worker_config")
        worker_config.push_worker_config = manager.push_worker_config
        worker_config.worker_variables = manager.worker_variables
        worker_config.set_worker_max_concurrency = MagicMock()
        monkeypatch.setitem(sys.modules, "infra.worker_config", worker_config)
        monkeypatch.setitem(sys.modules, "domain", sys.modules["connectors.domain"])
        for name in ("webhook_flow", "provisioning_flow", "webhook_endpoints"):
            monkeypatch.delitem(sys.modules, name, raising=False)
        flow = importlib.import_module("webhook_flow")

        from shared_utilities.runtime_registry import RuntimeResourceRegistry

        registry = RuntimeResourceRegistry(table_name=TABLE, region="us-east-1")
        monkeypatch.setattr(flow, "_connector_registry", lambda: registry)
        monkeypatch.setattr(flow, "now_utc", lambda: NOW)
        monkeypatch.setattr(flow, "refresh_connector_role_policy", manager.refresh)
        monkeypatch.setattr(flow, "_worker_lambda", lambda: "worker-client")
        endpoints = manager.endpoints
        endpoints.EndpointCallFailed = flow.endpoints.EndpointCallFailed
        endpoints.create_endpoint.return_value = SimpleNamespace(
            endpoint_id="ep_1", url=ENDPOINT_URL, status="active", existing=False
        )
        monkeypatch.setattr(flow, "endpoints", endpoints)

        state = {"variables": {}}

        def push(item, config, **kwargs):
            state["variables"].update(kwargs.get("set_variables") or {})
            for name in kwargs.get("remove_variables") or ():
                state["variables"].pop(name, None)
            return True

        manager.push_worker_config.side_effect = push
        manager.worker_variables.side_effect = lambda item: dict(state["variables"])

        def worker(item, action, payload=None, **kwargs):
            if action == "webhook_activate":
                table.put_item(
                    Item={
                        "PK": PK,
                        "SK": hooks.WEBHOOK_ROW_SK,
                        "state": "pending",
                        "webhook_id": "wh-1",
                    }
                )
                return {"webhookId": "wh-1"}
            return {}

        manager.invoke_worker.side_effect = worker
        monkeypatch.setattr(flow, "invoke_worker", manager.invoke_worker)
        yield SimpleNamespace(
            flow=flow,
            repo=repo,
            table=table,
            manager=manager,
            prov=prov,
            endpoints=endpoints,
            registry=registry,
            variables=state["variables"],
        )


def _record(env, webhook: dict | None, **fields) -> None:
    item = {
        "PK": PK,
        "SK": "INFO",
        "connector_id": CID,
        "tenant_id": TENANT,
        "status": "active",
        "connector_type": "tams",
        "config": {"integrationId": "i", "ingestMode": "webhook", "pollIntervalMinutes": 2},
        "lambda_function_name": FUNCTION,
        "lambda_function_arn": f"arn:aws:lambda:us-east-1:1:function:{FUNCTION}",
        "tick_schedule_name": "ml-dev-connector-c0ffee12-tick",
    }
    if webhook is not None:
        item["webhook"] = webhook
    item.update(fields)
    env.table.put_item(Item=item)


def _activating(minutes: float = 1, **extra) -> dict:
    return {"state": "activating", "attempt_id": "a1", "requested_at": _ago(minutes), **extra}


def _event(**extra) -> dict:
    return {
        "action": "webhook-activate",
        "tenantId": TENANT,
        "connectorId": CID,
        "attemptId": "a1",
        "userId": "u1",
        **extra,
    }


def _stored(env) -> dict:
    return env.table.get_item(Key={"PK": PK, "SK": "INFO"})["Item"]


def _row(env) -> dict | None:
    return env.table.get_item(Key={"PK": PK, "SK": hooks.WEBHOOK_ROW_SK}).get("Item")


def _registered(env) -> set[tuple[str, str]]:
    items = env.table.scan()["Items"]
    return {
        (i["resource_type"], i["physical_id"]) for i in items if i["SK"].startswith("RESOURCE#")
    }


def _calls(env) -> list[str]:
    """The order of AWS, service and worker calls (not logging)."""
    names = []
    for call in env.manager.mock_calls:
        name = call[0]
        if name.startswith("logger") or not name:
            continue
        names.append(f"worker:{call.args[1]}" if name == "invoke_worker" else name)
    return names


def _logged(env, event: str) -> bool:
    return any(
        call.args and call.args[0] == event
        for name in ("info", "warning", "error", "debug")
        for call in getattr(env.manager.logger, name).call_args_list
    )


class TestActivation:
    def test_it_runs_in_order_and_commits(self, env) -> None:
        _record(env, _activating())

        result = env.flow.run_activate(_event(), None)

        assert result["status"] == "active", result
        assert _calls(env) == [
            "prov.worker_timeout_seconds",
            "prov.create_hooks_dlq",
            "prov.create_hooks_queue",
            "prov.create_webhook_key_secret",
            "endpoints.create_endpoint",
            "refresh",
            "push_worker_config",
            "worker_variables",
            "worker:webhook_activate",
            "prov.create_hooks_event_source_mapping",
            "prov.set_tick_interval",
            "prov.set_hooks_mapping_enabled",
        ]
        record = _stored(env)
        assert record["webhook"]["state"] == "active"
        assert "run_id" not in record["webhook"]
        assert {k: record[k] for k in FIELDS} == FIELDS
        # The hooks resources never land where the pause toggle and the plain delete look.
        for field in (
            "event_source_mapping_uuid",
            "sqs_queue_url",
            "dlq_tier1_url",
            "dlq_tier2_url",
        ):
            assert field not in record
        assert _row(env)["state"] == "active"
        assert _registered(env) == {
            ("sqs_queue", "ml-dev-connector-c0ffee12-hooks.fifo"),
            ("sqs_queue", "ml-dev-connector-c0ffee12-hooks-dlq.fifo"),
            ("secret", SECRET_NAME),
            ("event_source_mapping", "esm-1"),
        }
        env.prov.set_tick_interval.assert_called_once_with(
            "ml-dev-connector-c0ffee12-tick", minutes=5
        )
        env.prov.create_hooks_event_source_mapping.assert_called_once_with(
            queue_arn=QUEUE_ARN, function_name=FUNCTION
        )
        env.prov.set_hooks_mapping_enabled.assert_called_once_with("esm-1", enabled=True)
        assert env.variables == {
            "HOOKS_QUEUE_URL": QUEUE_URL,
            "WEBHOOK_KEY_SECRET_ARN": SECRET_ARN,
            "WEBHOOK_ENDPOINT_URL": ENDPOINT_URL,
        }
        push = env.manager.push_worker_config.call_args
        assert push.args[1] is None  # CONNECTOR_CONFIG and every other variable kept
        assert push.kwargs["pre_wait"] == {"Delay": 2, "MaxAttempts": 5}
        worker_call = env.manager.invoke_worker.call_args_list[0]
        assert worker_call.args[2] == {"queueUrl": QUEUE_URL}

    def test_an_endpoint_left_by_an_earlier_attempt_is_replaced(self, env) -> None:
        _record(env, _activating())
        env.endpoints.create_endpoint.side_effect = [
            SimpleNamespace(endpoint_id="ep_old", url="u", status="active", existing=True),
            SimpleNamespace(endpoint_id="ep_1", url=ENDPOINT_URL, status="active", existing=False),
        ]
        assert env.flow.run_activate(_event(), None)["status"] == "active"
        env.endpoints.delete_endpoint.assert_called_once_with(TENANT, "ep_old")
        assert _stored(env)["webhook_endpoint_id"] == "ep_1"

    @pytest.mark.parametrize(
        ("step", "reason"),
        [
            ("dlq", "QUEUE_RECENTLY_DELETED"),
            ("queue", "QUEUE_RECENTLY_DELETED"),
            ("secret", "WEBHOOK_KEY_NAME_IN_USE"),
            ("endpoint", "WEBHOOK_ENDPOINT_FAILED"),
            ("environment", "WORKER_UPDATE_TIMEOUT"),
            ("lost-environment", "WEBHOOK_WORKER_UNCONFIGURED"),
            ("worker", "WEBHOOK_GATE_UNVERIFIED"),
            ("mapping", "WEBHOOK_PROVISIONING_FAILED"),
            ("enable", "WEBHOOK_PROVISIONING_FAILED"),
        ],
    )
    def test_a_failure_at_any_step_rolls_everything_back(self, env, step, reason) -> None:
        _record(env, _activating())
        failed = env.flow.hooks.WebhookStepFailed
        if step == "dlq":
            env.prov.create_hooks_dlq.side_effect = failed(reason)
        elif step == "queue":
            env.prov.create_hooks_queue.side_effect = failed(reason)
        elif step == "secret":
            env.prov.create_webhook_key_secret.side_effect = failed(reason)
        elif step == "endpoint":
            env.endpoints.create_endpoint.side_effect = env.flow.endpoints.EndpointCallFailed("x")
        elif step == "environment":
            env.manager.push_worker_config.side_effect = WaiterError("w", "timed out", {})
        elif step == "lost-environment":
            env.manager.worker_variables.side_effect = lambda item: {}
        elif step == "worker":
            env.manager.invoke_worker.side_effect = env.flow.WorkerCallFailed(
                502, "WEBHOOK_GATE_UNVERIFIED", "the gate answered 202"
            )
        elif step == "mapping":
            env.prov.create_hooks_event_source_mapping.side_effect = ClientError(
                {"Error": {"Code": "InvalidParameterValueException"}}, "Create"
            )
        elif step == "enable":
            env.prov.set_hooks_mapping_enabled.side_effect = ClientError(
                {"Error": {"Code": "ServiceException"}}, "Update"
            )

        result = env.flow.run_activate(_event(), None)

        assert result == {
            "connectorId": CID,
            "attemptId": "a1",
            "status": "failed",
            "reason": reason,
        }
        record = _stored(env)
        assert record["webhook"]["state"] == "activation_failed"
        assert record["webhook"]["last_error"] == {
            "code": "WEBHOOK_ACTIVATION_FAILED",
            "reason": reason,
        }
        assert "run_id" not in record["webhook"]
        assert not set(FIELDS) & set(record)
        assert _row(env) is None  # without the row the worker polls
        assert _registered(env) == set()
        if step == "lost-environment":
            assert env.manager.push_worker_config.call_count >= 3  # merge, repair, restore
        if step in ("environment", "lost-environment", "worker", "mapping", "enable"):
            last_push = env.manager.push_worker_config.call_args
            assert set(last_push.kwargs["remove_variables"]) == set(hooks.WORKER_VARIABLES)
        if step == "enable":
            # The commit moved the tick; the rollback moved it back to the poll interval.
            assert env.prov.set_tick_interval.call_args_list[-1].kwargs == {"minutes": 2}
            env.manager.invoke_worker.assert_any_call(
                dict(env.flow._worker_item(_stored(env))),
                "webhook_deactivate",
                {"webhookId": "wh-1"},
                lambda_client="worker-client",
            )

    def test_a_worker_that_registered_then_failed_has_its_store_webhook_deleted(self, env) -> None:
        _record(env, _activating())

        def registers_then_times_out(item, action, payload=None, **kwargs):
            if action == "webhook_activate":
                env.table.put_item(
                    Item={
                        "PK": PK,
                        "SK": hooks.WEBHOOK_ROW_SK,
                        "state": "pending",
                        "webhook_id": "wh-9",
                    }
                )
                raise env.flow.WorkerCallFailed(504, "WORKER_TIMEOUT", "no answer")
            return {}

        env.manager.invoke_worker.side_effect = registers_then_times_out
        assert env.flow.run_activate(_event(), None)["reason"] == "WORKER_TIMEOUT"
        deletes = [
            c for c in env.manager.invoke_worker.call_args_list if c.args[1] == "webhook_deactivate"
        ]
        assert [c.args[2] for c in deletes] == [{"webhookId": "wh-9"}]
        assert _row(env) is None

    def test_step_six_never_runs_before_the_environment_held(self, env) -> None:
        _record(env, _activating())
        env.manager.push_worker_config.side_effect = WaiterError("w", "timed out", {})
        env.flow.run_activate(_event(), None)
        actions = [c.args[1] for c in env.manager.invoke_worker.call_args_list]
        assert "webhook_activate" not in actions


class TestStepOne:
    @pytest.mark.parametrize(
        "record",
        [
            None,
            {"status": "deleted", "webhook": _activating()},
            {"webhook": _activating(attempt_id="a2")},
            {"webhook": {**_activating(), "state": "activation_failed"}},
        ],
        ids=["missing", "deleted", "newer-attempt", "no-longer-activating"],
    )
    def test_it_stops_and_does_nothing(self, env, record) -> None:
        if record is not None:
            webhook = record.pop("webhook")
            _record(env, webhook, **record)
        before = env.table.scan()["Items"]
        result = env.flow.run_activate(_event(), None)
        assert result["reason"] == "SUPERSEDED"
        assert _calls(env) == []
        assert env.table.scan()["Items"] == before
        assert _logged(env, "webhook_attempt_superseded")

    def test_an_attempt_five_minutes_old_stops_with_nothing_created_or_written(self, env) -> None:
        _record(env, _activating(5), **FIELDS)
        env.table.put_item(
            Item={"PK": PK, "SK": hooks.WEBHOOK_ROW_SK, "state": "pending", "webhook_id": "wh-0"}
        )
        before = env.table.scan()["Items"]
        result = env.flow.run_activate(_event(), None)
        assert result["reason"] == "EXPIRED"
        assert _calls(env) == []
        assert env.table.scan()["Items"] == before
        assert _logged(env, "webhook_attempt_expired")

    def test_an_attempt_three_minutes_old_proceeds(self, env) -> None:
        _record(env, _activating(3))
        assert env.flow.run_activate(_event(), None)["status"] == "active"

    def test_a_second_run_of_the_same_attempt_does_nothing(self, env) -> None:
        _record(env, _activating(run_id="r-first", run_started_at=_ago(seconds=30)))
        result = env.flow.run_activate(_event(), None)
        assert result["reason"] == "RUNNING"
        assert _calls(env) == []
        assert _stored(env)["webhook"]["run_id"] == "r-first"
        assert _logged(env, "webhook_attempt_running")

    def test_a_lease_older_than_330_seconds_is_taken_over(self, env) -> None:
        _record(env, _activating(3, run_id="r-old", run_started_at=_ago(seconds=331)))
        assert env.flow.run_activate(_event(), None)["status"] == "active"

    def test_a_run_that_raises_frees_the_lease_and_the_retry_proceeds(
        self, env, monkeypatch
    ) -> None:
        _record(env, _activating())
        real = env.flow._activate
        monkeypatch.setattr(env.flow, "_activate", MagicMock(side_effect=RuntimeError("boom")))
        with pytest.raises(RuntimeError):
            env.flow.run_activate(_event(), None)
        assert "run_id" not in _stored(env)["webhook"]
        monkeypatch.setattr(env.flow, "_activate", real)
        assert env.flow.run_activate(_event(), None)["status"] == "active"

    def test_a_failed_release_is_logged_and_never_hides_the_runs_exception(
        self, env, monkeypatch
    ) -> None:
        _record(env, _activating())
        monkeypatch.setattr(env.flow, "_activate", MagicMock(side_effect=ValueError("own")))
        monkeypatch.setattr(
            env.repo, "release_webhook_lease", MagicMock(side_effect=RuntimeError("ddb"))
        )
        with pytest.raises(ValueError, match="own"):
            env.flow.run_activate(_event(), None)
        assert _logged(env, "webhook_lease_release_failed")

    def test_a_retry_rolls_back_what_an_earlier_attempt_left(self, env) -> None:
        _record(env, _activating(), **FIELDS)
        env.table.put_item(
            Item={"PK": PK, "SK": hooks.WEBHOOK_ROW_SK, "state": "pending", "webhook_id": "wh-old"}
        )
        env.registry.register(
            tenant_id=TENANT,
            service="connectors",
            resource_type="event_source_mapping",
            physical_id="esm-old",
            parent_entity_id=CID,
        )

        assert env.flow.run_activate(_event(), None)["status"] == "active"

        calls = _calls(env)
        first_create = calls.index("prov.create_hooks_dlq")
        cleanup = calls[:first_create]
        assert "worker:webhook_deactivate" in cleanup
        assert "endpoints.delete_endpoint" in cleanup
        assert cleanup.count("prov.delete_hooks_queue") == 2
        assert "prov.delete_webhook_key_secret" in cleanup
        deleted = {c.args[0] for c in env.prov.delete_hooks_mapping.call_args_list}
        assert deleted == {"esm-1", "esm-old"}
        assert ("event_source_mapping", "esm-old") not in _registered(env)

    def test_the_first_attempt_keeps_the_mappings_of_the_types_own_functions(self, env) -> None:
        _record(env, _activating(), worker_function_mapping_uuids="esm-copy,esm-other")
        for mapping in ("esm-copy", "esm-other"):
            env.registry.register(
                tenant_id=TENANT,
                service="connectors",
                resource_type="event_source_mapping",
                physical_id=mapping,
                parent_entity_id=CID,
            )

        assert env.flow.run_activate(_event(), None)["status"] == "active"

        env.prov.delete_hooks_mapping.assert_not_called()
        assert {
            ("event_source_mapping", "esm-copy"),
            ("event_source_mapping", "esm-other"),
        } <= _registered(env)


class TestConditionalWrites:
    def test_a_refused_commit_still_rolls_back_and_writes_nothing(self, env) -> None:
        _record(env, _activating())

        def newer_attempt_wins(**kwargs):
            # Simulates a takeover: the record moves to another attempt mid-run.
            env.table.update_item(
                Key={"PK": PK, "SK": "INFO"},
                UpdateExpression="SET webhook.attempt_id = :a",
                ExpressionAttributeValues={":a": "a2"},
            )
            return "esm-1"

        env.prov.create_hooks_event_source_mapping.side_effect = newer_attempt_wins
        result = env.flow.run_activate(_event(), None)
        assert result["reason"] == "SUPERSEDED"
        record = _stored(env)
        assert record["webhook"]["state"] == "activating"
        assert record["webhook"]["attempt_id"] == "a2"
        assert "last_error" not in record["webhook"]
        env.prov.delete_hooks_mapping.assert_called_once()
        env.prov.delete_webhook_key_secret.assert_called_once()
        assert _row(env) is None
        assert _logged(env, "webhook_attempt_superseded")

    def test_a_soft_delete_mid_run_writes_nothing_and_creates_no_stub(self, env) -> None:
        _record(env, _activating())

        def deleted_meanwhile(*args, **kwargs):
            env.table.update_item(
                Key={"PK": PK, "SK": "INFO"},
                UpdateExpression="SET #s = :d",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":d": "deleted"},
            )
            return {"url": DLQ_URL, "arn": DLQ_ARN}

        env.prov.create_hooks_dlq.side_effect = deleted_meanwhile
        assert env.flow.run_activate(_event(), None)["reason"] == "SUPERSEDED"
        record = _stored(env)
        assert "hooks_dlq_url" not in record
        assert record["webhook"]["state"] == "activating"
        env.prov.create_hooks_queue.assert_not_called()
        env.prov.delete_hooks_queue.assert_called_once_with(DLQ_URL)


def _deactivating(minutes: float = 1, reason: str = "mode_switch", **extra) -> dict:
    return {
        "state": "deactivating",
        "reason": reason,
        "attempt_id": "a2",
        "requested_at": _ago(minutes),
        **extra,
    }


def _deactivate_event() -> dict:
    return {
        "action": "webhook-deactivate",
        "reason": "mode_switch",
        "tenantId": TENANT,
        "connectorId": CID,
        "attemptId": "a2",
    }


class TestModeSwitch:
    def _seed(self, env, minutes: float = 1, **extra) -> None:
        _record(env, _deactivating(minutes, **extra), **FIELDS)
        env.table.put_item(
            Item={
                "PK": PK,
                "SK": hooks.WEBHOOK_ROW_SK,
                "state": "deactivating",
                "webhook_id": "wh-1",
                "store_host": "store.example",
            }
        )
        for rtype, physical in (
            ("sqs_queue", "ml-dev-connector-c0ffee12-hooks.fifo"),
            ("sqs_queue", "ml-dev-connector-c0ffee12-hooks-dlq.fifo"),
            ("secret", SECRET_NAME),
            ("event_source_mapping", "esm-1"),
        ):
            env.registry.register(
                tenant_id=TENANT,
                service="connectors",
                resource_type=rtype,
                physical_id=physical,
                parent_entity_id=CID,
            )
        env.variables.update(dict.fromkeys(hooks.WORKER_VARIABLES, "x"))

    def test_it_tears_down_in_order_and_clears_the_record(self, env) -> None:
        self._seed(env)
        assert env.flow.run_deactivate(_deactivate_event(), None)["status"] == "deactivated"
        assert _calls(env) == [
            "prov.delete_hooks_mapping",
            "worker:webhook_deactivate",
            "endpoints.delete_endpoint",
            "prov.delete_hooks_queue",
            "prov.delete_hooks_queue",
            "prov.delete_webhook_key_secret",
            "push_worker_config",
            "refresh",
            "prov.set_tick_interval",
        ]
        record = _stored(env)
        assert "webhook" not in record
        assert not set(FIELDS) & set(record)
        assert _row(env) is None
        assert _registered(env) == set()
        assert env.variables == {}
        env.prov.set_tick_interval.assert_called_once_with(
            "ml-dev-connector-c0ffee12-tick", minutes=2
        )
        refreshed = env.manager.refresh.call_args.args[0]
        assert not set(FIELDS) & set(refreshed)

    def test_five_minutes_old_it_deletes_nothing(self, env) -> None:
        self._seed(env, minutes=5)
        assert env.flow.run_deactivate(_deactivate_event(), None)["reason"] == "EXPIRED"
        assert _calls(env) == []
        assert _stored(env)["webhook"]["state"] == "deactivating"

    def test_three_minutes_old_it_proceeds(self, env) -> None:
        self._seed(env, minutes=3)
        assert env.flow.run_deactivate(_deactivate_event(), None)["status"] == "deactivated"

    def test_a_second_run_finds_the_lease_and_deletes_nothing(self, env) -> None:
        self._seed(env, run_id="r-first", run_started_at=_ago(seconds=20))
        assert env.flow.run_deactivate(_deactivate_event(), None)["reason"] == "RUNNING"
        assert _calls(env) == []

    def test_activation_straight_after_a_switch_to_poll_reaches_active(self, env) -> None:
        self._seed(env)
        env.flow.run_deactivate(_deactivate_event(), None)
        env.manager.reset_mock()
        env.table.update_item(
            Key={"PK": PK, "SK": "INFO"},
            UpdateExpression="SET webhook = :w",
            ExpressionAttributeValues={":w": _activating()},
        )
        assert env.flow.run_activate(_event(), None)["status"] == "active"
        # A clean start: nothing left to roll back first.
        assert _calls(env)[0] == "prov.worker_timeout_seconds"


class TestDeleteJob:
    def _event(self, **snapshot) -> dict:
        return {
            "action": "webhook-deactivate",
            "reason": "delete",
            "tenantId": TENANT,
            "connectorId": CID,
            "snapshot": {
                "tenantId": TENANT,
                "connectorId": CID,
                "webhookId": "wh-1",
                "endpointId": "ep_1",
                "workerFunctionName": FUNCTION,
                "workerRoleName": "ml-dev-connector-c0ffee12-role",
                "hooksQueueUrl": QUEUE_URL,
                "hooksDlqUrl": DLQ_URL,
                "hooksMappingUuid": "esm-1",
                "secretArn": SECRET_ARN,
                **snapshot,
            },
        }

    def test_it_works_from_the_snapshot_and_deletes_the_worker_last(self, env) -> None:
        _record(env, _deactivating(20, reason="delete"), status="deleted")
        before = _stored(env)
        result = env.flow.run_deactivate(self._event(), None)
        assert result["status"] == "deactivated"
        assert _calls(env) == [
            "prov.delete_hooks_mapping",
            "worker:webhook_deactivate",
            "endpoints.delete_endpoint",
            "prov.delete_hooks_queue",
            "prov.delete_hooks_queue",
            "prov.delete_webhook_key_secret",
            "prov.delete_worker",
        ]
        assert _stored(env) == before  # a delete job writes nothing to the record

    def test_a_retry_is_safe(self, env) -> None:
        env.flow.run_deactivate(self._event(), None)
        assert env.flow.run_deactivate(self._event(), None)["status"] == "deactivated"

    def test_a_revoked_endpoint_and_absent_fields_are_skipped(self, env) -> None:
        event = self._event(endpointRevoked=True)
        for key in ("hooksQueueUrl", "hooksDlqUrl", "hooksMappingUuid", "secretArn", "webhookId"):
            event["snapshot"].pop(key)
        env.flow.run_deactivate(event, None)
        assert _calls(env) == ["prov.delete_worker"]

    def test_a_store_that_cannot_be_reached_leaves_the_webhook_and_goes_on(self, env) -> None:
        env.manager.invoke_worker.side_effect = env.flow.WorkerCallFailed(
            502, "STORE_UNAVAILABLE", "down"
        )
        assert env.flow.run_deactivate(self._event(), None)["status"] == "deactivated"
        assert _logged(env, "webhook_left_in_store")
        env.prov.delete_worker.assert_called_once()


class TestRequestSide:
    def test_a_refused_dispatch_records_activation_failed(self, env, monkeypatch) -> None:
        _record(env, None)
        monkeypatch.setattr(
            env.flow, "dispatch_provisioning", MagicMock(side_effect=RuntimeError("throttled"))
        )
        item = env.repo.get_connector(CID, TENANT)
        written = env.flow.request_activation(item, user_id="u", now=NOW)
        assert written["webhook"]["state"] == "activation_failed"
        assert written["webhook"]["last_error"]["reason"] == "DISPATCH_FAILED"
        assert _logged(env, "webhook_activate_dispatch_failed")

    def test_a_dispatched_activation_reads_activating(self, env, monkeypatch) -> None:
        _record(env, None)
        dispatch = MagicMock()
        monkeypatch.setattr(env.flow, "dispatch_provisioning", dispatch)
        item = env.repo.get_connector(CID, TENANT)
        written = env.flow.request_activation(item, user_id="u", now=NOW)
        assert written["webhook"]["state"] == "activating"
        assert written["webhook"]["requested_at"] == hooks.iso(NOW)
        (event,) = dispatch.call_args.args
        assert event == {
            "action": "webhook-activate",
            "tenantId": TENANT,
            "connectorId": CID,
            "attemptId": written["webhook"]["attempt_id"],
            "userId": "u",
        }


class TestBeginDelete:
    """The delete route's bounded part (steps 1-3)."""

    def _seed(self, env, webhook: dict, row: dict | None) -> dict:
        _record(env, webhook, **FIELDS)
        if row is not None:
            env.table.put_item(Item={"PK": PK, "SK": hooks.WEBHOOK_ROW_SK, **row})
        return env.repo.get_connector(CID, TENANT)

    def test_transaction_revoke_then_dispatch_with_the_full_snapshot(
        self, env, monkeypatch
    ) -> None:
        item = self._seed(
            env,
            {"state": "active", "attempt_id": "a1", "requested_at": _ago(30)},
            {"state": "active", "webhook_id": "wh-1", "store_host": "store.example"},
        )
        dispatch = MagicMock()
        monkeypatch.setattr(env.flow, "dispatch_provisioning", dispatch)
        env.flow.begin_delete(item, user_id="u", now=NOW)
        record = _stored(env)
        assert record["webhook"]["state"] == "deactivating"
        assert record["webhook"]["reason"] == "delete"
        assert record["webhook"]["attempt_id"] != "a1"
        assert _row(env)["state"] == "deactivating"
        env.endpoints.delete_endpoint.assert_called_once_with(TENANT, "ep_1")
        (event,) = dispatch.call_args.args
        assert event["action"] == "webhook-deactivate"
        assert event["reason"] == "delete"
        assert event["snapshot"] == {
            "tenantId": TENANT,
            "connectorId": CID,
            "webhookId": "wh-1",
            "storeHost": "store.example",
            "endpointId": "ep_1",
            "endpointRevoked": True,
            "workerFunctionName": FUNCTION,
            "workerFunctionArn": f"arn:aws:lambda:us-east-1:1:function:{FUNCTION}",
            "workerRoleName": "ml-dev-connector-c0ffee12-role",
            "hooksQueueUrl": QUEUE_URL,
            "hooksDlqUrl": DLQ_URL,
            "hooksMappingUuid": "esm-1",
            "secretArn": SECRET_ARN,
        }

    def test_an_expired_activations_leftovers_are_named_in_the_snapshot(
        self, env, monkeypatch
    ) -> None:
        item = self._seed(env, _activating(12), {"state": "pending", "webhook_id": "wh-7"})
        dispatch = MagicMock()
        monkeypatch.setattr(env.flow, "dispatch_provisioning", dispatch)
        env.flow.begin_delete(item, user_id="u", now=NOW)
        snapshot = dispatch.call_args.args[0]["snapshot"]
        assert snapshot["webhookId"] == "wh-7"
        assert snapshot["hooksQueueUrl"] == QUEUE_URL
        assert snapshot["secretArn"] == SECRET_ARN

    def test_a_refused_transaction_revokes_nothing(self, env, monkeypatch) -> None:
        item = self._seed(env, _activating(2), None)
        dispatch = MagicMock()
        monkeypatch.setattr(env.flow, "dispatch_provisioning", dispatch)
        with pytest.raises(Exception, match="c0ffee12"):
            env.flow.begin_delete(item, user_id="u", now=NOW)
        env.endpoints.delete_endpoint.assert_not_called()
        dispatch.assert_not_called()
        assert _stored(env)["webhook"]["state"] == "activating"

    def test_a_failed_revoke_or_dispatch_lets_the_delete_go_on(self, env, monkeypatch) -> None:
        item = self._seed(
            env,
            {"state": "active", "attempt_id": "a1", "requested_at": _ago(30)},
            {"state": "active", "webhook_id": "wh-1"},
        )
        env.endpoints.delete_endpoint.side_effect = RuntimeError("timeout")
        monkeypatch.setattr(
            env.flow, "dispatch_provisioning", MagicMock(side_effect=RuntimeError("throttled"))
        )
        snapshot = env.flow.begin_delete(item, user_id="u", now=NOW)
        assert "endpointRevoked" not in snapshot
        assert _logged(env, "webhook_deactivate_dispatch_failed")
