"""The audit cold tier's archiver and 3).

Every ``media-lake.*`` event reaches the audit service twice: the ingest queue
feeds DynamoDB and OpenSearch, and a second rule feeds this archiver's queue,
which drains each batch into ONE idempotent MERGE on the audit Iceberg table in
S3 Tables (the long-term copy). The table's access is IAM and Lake Formation
rules only; there is no Object Lock bucket any more.

* A message becomes one row keyed (tenant_id, event_id), with the detail as JSON
  text and the event date for pruning.
* A redelivered event in the same batch is written once.
* A message with no tenant, that is not JSON, or that carries a value the MERGE
  cannot render, goes to the DLQ alone; the rest of the batch is written. JSON
  text with backslashes (an em dash, a quote, a newline) is written.
* A failed MERGE fails the whole batch, so SQS redelivers it.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SRC = Path(__file__).resolve().parents[4] / "src" / "audit"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

_CTX = SimpleNamespace(
    function_name="test-archiver",
    function_version="$LATEST",
    invoked_function_arn="arn:aws:lambda:us-east-1:0:function:test-archiver",
    memory_limit_in_mb=128,
    aws_request_id="req-1",
    get_remaining_time_in_millis=lambda: 30000,
)


def _message(message_id, *, event_id="evt-1", tenant="t-1", body=None):
    envelope = {
        "id": event_id,
        "source": "media-lake.agents",
        "detail-type": "AgentAuditRecorded",
        "time": "2026-11-07T22:00:00Z",
        "region": "us-east-1",
        "account": "123456789012",
        "detail": {"tenant_id": tenant, "audit_type": "tool_called", "run_id": "run-1"},
    }
    if tenant is None:
        envelope["detail"].pop("tenant_id")
    return {"messageId": message_id, "body": body if body is not None else json.dumps(envelope)}


class _Store:
    def __init__(self, fail=False):
        self.batches = []
        self.fail = fail

    def merge_batch(self, rows):
        if self.fail:
            raise RuntimeError("ICEBERG_COMMIT_ERROR")
        self.batches.append(rows)


@pytest.fixture
def archiver(monkeypatch):
    monkeypatch.setenv("COLD_NAMESPACE", "audit_events")
    monkeypatch.setenv("COLD_WORKGROUP", "wg")
    monkeypatch.setenv("COLD_CATALOG", "s3tablescatalog/example-test-cold")
    D = "audit"
    mod = importlib.import_module(f"workers.archive_{D}_events.handler")
    importlib.reload(mod)
    mod._table = _Marker(())  # no tenant is erasing unless a test says so
    return mod


def test_a_batch_is_one_merge_of_one_row_per_event(archiver, monkeypatch):
    store = _Store()
    monkeypatch.setattr(archiver, "cold_store", lambda: store)
    out = archiver.handler(
        {"Records": [_message("m-1"), _message("m-2", event_id="evt-2"), _message("m-3")]}, _CTX
    )
    assert out == {"batchItemFailures": []}
    (rows,) = store.batches
    assert sorted(r["event_id"] for r in rows) == ["evt-1", "evt-2"]
    row = next(r for r in rows if r["event_id"] == "evt-1")
    assert row["tenant_id"] == "t-1"
    assert row["source"] == "media-lake.agents"
    assert row["detail_type"] == "AgentAuditRecorded"
    assert row["occurred_at"] == "2026-11-07T22:00:00Z"
    assert row["event_date"] == "2026-11-07"
    assert json.loads(row["detail"])["audit_type"] == "tool_called"
    assert set(row) <= set(archiver.COLUMN_TYPES)


class _Marker:
    def __init__(self, erasing):
        self.erasing, self.reads = set(erasing), []

    def get_item(self, Key, ConsistentRead):  # noqa: N803
        self.reads.append(Key["PK"])
        return {"Item": Key} if Key["PK"].removeprefix("ERASURE#") in self.erasing else {}


def _typed(message_id, detail_type, tenant, detail):
    body = json.loads(_message(message_id, event_id=message_id, tenant=tenant)["body"])
    body["detail-type"] = detail_type
    body["detail"] = {"tenant_id": tenant, **detail}
    return {"messageId": message_id, "body": json.dumps(body)}


def test_events_of_an_erasing_tenant_are_dropped_except_scrubbed_erasure_events(
    archiver, monkeypatch
):
    store, marker = _Store(), _Marker({"t-gone"})
    monkeypatch.setattr(archiver, "cold_store", lambda: store)
    monkeypatch.setattr(archiver, "_table", marker)
    out = archiver.handler(
        {
            "Records": [
                _typed("a", "UserDeleted", "t-gone", {}),
                _typed("b", "TenantDataErased", "t-gone", {"domain": "x", "email": "a@b.c"}),
                _typed("c", "UserDeleted", "t-live", {}),
                _typed("d", "UserDeleted", "t-live", {}),
            ]
        },
        _CTX,
    )
    assert out == {"batchItemFailures": []}
    (rows,) = store.batches
    assert sorted(r["event_id"] for r in rows) == ["b", "c", "d"]
    assert json.loads(next(r for r in rows if r["event_id"] == "b")["detail"]) == {
        "domain": "x",
        "tenant_id": "t-gone",
    }
    assert sorted(marker.reads) == ["ERASURE#t-gone", "ERASURE#t-live"]  # once per tenant


def test_a_failed_marker_read_redelivers_the_batch(archiver, monkeypatch):
    class _Broken:
        def get_item(self, **_kw):
            raise RuntimeError("throttled")

    store = _Store()
    monkeypatch.setattr(archiver, "cold_store", lambda: store)
    monkeypatch.setattr(archiver, "_table", _Broken())
    out = archiver.handler({"Records": [_message("m-1")]}, _CTX)
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
    assert store.batches == []


def test_a_bad_message_is_isolated(archiver, monkeypatch):
    store = _Store()
    monkeypatch.setattr(archiver, "cold_store", lambda: store)
    out = archiver.handler(
        {"Records": [_message("m-1"), _message("m-2", tenant=None), _message("m-3", body="{not")]},
        _CTX,
    )
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-2"}, {"itemIdentifier": "m-3"}]}
    assert [r["event_id"] for r in store.batches[0]] == ["evt-1"]


class _Athena:
    """Accepts every statement, so the real MERGE renderer runs end to end."""

    def __init__(self):
        self.queries = []

    def start_query_execution(self, *, QueryString, WorkGroup):  # noqa: N803
        self.queries.append(QueryString)
        return {"QueryExecutionId": f"q-{len(self.queries)}"}

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}


def _rendering_store(athena):
    from infra.cold_mappings import EVENTS_COLUMN_TYPES, EVENTS_KEY_COLUMNS

    from shared_utilities.cold_store import AthenaIcebergColdStore

    return AthenaIcebergColdStore(
        database="audit_events",
        table="events",
        workgroup="wg",
        column_types=EVENTS_COLUMN_TYPES,
        key_columns=EVENTS_KEY_COLUMNS,
        catalog="s3tablescatalog/example-test-cold",
        athena_client=athena,
        poll_interval_s=0,
    )


def _envelope(event_id, detail, source="media-lake.assets"):
    return {
        "id": event_id,
        "source": source,
        "detail-type": "AssetCreated",
        "time": "2026-11-13T13:37:14Z",
        "region": "us-east-1",
        "account": "123456789012",
        "detail": {"tenant_id": "t-1", **detail},
    }


def test_a_title_with_an_em_dash_quote_or_newline_is_archived_with_the_batch(archiver, monkeypatch):
    # json.dumps writes \u2014, \" and \n for these, and the MERGE used to refuse
    # every backslash, failing the whole batch (up to 1,000 events) to the DLQ.
    athena = _Athena()
    monkeypatch.setattr(archiver, "cold_store", lambda: _rendering_store(athena))
    title = 'Example News (live) \u2014 13:00-14:00 UTC "a"\nb'
    out = archiver.handler(
        {
            "Records": [
                _message("m-1"),
                {"messageId": "m-2", "body": json.dumps(_envelope("evt-2", {"title": title}))},
            ]
        },
        _CTX,
    )
    assert out == {"batchItemFailures": []}
    (sql,) = athena.queries
    assert "evt-2" in sql
    assert "\\u2014" in sql


def test_an_unrenderable_value_is_isolated_not_the_whole_batch(archiver, monkeypatch):
    athena = _Athena()
    monkeypatch.setattr(archiver, "cold_store", lambda: _rendering_store(athena))
    bad = _envelope("evt-2", {}, source="media-lake.assets\x07")
    out = archiver.handler(
        {"Records": [_message("m-1"), {"messageId": "m-2", "body": json.dumps(bad)}]}, _CTX
    )
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}
    (sql,) = athena.queries
    assert "evt-1" in sql
    assert "evt-2" not in sql


def test_a_failed_merge_redelivers_the_batch(archiver, monkeypatch):
    monkeypatch.setattr(archiver, "cold_store", lambda: _Store(fail=True))
    out = archiver.handler({"Records": [_message("m-1"), _message("m-2", event_id="e2")]}, _CTX)
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-1"}, {"itemIdentifier": "m-2"}]}


def test_a_full_batch_of_large_events_is_archived_within_the_statement_limit(archiver, monkeypatch):
    # a test deployment: 1,000 events with ~1 KB of detail rendered one MERGE
    # past Athena's 262,144-character QueryString limit, so every redelivery of
    # the batch failed until it dead-lettered.
    from shared_utilities.cold_store import MAX_STATEMENT_BYTES

    athena = _Athena()
    monkeypatch.setattr(archiver, "cold_store", lambda: _rendering_store(athena))
    records = [
        {
            "messageId": f"m-{n}",
            "body": json.dumps(_envelope(f"evt-{n}", {"channels": ["c" * 1_000]})),
        }
        for n in range(1_000)
    ]
    out = archiver.handler({"Records": records}, _CTX)
    assert out == {"batchItemFailures": []}
    assert len(athena.queries) > 1
    assert all(len(q.encode("utf-8")) <= MAX_STATEMENT_BYTES for q in athena.queries)


def test_an_event_too_large_for_any_merge_is_isolated(archiver, monkeypatch):
    athena = _Athena()
    monkeypatch.setattr(archiver, "cold_store", lambda: _rendering_store(athena))
    huge = _envelope("evt-2", {"blob": "x" * 262_144})
    out = archiver.handler(
        {"Records": [_message("m-1"), {"messageId": "m-2", "body": json.dumps(huge)}]}, _CTX
    )
    assert out == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}
    (sql,) = athena.queries
    assert "evt-1" in sql


def test_the_schema_is_the_published_one(archiver):
    from infra.cold_mappings import (
        EVENTS_COLUMN_TYPES,
        EVENTS_KEY_COLUMNS,
        EVENTS_TABLE,
    )

    assert archiver.COLUMN_TYPES is EVENTS_COLUMN_TYPES
    assert EVENTS_KEY_COLUMNS == ("tenant_id", "event_id")
    assert EVENTS_TABLE == "events"
