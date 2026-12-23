"""The three Lambda entry points, with real SQS (moto), S3, DynamoDB and the copy engine."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import azure_store
import boto3
import copy_handler
import handler
import pytest
import report_handler
from shared_utilities.copy_worker import platform_api, worker
from shared_utilities.copy_worker.state import file_id_of

from tests.world import CONNECTOR_ID, LANDING, PK, TENANT_ID, hint_record

CONTEXT = SimpleNamespace(
    get_remaining_time_in_millis=lambda: 900_000,
    invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:control",
)


@pytest.fixture
def lam(env, monkeypatch):
    sqs = boto3.client("sqs", region_name="us-east-1")
    copy_q = sqs.create_queue(QueueName="copy")["QueueUrl"]
    report_q = sqs.create_queue(QueueName="report")["QueueUrl"]
    for name, value in {
        "CONNECTORS_TABLE": "connectors",
        "CONNECTOR_STATE_PK": PK,
        "CONNECTOR_CONFIG": env.raw_config,
        "CONNECTOR_ID": CONNECTOR_ID,
        "TENANT_ID": TENANT_ID,
        "PLATFORM_API_BASE_URL": "https://api.example.test/v1",
        "COPY_QUEUE_URL": copy_q,
        "REPORT_QUEUE_URL": report_q,
        "LANDING_BUCKET": LANDING,
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(azure_store, "make_store", env.store)
    monkeypatch.setattr(platform_api, "from_environment", lambda: env.platform)
    monkeypatch.setattr(worker, "from_environment", lambda: env.platform)
    monkeypatch.setattr(handler._CONTROL, "_make_store", env.store)
    monkeypatch.setattr(handler._CONTROL, "_worker", None)
    monkeypatch.setattr(
        boto3, "resource", lambda *a, **k: SimpleNamespace(Table=lambda _name: env.table)
    )
    sent: list[dict] = []
    real_client = boto3.client

    class Recording:
        """The real (moto) SQS client, noting every send: delayed messages cannot be received."""

        def __init__(self, inner):
            self._inner = inner

        def send_message(self, **kw):
            sent.append(kw)
            return self._inner.send_message(**kw)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def client(name, *a, **k):
        made = real_client(name, *a, **k)
        return Recording(made) if name == "sqs" else made

    monkeypatch.setattr(boto3, "client", client)
    return SimpleNamespace(sqs=sqs, copy_q=copy_q, report_q=report_q, sent=sent)


def sqs_event(*messages: dict) -> dict:
    return {
        "Records": [
            {"eventSource": "aws:sqs", "messageId": f"m{i}", "body": json.dumps(m)}
            for i, m in enumerate(messages)
        ]
    }


def received(lam, url):
    """The sends to one queue, as ``{"Body", "MessageAttributes", "DelaySeconds"}``."""
    return [
        {
            "Body": kw["MessageBody"],
            "MessageAttributes": kw["MessageAttributes"],
            "DelaySeconds": kw.get("DelaySeconds", 0),
        }
        for kw in lam.sent
        if kw["QueueUrl"] == url
    ]


def test_the_copy_function_copies_one_blob_and_asks_for_its_report(env, lam):
    env.azure.put("raw/a.mov", b"hello")
    env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    message = env._queue("copy-q")[0]
    answer = copy_handler.handler(sqs_event(message), CONTEXT)
    assert answer == {"outcomes": ["done"]}
    assert env.landing_object("raw/a.mov") == b"hello"
    follow_up = received(lam, lam.report_q)
    assert len(follow_up) == 1
    assert json.loads(follow_up[0]["Body"]) == {"fileId": file_id_of("raw/a.mov"), "attempt": 0}
    assert follow_up[0]["MessageAttributes"]["tenant_id"]["StringValue"] == TENANT_ID
    assert copy_handler.SOURCE_SYSTEM == "azure-blob"


def test_the_copy_function_drops_a_message_it_cannot_read(env, lam):
    event = {"Records": [{"body": "not json"}, {"body": json.dumps({"fileId": "x"})}]}
    assert copy_handler.handler(event, CONTEXT) == {"outcomes": []}


def test_the_copy_function_requeues_with_a_tenant_stamped_message(env, lam):
    env.azure.put("a.mov", b"abc")
    env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    message = env._queue("copy-q")[0]
    env.azure.expire_token()
    env.azure.entra_status = 401
    assert copy_handler.handler(sqs_event(message), CONTEXT) == {"outcomes": ["requeued"]}
    waiting = received(lam, lam.copy_q)
    assert len(waiting) == 1
    assert waiting[0]["MessageAttributes"]["tenant_id"]["StringValue"] == TENANT_ID


def test_the_report_function_reports_to_the_asset_found_by_its_own_root(env, lam):
    env.azure.put("a.mov", b"abc")
    env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    env.drain_copies()
    env.sqs.sent.clear()
    env.platform.assets["a.mov"] = "asset-9"
    answer = report_handler.handler(
        sqs_event({"fileId": file_id_of("a.mov"), "attempt": 0}), CONTEXT
    )
    assert answer == {"outcomes": ["done"]}
    assert env.platform.facts[-1][0] == "asset-9"


def test_the_report_function_waits_while_the_asset_is_not_there(env, lam):
    # The entry point reads the real clock, and gives up two days after the copy: the copy is
    # made at the real time, not the suite's fixed one.
    env.clock.t = datetime.now(UTC)
    env.azure.put("a.mov", b"abc")
    env.worker().dispatch({"action": "sync", "syncId": "s1", "mode": "copy"})
    env.drain_copies()
    answer = report_handler.handler(
        sqs_event({"fileId": file_id_of("a.mov"), "attempt": 0}), CONTEXT
    )
    assert answer == {"outcomes": ["requeued"]}
    again = received(lam, lam.report_q)
    assert json.loads(again[0]["Body"])["attempt"] == 1


def test_the_control_function_answers_an_action_in_the_platforms_shape(env, lam):
    answer = handler.handler({"action": "stats"}, CONTEXT)
    assert answer["ok"] is True and answer["result"]["copies"]["copied"] == 0
    refused = handler.handler({"action": "browse"}, CONTEXT)
    assert refused == {
        "ok": False,
        "error": {"status": 400, "code": "UNKNOWN_ACTION", "message": "unknown action 'browse'"},
    }
    assert handler.handler("nope", CONTEXT)["ok"] is False


def test_setup_secret_answers_the_new_key_once_and_the_key_is_in_no_log_or_row(
    env, lam, monkeypatch, caplog, capsys
):
    """Through the real entry point: the key is in the answer and the secret, nowhere else."""
    caplog.set_level(logging.INFO)  # botocore's DEBUG lines print moto's response bodies
    secrets = boto3.client("secretsmanager", region_name="us-east-1")
    arn = secrets.create_secret(Name="webhook-key", SecretString='{"value": "first-key"}')["ARN"]
    monkeypatch.setenv("WEBHOOK_KEY_SECRET_ARN", arn)
    answer = handler.handler({"action": "setup_secret", "name": "eventKey"}, CONTEXT)
    assert answer["ok"] is True
    result = answer["result"]
    key = result["value"]
    assert result["name"] == "eventKey" and len(key) == 64
    assert json.loads(secrets.get_secret_value(SecretId=arn)["SecretString"]) == {
        "value": key,
        "previousValidUntil": result["previousValidUntil"],
    }
    refused = handler.handler({"action": "setup_secret", "name": "eventKey"}, CONTEXT)
    assert refused["error"]["code"] == "SETUP_SECRET_BUSY"
    out, err = capsys.readouterr()
    assert key not in caplog.text + out + err
    finished = [r for r in caplog.records if r.getMessage() == "Worker action finished"]
    assert [r.action for r in finished] == ["setup_secret", "setup_secret"]  # not the answer
    assert all(key not in repr(r.__dict__) for r in caplog.records)
    assert key not in json.dumps(env.table.scan()["Items"], default=str)
    assert key not in json.dumps(refused)


def test_setup_secret_without_a_key_secret_is_not_supported(env, lam, monkeypatch):
    monkeypatch.delenv("WEBHOOK_KEY_SECRET_ARN", raising=False)
    answer = handler.handler({"action": "setup_secret", "name": "eventKey"}, CONTEXT)
    assert answer["error"]["status"] == 409
    assert answer["error"]["code"] == "SETUP_NOT_SUPPORTED"


def test_the_control_function_takes_a_hint_from_the_hooks_queue(env, lam):
    env.azure.put("a.mov", b"abc")
    answer = handler.handler(sqs_event(json.loads(hint_record("a.mov")["body"])), CONTEXT)
    assert answer == {"batchItemFailures": []}
    assert received(lam, lam.copy_q)  # the copy was queued
    assert handler.ACTIONS == worker.ACTIONS


def test_make_store_builds_the_store_of_this_connector_from_its_environment(env, monkeypatch):
    monkeypatch.setenv("CONNECTOR_CONFIG", env.raw_config)
    azure_store._AUTHS.clear()
    platform = SimpleNamespace(connector_id=CONNECTOR_ID)
    store = azure_store.make_store(platform, env.settings(), session=env.azure, sts=env.sts)
    store2 = azure_store.make_store(platform, env.settings())  # the same sign-in is reused
    assert store._auth is store2._auth
    assert store.check_access()[0].status == "pass"
    azure_store._AUTHS.clear()
