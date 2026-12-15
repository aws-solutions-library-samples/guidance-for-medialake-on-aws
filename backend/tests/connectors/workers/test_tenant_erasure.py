"""Connectors tenant erasure: every connector of a deleted tenant is torn down, then its rows go.

The teardown itself (``routes.manage_connectors.teardown_connector_runtime``, the code path
``DELETE /connectors/{id}`` runs) is replaced by a recording fake: it needs a dozen AWS
services. What is pinned here is what the worker does around it: which connectors it
reaches, that a resource left behind blocks the acknowledgement, which rows go, and the
continuation when time runs short.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from shared_utilities import tenant_erasure

REGION = "us-east-1"
SRC = Path(__file__).resolve().parents[3] / "src" / "connectors"
CONNECTORS, REVIEWS = "connectors", "human-review"


def _table(ddb, name: str, *, gsi: bool):
    kwargs = {}
    attrs = [
        {"AttributeName": "PK", "AttributeType": "S"},
        {"AttributeName": "SK", "AttributeType": "S"},
    ]
    if gsi:
        attrs.append({"AttributeName": "GSI1PK", "AttributeType": "S"})
        kwargs["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "GSI1",
                "KeySchema": [{"AttributeName": "GSI1PK", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ]
    return ddb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=attrs,
        BillingMode="PAY_PER_REQUEST",
        **kwargs,
    )


class _Repository:
    """The slice of ``ConnectorRepository`` the worker uses, over moto tables."""

    def __init__(self, connectors, reviews) -> None:
        self._connectors_table = connectors
        self._human_review_table = reviews

    def get_connector(self, connector_id: str, tenant_id: str):
        item = self._connectors_table.get_item(
            Key={"PK": f"TENANT#{tenant_id}#CONNECTOR#{connector_id}", "SK": "INFO"}
        ).get("Item")
        if not item or item.get("status") == "deleted":
            return None
        return item


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("ERASURE_QUEUE_URL", "https://sqs.example/connectors-erasure")
    monkeypatch.setenv("SYNC_JOB_TABLE", "sync-jobs")
    monkeypatch.setenv("SYNC_JOB_ERASER_FUNCTION", "sync-job-eraser")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "connectors")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "connectors")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        connectors = _table(ddb, CONNECTORS, gsi=True)
        reviews = _table(ddb, REVIEWS, gsi=False)
        jobs = _table(ddb, "sync-jobs", gsi=True)

        calls: dict[str, list] = {"teardown": [], "schedule": [], "dereg": [], "cleanup": []}
        retained: dict[str, list] = {}
        cleanup_done = {"value": True}

        def teardown(tenant_id, connector_id, item, *, keep_worker=False):
            calls["teardown"].append((tenant_id, connector_id, keep_worker))
            return retained.get(connector_id, [])

        def cleanup(item, *, time_left, min_seconds, **_kw):
            calls["cleanup"].append((item["connector_id"], len(calls["teardown"])))
            return cleanup_done["value"]

        provisioner = MagicMock()
        provisioner.remove_scheduled_sync.side_effect = lambda cid: calls["schedule"].append(cid)

        handler_stub = types.ModuleType("handler")
        handler_stub.repository = _Repository(connectors, reviews)
        handler_stub.provisioner = provisioner
        flow_stub = types.ModuleType("provisioning_flow")
        flow_stub._deregister_connector_schedule = lambda **kw: calls["dereg"].append(
            kw["connector_id"]
        )
        routes_stub = types.ModuleType("routes")
        manage_stub = types.ModuleType("routes.manage_connectors")
        manage_stub.teardown_connector_runtime = teardown
        manage_stub.cleanup_for_erasure = cleanup
        routes_stub.manage_connectors = manage_stub

        for name, module in (
            ("handler", handler_stub),
            ("provisioning_flow", flow_stub),
            ("routes", routes_stub),
            ("routes.manage_connectors", manage_stub),
        ):
            monkeypatch.setitem(sys.modules, name, module)
        # The connectors domain package under its runtime name.
        for name in [n for n in sys.modules if n == "domain" or n.startswith("domain.")]:
            monkeypatch.delitem(sys.modules, name)
        monkeypatch.syspath_prepend(str(SRC))

        spec = importlib.util.spec_from_file_location(
            "connectors_tenant_erasure_worker", SRC / "api" / "tenant_erasure_worker.py"
        )
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
        eraser_spec = importlib.util.spec_from_file_location(
            "connectors_sync_job_eraser", SRC / "api" / "sync_job_eraser.py"
        )
        eraser = importlib.util.module_from_spec(eraser_spec)
        eraser_spec.loader.exec_module(eraser)
        invoked: list[dict] = []

        class _LambdaClient:
            """Runs the sync-job eraser in process, as its Lambda would."""

            def invoke(self, *, FunctionName, InvocationType, Payload):  # noqa: N803
                invoked.append({"function": FunctionName, "payload": json.loads(Payload)})
                result = eraser.handler(json.loads(Payload), None)
                return {"Payload": io.BytesIO(json.dumps(result).encode())}

        real_client = boto3.client
        monkeypatch.setattr(
            worker.boto3,
            "client",
            lambda name, *a, **k: (
                _LambdaClient() if name == "lambda" else real_client(name, *a, **k)
            ),
        )
        yield types.SimpleNamespace(
            worker=worker,
            connectors=connectors,
            reviews=reviews,
            jobs=jobs,
            calls=calls,
            retained=retained,
            cleanup_done=cleanup_done,
            invoked=invoked,
        )
        for name in [n for n in sys.modules if n == "domain" or n.startswith("domain.")]:
            sys.modules.pop(name, None)


@pytest.fixture
def acks(monkeypatch):
    sent: list = []
    monkeypatch.setattr(
        "shared_utilities.events.publish_event", lambda e, **_k: sent.append(e) or "id"
    )
    return sent


def _context(seconds: float = 900.0) -> MagicMock:
    ctx = MagicMock()
    ctx.function_name = "connectors-tenant-erasure"
    ctx.aws_request_id = "req"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:111122223333:function:f"
    ctx.get_remaining_time_in_millis.return_value = int(seconds * 1000)
    return ctx


def _event(tenant: str, detail_type: str = "TenantDeletionRequested") -> dict:
    envelope = {
        "detail-type": detail_type,
        "source": "media-lake.tenants",
        "detail": {"tenant_id": tenant, "erasure_contract_version": "1"},
    }
    return {"Records": [{"messageId": "m-1", "body": json.dumps(envelope)}]}


def _seed(env) -> None:
    c, r = env.connectors, env.reviews
    for tenant in ("t-1", "t-10"):
        for cid, status in (("c1", "active"), ("c2", "deleted")):
            pk = f"TENANT#{tenant}#CONNECTOR#{cid}"
            c.put_item(
                Item={
                    "PK": pk,
                    "SK": "INFO",
                    "GSI1PK": f"TENANT#{tenant}",
                    "connector_id": cid,
                    "status": status,
                }
            )
            c.put_item(Item={"PK": pk, "SK": "SOURCE#a"})
            c.put_item(Item={"PK": pk, "SK": "SOURCE#b"})
            r.put_item(Item={"PK": pk, "SK": "EVENT#1", "GSI1PK": f"TENANT#{tenant}"})
        c.put_item(Item={"PK": f"TENANT#{tenant}#STORAGE#bucket-a", "SK": "REGISTRY"})
        c.put_item(Item={"PK": f"TENANT#{tenant}", "SK": "RESOURCE#connectors#sqs_queue#q"})

    # Sync jobs are keyed by job id; a connector's jobs are found through its connector index.
    for job, connector in (("j1", "c1"), ("j2", "c2"), ("j3", "other-tenant-connector")):
        env.jobs.put_item(
            Item={"PK": f"JOB#{job}", "SK": "INFO", "GSI1PK": f"CONNECTOR#{connector}"}
        )
        env.jobs.put_item(Item={"PK": f"JOB#{job}", "SK": "FAIL#k1"})


def _pks(table) -> set[str]:
    return {i["PK"] for i in table.scan()["Items"]}


def _is_t1(pk: str) -> bool:
    return pk == "TENANT#t-1" or pk.startswith("TENANT#t-1#")


def test_tears_down_every_live_connector_then_erases_the_rows_and_acks(env, acks) -> None:
    _seed(env)

    result = env.worker.handler(_event("t-1"), _context())

    assert result == {"batchItemFailures": []}
    # Only the live connector has runtime resources to tear down; the tombstone's were
    # removed when it was deleted, and its rows go with the tenant.
    assert env.calls["teardown"] == [("t-1", "c1", False)]
    assert env.calls["schedule"] == ["c1"] and env.calls["dereg"] == ["c1"]
    assert not any(_is_t1(pk) for pk in _pks(env.connectors))
    assert not any(_is_t1(pk) for pk in _pks(env.reviews))
    # A tenant whose id starts the same way is untouched.
    assert "TENANT#t-10#CONNECTOR#c1" in _pks(env.connectors)
    assert "TENANT#t-10#STORAGE#bucket-a" in _pks(env.connectors)
    assert "TENANT#t-10#CONNECTOR#c2" in _pks(env.reviews)

    # The tenant's connectors' jobs and their failure rows are gone; another connector's stay.
    assert _pks(env.jobs) == {"JOB#j3"}
    # The rows went through the eraser function, once per connector.
    assert sorted(c["payload"]["connectorId"] for c in env.invoked) == ["c1", "c1", "c2", "c2"]
    assert {c["function"] for c in env.invoked} == {"sync-job-eraser"}

    assert len(acks) == 1
    ack = acks[0]
    assert (ack.domain, ack.tenant_id) == ("connectors", "t-1")
    assert ack.connectors_torn_down == 2
    assert ack.items_deleted == 2 + 1 + 1  # registry rows swept + the human-review events
    assert (ack.source, ack.detail_type) == ("media-lake.connectors", "TenantDataErased")


def test_a_resource_that_could_not_be_deleted_blocks_the_ack_and_keeps_the_rows(env, acks) -> None:
    _seed(env)
    env.retained["c1"] = [("sqs_queue", "ml-dev-connector-c1-queue")]

    result = env.worker.handler(_event("t-1"), _context())

    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert acks == []
    # The connector's own rows stay, so a redelivery can find it and try again.
    assert "TENANT#t-1#CONNECTOR#c1" in _pks(env.connectors)


def test_redelivery_after_completion_is_harmless(env, acks) -> None:
    _seed(env)
    env.worker.handler(_event("t-1"), _context())
    again = env.worker.handler(_event("t-1"), _context())
    assert again == {"batchItemFailures": []}
    assert len(acks) == 2 and acks[1].connectors_torn_down == 0 and acks[1].items_deleted == 0
    assert env.calls["teardown"] == [("t-1", "c1", False)]  # nothing left to tear down


def test_default_tenant_and_other_events_erase_nothing(env, acks) -> None:
    _seed(env)
    before = _pks(env.connectors)
    env.worker.handler(_event("default"), _context())
    env.worker.handler(_event("t-1", "TenantCreated"), _context())
    assert _pks(env.connectors) == before and env.calls["teardown"] == [] and acks == []


def test_a_bus_that_rejects_the_ack_fails_the_record(env, monkeypatch) -> None:
    _seed(env)
    monkeypatch.setattr("shared_utilities.events.publish_event", lambda *_a, **_k: None)
    result = env.worker.handler(_event("t-1"), _context())
    assert result == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}


def test_out_of_time_continues_on_a_fresh_message_and_finishes(env, acks, monkeypatch) -> None:
    _seed(env)
    queued: list = []
    monkeypatch.setattr(
        tenant_erasure, "requeue_message", lambda url, body, **_k: queued.append((url, body))
    )
    # No time for even the first connector.
    result = env.worker.handler(_event("t-1"), _context(seconds=10.0))
    assert result == {"batchItemFailures": []}
    assert acks == [] and env.calls["teardown"] == []
    assert len(queued) == 1 and queued[0][0] == "https://sqs.example/connectors-erasure"

    env.worker.handler({"Records": [{"messageId": "m-2", "body": queued[0][1]}]}, _context())
    assert len(acks) == 1
    assert not any(_is_t1(pk) for pk in _pks(env.connectors))


def test_a_failed_eraser_invocation_is_not_acknowledged(env, monkeypatch) -> None:
    class _Failing:
        def invoke(self, **_kwargs):
            return {"FunctionError": "Unhandled", "Payload": io.BytesIO(b'{"errorType": "X"}')}

    monkeypatch.setattr(env.worker.boto3, "client", lambda *_a, **_k: _Failing())
    with pytest.raises(env.worker.ConnectorTeardownIncomplete):
        env.worker._delete_sync_jobs("c1")  # noqa: SLF001


def test_a_connectors_own_cleanup_runs_before_its_teardown(env, acks) -> None:
    """Box webhooks are removed from the customer's account before the credentials go."""
    _seed(env)

    env.worker.handler(_event("t-1"), _context())

    # Cleanup was asked for the live connector, with no teardown made yet for it.
    assert env.calls["cleanup"] == [("c1", 0)]
    assert env.calls["teardown"] == [("t-1", "c1", False)]
    assert len(acks) == 1


