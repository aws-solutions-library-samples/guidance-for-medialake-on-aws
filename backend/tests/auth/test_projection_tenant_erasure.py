"""Auth's erasure of the ``authz-projection`` table on ``TenantDeletionRequested``.

Backs the ``auth-projection-erasure`` entry in ``contracts/consumers.json``. The table is
moto's DynamoDB with the same tenant index the stack creates, so the paged query, the
deletes and the resume after a partial run are the table's behaviour, not a mock's.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

_REPO = Path(__file__).resolve().parents[3]
_WORKER = _REPO / "backend" / "src" / "auth" / "workers" / "tenant_erasure"
_FIXTURES = _REPO / "contracts" / "events" / "fixtures"

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "auth-projection-erasure")

# Appended, never prepended: the worker's own ``handler.py`` must not shadow the custom
# authorizer's ``handler`` for the other suites in this process.
_WRITER = _REPO / "backend" / "src" / "auth" / "workers" / "collection_access"
if str(_WRITER) not in sys.path:
    sys.path.append(str(_WRITER))
if str(_WORKER) not in sys.path:
    sys.path.append(str(_WORKER))

import projection_erasure as erasure  # noqa: E402

TABLE = "test-authz-projection"
TENANT = "tnt-01J8Z4K2QW"
OTHER = "tnt-other"
CONTEXT = MagicMock(get_remaining_time_in_millis=MagicMock(return_value=300_000))


def _load_handler():
    spec = importlib.util.spec_from_file_location(
        "_auth_projection_erasure_handler", _WORKER / "handler.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def table():
    """The projection table with the tenant index, as ``ApiStack`` defines it."""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        created = resource.create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "tenant_id", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": erasure.TENANT_INDEX,
                    "KeySchema": [
                        {"AttributeName": "tenant_id", "KeyType": "HASH"},
                        {"AttributeName": "PK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "KEYS_ONLY"},
                }
            ],
        )
        yield created


def _fill(table, tenant: str, count: int) -> None:
    with table.batch_writer() as batch:
        for i in range(count):
            batch.put_item(
                Item={
                    "PK": f"RESOURCE#{tenant}#Collection#c{i}",
                    "SK": "ROW",
                    "tenant_id": tenant,
                    "resource_id": f"c{i}",
                    "status": "active",
                }
            )


def _rows(table, tenant: str) -> int:
    prefix = f"RESOURCE#{tenant}#"
    items, start = [], {}
    while True:
        page = table.scan(**start)
        items += [i for i in page["Items"] if i["PK"].startswith(prefix)]
        if "LastEvaluatedKey" not in page:
            return len(items)
        start = {"ExclusiveStartKey": page["LastEvaluatedKey"]}


class TestEraseTenant:
    def test_deletes_every_row_of_the_tenant_across_pages(self, table):
        _fill(table, TENANT, erasure.PAGE_SIZE * 2 + 17)
        assert erasure.erase_tenant(table, TENANT) == erasure.PAGE_SIZE * 2 + 17
        assert _rows(table, TENANT) == 0

    def test_leaves_other_tenants_alone(self, table):
        _fill(table, TENANT, 5)
        _fill(table, OTHER, 7)
        erasure.erase_tenant(table, TENANT)
        assert _rows(table, OTHER) == 7

    def test_a_tenant_whose_id_prefixes_another_keeps_the_other(self, table):
        _fill(table, "tnt-a", 3)
        _fill(table, "tnt-ab", 4)
        erasure.erase_tenant(table, "tnt-a")
        assert _rows(table, "tnt-ab") == 4

    def test_a_tombstone_is_erased_too(self, table):
        table.put_item(
            Item={
                "PK": f"RESOURCE#{TENANT}#Collection#gone",
                "SK": "ROW",
                "tenant_id": TENANT,
                "status": "purged",
            }
        )
        assert erasure.erase_tenant(table, TENANT) == 1
        assert _rows(table, TENANT) == 0

    def test_a_tenant_with_no_rows_deletes_nothing(self, table):
        assert erasure.erase_tenant(table, TENANT) == 0

    def test_a_run_that_runs_out_of_time_stops_and_the_next_run_resumes(self, table):
        _fill(table, TENANT, erasure.PAGE_SIZE * 3)
        pages = iter([True, False])
        with pytest.raises(erasure.ErasureIncomplete):
            erasure.erase_tenant(table, TENANT, has_time=lambda: next(pages))
        left = _rows(table, TENANT)
        assert 0 < left < erasure.PAGE_SIZE * 3
        assert erasure.erase_tenant(table, TENANT) == left
        assert _rows(table, TENANT) == 0

    @pytest.mark.parametrize("bad", ["", "a#b", None, 7])
    def test_an_unusable_tenant_id_is_refused_before_anything_is_read(self, table, bad):
        _fill(table, TENANT, 2)
        with pytest.raises(ValueError):
            erasure.erase_tenant(table, bad)
        assert _rows(table, TENANT) == 2


class TestErasedMarker:
    def _marker(self, table, tenant=TENANT):
        return table.get_item(Key=erasure.erased_marker_key(tenant)).get("Item")

    def test_the_run_marks_the_tenant_and_keeps_the_marker(self, table):
        _fill(table, TENANT, 3)
        erasure.erase_tenant(table, TENANT)
        assert self._marker(table) is not None
        assert _rows(table, TENANT) == 0

    def test_the_marker_is_written_before_the_first_delete(self, table):
        _fill(table, TENANT, 3)
        seen = []
        real_batch_writer = table.batch_writer

        def spying():
            seen.append(self._marker(table) is not None)
            return real_batch_writer()

        table.batch_writer = spying
        erasure.erase_tenant(table, TENANT)
        assert seen == [True]

    def test_a_tenant_with_no_rows_is_still_marked(self, table):
        erasure.erase_tenant(table, TENANT)
        assert self._marker(table) is not None

    def test_marking_twice_keeps_the_first_time(self, table):
        erasure.mark_tenant_erased(table, TENANT, now="2026-01-01T00:00:00+00:00")
        erasure.mark_tenant_erased(table, TENANT, now="2026-02-02T00:00:00+00:00")
        assert self._marker(table)["marked_at"] == "2026-01-01T00:00:00+00:00"

    def test_another_tenant_is_not_marked(self, table):
        erasure.erase_tenant(table, TENANT)
        assert self._marker(table, OTHER) is None

    def test_the_marker_is_not_in_the_tenant_index(self, table):
        erasure.mark_tenant_erased(table, TENANT)
        page = table.query(
            IndexName=erasure.TENANT_INDEX,
            KeyConditionExpression=Key("tenant_id").eq(TENANT),
        )
        assert page["Items"] == []

    def test_the_writer_and_the_eraser_agree_on_the_marker_key(self):
        import projection_writer

        for tenant in (TENANT, OTHER, "tnt-a"):
            assert projection_writer.erased_marker_key(tenant) == erasure.erased_marker_key(tenant)

    def test_a_row_written_after_the_erasure_is_refused_by_the_consumer(self, table):
        import projection_writer

        erasure.erase_tenant(table, TENANT)
        row = {
            "PK": f"RESOURCE#{TENANT}#Collection#late",
            "SK": "ROW",
            "tenant_id": TENANT,
            "version": 3,
            "path_version": 0,
            "status": "active",
        }
        outcome = projection_writer.write_row(table, row, now="2026-12-08T00:00:00+00:00")
        assert outcome is projection_writer.WriteOutcome.ERASED
        assert _rows(table, TENANT) == 0


class TestAcknowledgement:
    def test_the_ack_names_the_domain_and_contract_version_the_audit_verifier_expects(self):
        from audit.domain.erasure_verification import EXPECTED_ERASURE_DOMAINS

        ack = erasure.TenantDataErased(tenant_id=TENANT, rows_deleted=3)
        assert (ack.source, ack.detail_type) == ("media-lake.auth", "TenantDataErased")
        assert ack.domain == "authz-projection"
        assert ack.erasure_contract_version == "1"
        assert ack.domain in EXPECTED_ERASURE_DOMAINS


def _record(message_id: str, body) -> dict:
    return {"messageId": message_id, "body": body if isinstance(body, str) else json.dumps(body)}


def _event(**detail) -> dict:
    envelope = json.loads((_FIXTURES / "tenant-deletion-requested.valid.json").read_text())
    envelope["detail"].update(detail)
    return envelope


@pytest.fixture
def worker(table, monkeypatch):
    monkeypatch.setenv("AUTHZ_PROJECTION_TABLE_NAME", TABLE)
    module = _load_handler()
    module._table = table
    published: list = []
    monkeypatch.setattr(
        module, "publish_event", lambda event, **_: published.append(event) or "evt-1"
    )
    module.published = published
    return module


class TestHandler:
    def test_erases_the_tenant_and_acknowledges_once(self, worker, table):
        _fill(table, TENANT, 30)
        _fill(table, OTHER, 2)
        result = worker.handler({"Records": [_record("m1", _event())]}, CONTEXT)
        assert result == {"batchItemFailures": []}
        assert _rows(table, TENANT) == 0 and _rows(table, OTHER) == 2
        (ack,) = worker.published
        assert (ack.tenant_id, ack.domain, ack.rows_deleted) == (TENANT, "authz-projection", 30)
        assert ack.erasure_contract_version == "1"

    def test_a_redelivery_after_completion_acknowledges_again_and_deletes_nothing(
        self, worker, table
    ):
        _fill(table, TENANT, 3)
        worker.handler({"Records": [_record("m1", _event())]}, CONTEXT)
        result = worker.handler({"Records": [_record("m1", _event())]}, CONTEXT)
        assert result == {"batchItemFailures": []}
        assert [a.rows_deleted for a in worker.published] == [3, 0]

    def test_unusable_events_fail_and_are_never_acknowledged(self, worker, table):
        _fill(table, TENANT, 3)
        other_source = _event()
        other_source["source"] = "media-lake.users"
        other_type = _event()
        other_type["detail-type"] = "MemberRemoved"
        records = [
            _record("bad-json", "{not json"),
            _record("not-an-object", "[1, 2]"),
            _record("no-tenant", _event(tenant_id="")),
            _record("separator", _event(tenant_id="a#b")),
            _record("wrong-source", other_source),
            _record("wrong-type", other_type),
        ]
        result = worker.handler({"Records": records}, CONTEXT)
        assert {f["itemIdentifier"] for f in result["batchItemFailures"]} == {
            r["messageId"] for r in records
        }
        assert worker.published == []
        assert _rows(table, TENANT) == 3

    def test_one_bad_record_does_not_block_a_good_one(self, worker, table):
        _fill(table, TENANT, 2)
        result = worker.handler(
            {"Records": [_record("bad", "{nope"), _record("good", _event())]}, CONTEXT
        )
        assert result == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
        assert _rows(table, TENANT) == 0 and len(worker.published) == 1

    def test_out_of_time_fails_the_record_without_acknowledging_and_resumes(self, worker, table):
        _fill(table, TENANT, erasure.PAGE_SIZE * 2)
        short = MagicMock(
            get_remaining_time_in_millis=MagicMock(side_effect=[300_000, 1_000, 1_000])
        )
        result = worker.handler({"Records": [_record("m1", _event())]}, short)
        assert result == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
        assert worker.published == []
        assert 0 < _rows(table, TENANT) < erasure.PAGE_SIZE * 2

        result = worker.handler({"Records": [_record("m1", _event())]}, CONTEXT)
        assert result == {"batchItemFailures": []}
        assert _rows(table, TENANT) == 0 and len(worker.published) == 1

    def test_a_failed_publish_fails_the_record_and_the_redelivery_acknowledges(
        self, worker, table, monkeypatch
    ):
        _fill(table, TENANT, 2)
        monkeypatch.setattr(worker, "publish_event", lambda *_a, **_k: None)
        result = worker.handler({"Records": [_record("m1", _event())]}, CONTEXT)
        assert result == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
        monkeypatch.setattr(
            worker, "publish_event", lambda event, **_: worker.published.append(event) or "e"
        )
        assert worker.handler({"Records": [_record("m1", _event())]}, CONTEXT) == {
            "batchItemFailures": []
        }
        assert len(worker.published) == 1

    def test_a_storage_error_fails_the_record(self, worker, monkeypatch):
        def boom(*_a, **_k):
            raise RuntimeError("throttled")

        monkeypatch.setattr(worker, "erase_tenant", boom)
        result = worker.handler({"Records": [_record("m1", _event())]}, CONTEXT)
        assert result == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
        assert worker.published == []