def test_a_cleanup_that_runs_out_of_time_continues_on_a_fresh_message(
    env, acks, monkeypatch
) -> None:
    _seed(env)
    queued: list = []
    monkeypatch.setattr(
        tenant_erasure, "requeue_message", lambda url, body, **k: queued.append((body, k))
    )
    env.cleanup_done["value"] = False  # the worker has more to remove (a large Box connector)

    result = env.worker.handler(_event("t-1"), _context())

    assert result == {"batchItemFailures": []}
    assert acks == [] and env.calls["teardown"] == []
    assert len(queued) == 1 and queued[0][1] == {}  # continues at once, no delay
    # Nothing was torn down or erased, so the next call cleans up again from where it stopped.
    assert "TENANT#t-1#CONNECTOR#c1" in _pks(env.connectors)


def _provisioning(updated_at: str) -> dict:
    return {
        "status": "provisioning",
        "provisioning": {"state": "running", "step": 3, "updated_at": updated_at},
    }


def test_the_erasure_waits_for_a_create_still_provisioning(env, acks, monkeypatch) -> None:
    _seed(env)
    from datetime import UTC, datetime

    env.connectors.update_item(
        Key={"PK": "TENANT#t-1#CONNECTOR#c1", "SK": "INFO"},
        UpdateExpression="SET #s = :s, #p = :p",
        ExpressionAttributeNames={"#s": "status", "#p": "provisioning"},
        ExpressionAttributeValues={
            ":s": "provisioning",
            ":p": _provisioning(datetime.now(UTC).isoformat())["provisioning"],
        },
    )
    queued: list = []
    monkeypatch.setattr(
        tenant_erasure, "requeue_message", lambda url, body, **k: queued.append((body, k))
    )

    result = env.worker.handler(_event("t-1"), _context())

    assert result == {"batchItemFailures": []}
    # Nothing is deleted under the run, and the message comes back after a delay.
    assert env.calls["teardown"] == [] and env.calls["cleanup"] == [] and acks == []
    assert "TENANT#t-1#CONNECTOR#c1" in _pks(env.connectors)
    assert [k for _b, k in queued] == [{"delay_seconds": env.worker.CREATE_WAIT_SECONDS}]


def test_a_dead_create_does_not_hold_the_erasure(env, acks) -> None:
    _seed(env)
    env.connectors.update_item(
        Key={"PK": "TENANT#t-1#CONNECTOR#c1", "SK": "INFO"},
        UpdateExpression="SET #s = :s, #p = :p",
        ExpressionAttributeNames={"#s": "status", "#p": "provisioning"},
        ExpressionAttributeValues={
            ":s": "provisioning",
            ":p": _provisioning("2026-01-01T00:00:00+00:00")["provisioning"],
        },
    )

    env.worker.handler(_event("t-1"), _context())

    assert env.calls["teardown"] == [("t-1", "c1", False)]
    assert len(acks) == 1
