"""Auth's collection access projection: mapper, conditional writer and SQS handler.

Backs the ``auth-collection-access-projection`` entry in ``contracts/consumers.json``.
The writer tests run against moto's DynamoDB, which evaluates the real condition
expression, so ordering, replay and tombstone behaviour are the table's, not a mock's.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import sys
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

_REPO = Path(__file__).resolve().parents[3]
_WORKER = _REPO / "backend" / "src" / "auth" / "workers" / "collection_access"
_FIXTURES = _REPO / "contracts" / "events" / "fixtures"

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "MediaLake")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "auth-collection-access")

# The worker imports its siblings flat, as Lambda unpacks it. The sibling names are
# unique to this worker. Appended, never prepended: the worker's own ``handler.py`` must
# not shadow the custom authorizer's ``handler`` for the other suites in this process
# (this file loads the worker's handler by path, under its own module name).
if str(_WORKER) not in sys.path:
    sys.path.append(str(_WORKER))

import projection_mapper as mapper  # noqa: E402
import projection_writer as writer  # noqa: E402

TABLE = "test-authz-projection"
NOW = "2026-12-08T10:00:05+00:00"


def _load_handler():
    spec = importlib.util.spec_from_file_location(
        "_auth_collection_access_handler", _WORKER / "handler.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text())


def _detail(**overrides) -> dict:
    detail = copy.deepcopy(_fixture("collection-access-changed.valid.json")["detail"])
    detail.update(overrides)
    return detail


def _envelope(**overrides) -> dict:
    return {
        "detail-type": "CollectionAccessChanged",
        "source": "media-lake.collections",
        "detail": _detail(**overrides),
    }


def _row(**overrides) -> dict:
    return mapper.map_event(
        "media-lake.collections", "CollectionAccessChanged", _detail(**overrides)
    )


@pytest.fixture
def table():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        created = resource.create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
        )
        yield created


def _stored(table, row: dict) -> dict:
    return table.get_item(Key={"PK": row["PK"], "SK": "ROW"})["Item"]


# ── mapper ────────────────────────────────────────────────────────────────


class TestMapper:
    def test_fixture_event_becomes_the_row_in_the_design(self):
        row = _row()
        assert row == {
            "PK": "RESOURCE#tnt-01J8Z4K2QW#Collection#col-01J9A0B1C2",
            "SK": "ROW",
            "entity_type": "Collection",
            "tenant_id": "tnt-01J8Z4K2QW",
            "resource_id": "col-01J9A0B1C2",
            "version": 12,
            "path_version": 2,
            "status": "active",
            "owner_kind": "user",
            "owner_id": "user-789",
            "parent_id": "col-01J9A0B000",
            "path": ["col-01J9A0B000"],
            "inherit": True,
            "grants": {
                "users": {"user-456": {"level": "editor"}},
                "teams": {"team-1": {"level": "viewer", "expires_at": "2027-03-01T00:00:00Z"}},
                "tenant": {},
            },
            "last_event_id": "evt-01J90007",
        }

    def test_unknown_fields_are_ignored(self):
        assert "x_future_field" not in _row(another_new_field={"a": 1})

    def test_the_invalid_fixture_is_malformed(self):
        invalid = _fixture("collection-access-changed.invalid.json")
        with pytest.raises(mapper.MalformedEvent, match="version"):
            mapper.map_event(invalid["source"], invalid["detail-type"], invalid["detail"])

    def test_a_root_has_a_null_parent_and_empty_path(self):
        row = _row(parent_id=None, path=[])
        assert row["parent_id"] is None
        assert row["path"] == []

    def test_the_blocked_flag_is_stored_only_when_true_and_must_be_a_boolean(self):
        assert _row(pathRewriteBlocked=True)["path_rewrite_blocked"] is True
        assert "path_rewrite_blocked" not in _row()
        assert "path_rewrite_blocked" not in _row(pathRewriteBlocked=False)
        with pytest.raises(mapper.MalformedEvent, match="pathRewriteBlocked"):
            _row(pathRewriteBlocked="yes")

    def test_a_missing_path_version_is_zero(self):
        detail = _detail()
        del detail["pathVersion"]
        row = mapper.map_event("media-lake.collections", "CollectionAccessChanged", detail)
        assert row["path_version"] == 0

    def test_a_purged_event_becomes_a_tombstone_that_grants_nothing(self):
        row = _row(status="purged")
        assert row["status"] == "purged"
        assert row["version"] == 12
        assert row["owner_kind"] is None and row["owner_id"] is None
        assert row["path"] == []
        assert row["grants"] == {"users": {}, "teams": {}, "tenant": {}}

    def test_a_purged_event_needs_no_owner_or_grants(self):
        detail = _detail(status="purged")
        for field in ("owner", "grants", "path", "inherit", "parent_id"):
            del detail[field]
        row = mapper.map_event("media-lake.collections", "CollectionAccessChanged", detail)
        assert row["status"] == "purged"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"version": 0},
            {"version": True},
            {"version": "12"},
            {"pathVersion": -1},
            {"status": "archived"},
            {"owner": {"kind": "group", "id": "g"}},
            {"owner": {"kind": "user"}},
            {"inherit": "yes"},
            {"path": ["a", ""]},
            {"parent_id": ""},
            {"event_id": ""},
            {"tenant_id": "tnt#1"},
            {"collection_id": "col#1"},
            {"grants": {"users": {}, "teams": {}}},
            {"grants": {"users": {"u": {"level": "owner"}}, "teams": {}, "tenant": {}}},
            {
                "grants": {
                    "users": {"u": {"level": "viewer", "expiresAt": 5}},
                    "teams": {},
                    "tenant": {},
                }
            },
        ],
    )
    def test_a_malformed_event_is_refused(self, overrides):
        with pytest.raises(mapper.MalformedEvent):
            _row(**overrides)

    def test_an_unregistered_detail_type_is_refused(self):
        with pytest.raises(mapper.MalformedEvent, match="no mapper"):
            mapper.map_event("media-lake.collections", "CollectionCreated", _detail())

    def test_the_source_must_match_the_registered_one(self):
        with pytest.raises(mapper.MalformedEvent, match="must come from"):
            mapper.map_event("media-lake.other", "CollectionAccessChanged", _detail())

    def test_the_registry_is_keyed_by_detail_type(self):
        assert set(mapper.MAPPERS) == {"CollectionAccessChanged"}


# ── writer ────────────────────────────────────────────────────────────────


class TestWriter:
    def test_every_row_the_mapper_makes_carries_the_tenant_index_key(self):
        assert _row()["tenant_id"] == "tnt-01J8Z4K2QW"
        assert _row(status="purged")["tenant_id"] == "tnt-01J8Z4K2QW"

    @pytest.mark.parametrize("tenant", [None, ""])
    def test_a_row_without_tenant_id_is_refused_so_it_cannot_escape_erasure(self, table, tenant):
        row = {**_row(), "tenant_id": tenant}
        with pytest.raises(ValueError, match="tenant_id"):
            writer.write_row(table, row, now=NOW)
        assert "Item" not in table.get_item(Key={"PK": row["PK"], "SK": "ROW"})

    def test_the_first_event_creates_the_row(self, table):
        row = _row()
        assert writer.write_row(table, row, now=NOW) is writer.WriteOutcome.WRITTEN
        stored = _stored(table, row)
        assert stored["version"] == 12 and stored["updated_at"] == NOW

    def test_a_newer_version_replaces_the_row(self, table):
        writer.write_row(table, _row(version=5, event_id="e5"), now=NOW)
        outcome = writer.write_row(table, _row(version=6, event_id="e6"), now=NOW)
        assert outcome is writer.WriteOutcome.WRITTEN
        assert _stored(table, _row())["last_event_id"] == "e6"

    def test_an_older_version_is_ignored(self, table):
        writer.write_row(table, _row(version=6, event_id="e6"), now=NOW)
        outcome = writer.write_row(table, _row(version=5, event_id="e5"), now=NOW)
        assert outcome is writer.WriteOutcome.STALE
        assert _stored(table, _row())["last_event_id"] == "e6"

    def test_an_equal_version_and_path_version_is_a_duplicate(self, table):
        writer.write_row(table, _row(event_id="first"), now=NOW)
        outcome = writer.write_row(table, _row(event_id="second"), now=NOW)
        assert outcome is writer.WriteOutcome.STALE
        assert _stored(table, _row())["last_event_id"] == "first"

    def test_an_equal_version_with_a_newer_path_version_replaces_the_row(self, table):
        writer.write_row(table, _row(pathVersion=2, path=["a"], event_id="p2"), now=NOW)
        outcome = writer.write_row(
            table, _row(pathVersion=3, path=["b", "a"], event_id="p3"), now=NOW
        )
        assert outcome is writer.WriteOutcome.WRITTEN
        stored = _stored(table, _row())
        assert stored["path"] == ["b", "a"] and stored["path_version"] == 3

    def test_an_equal_version_with_an_older_path_version_is_ignored(self, table):
        writer.write_row(table, _row(pathVersion=3, event_id="p3"), now=NOW)
        outcome = writer.write_row(table, _row(pathVersion=2, event_id="p2"), now=NOW)
        assert outcome is writer.WriteOutcome.STALE
        assert _stored(table, _row())["path_version"] == 3

    def test_a_newer_version_wins_over_a_higher_path_version(self, table):
        writer.write_row(table, _row(version=5, pathVersion=9), now=NOW)
        outcome = writer.write_row(table, _row(version=6, pathVersion=1), now=NOW)
        assert outcome is writer.WriteOutcome.WRITTEN

    def test_a_replay_leaves_the_row_unchanged(self, table):
        row = _row()
        writer.write_row(table, row, now=NOW)
        before = _stored(table, row)
        assert (
            writer.write_row(table, row, now="2026-12-09T00:00:00+00:00")
            is writer.WriteOutcome.STALE
        )
        assert _stored(table, row) == before

    @pytest.mark.parametrize("order", [(1, 2, 3), (3, 2, 1), (2, 3, 1), (3, 1, 2)])
    def test_any_delivery_order_converges_on_the_newest_row(self, table, order):
        for version in order:
            writer.write_row(table, _row(version=version, event_id=f"e{version}"), now=NOW)
        assert _stored(table, _row())["last_event_id"] == "e3"

    def test_a_purge_leaves_a_tombstone(self, table):
        writer.write_row(table, _row(version=5), now=NOW)
        outcome = writer.write_row(table, _row(version=6, status="purged"), now=NOW)
        assert outcome is writer.WriteOutcome.WRITTEN
        stored = _stored(table, _row())
        assert stored["status"] == "purged" and stored["grants"]["users"] == {}

    def test_a_late_older_event_does_not_resurrect_a_purged_collection(self, table):
        writer.write_row(table, _row(version=6, status="purged"), now=NOW)
        outcome = writer.write_row(table, _row(version=5), now=NOW)
        assert outcome is writer.WriteOutcome.STALE
        assert _stored(table, _row())["status"] == "purged"

    def test_nothing_replaces_a_tombstone_even_with_a_higher_version(self, table):
        writer.write_row(table, _row(version=6, status="purged"), now=NOW)
        outcome = writer.write_row(table, _row(version=9), now=NOW)
        assert outcome is writer.WriteOutcome.STALE
        assert _stored(table, _row())["status"] == "purged"

    def test_a_purge_wins_over_a_live_row_of_the_same_version(self, table):
        writer.write_row(table, _row(version=6), now=NOW)
        outcome = writer.write_row(table, _row(version=6, status="purged"), now=NOW)
        assert outcome is writer.WriteOutcome.WRITTEN
        assert _stored(table, _row())["status"] == "purged"

    def test_a_replayed_purge_is_a_no_op(self, table):
        writer.write_row(table, _row(version=6, status="purged"), now=NOW)
        outcome = writer.write_row(table, _row(version=6, status="purged"), now=NOW)
        assert outcome is writer.WriteOutcome.STALE

    def test_a_deleted_collection_keeps_its_facts(self, table):
        writer.write_row(table, _row(version=6, status="deleted"), now=NOW)
        stored = _stored(table, _row())
        assert stored["status"] == "deleted" and stored["owner_id"] == "user-789"

    def test_rows_of_different_tenants_and_collections_do_not_interact(self, table):
        writer.write_row(table, _row(version=9), now=NOW)
        other_tenant = writer.write_row(table, _row(tenant_id="tnt-other", version=1), now=NOW)
        other_collection = writer.write_row(table, _row(collection_id="col-2", version=1), now=NOW)
        assert other_tenant is other_collection is writer.WriteOutcome.WRITTEN

    def test_another_dynamodb_error_is_raised(self):
        class Failing:
            name = TABLE

            class meta:  # noqa: N801
                class client:  # noqa: N801
                    @staticmethod
                    def transact_write_items(**_):
                        raise ClientError(
                            {"Error": {"Code": "ProvisionedThroughputExceededException"}},
                            "TransactWriteItems",
                        )

        with pytest.raises(ClientError):
            writer.write_row(Failing(), _row(), now=NOW)

    @staticmethod
    def _conflicting(failures: int, *, message_only: bool = False):
        calls = {"n": 0}

        class Flaky:
            name = TABLE

            class meta:  # noqa: N801
                class client:  # noqa: N801
                    @staticmethod
                    def transact_write_items(**_):
                        calls["n"] += 1
                        if calls["n"] <= failures:
                            response = {
                                "Error": {
                                    "Code": "TransactionCanceledException",
                                    "Message": (
                                        "Transaction cancelled, please refer cancellation "
                                        "reasons for specific reasons [None, TransactionConflict]"
                                    ),
                                }
                            }
                            if not message_only:
                                response["CancellationReasons"] = [
                                    {"Code": "None"},
                                    {"Code": "TransactionConflict"},
                                ]
                            raise ClientError(response, "TransactWriteItems")

        return Flaky, calls

    def test_a_transaction_conflict_is_retried_in_process(self, monkeypatch):
        sleeps: list[float] = []
        monkeypatch.setattr(writer.time, "sleep", sleeps.append)
        flaky, calls = self._conflicting(2)
        assert writer.write_row(flaky, _row(), now=NOW) is writer.WriteOutcome.WRITTEN
        assert calls["n"] == 3
        assert len(sleeps) == 2
        assert sleeps[1] > sleeps[0]

    def test_a_conflict_reported_only_in_the_message_is_retried_too(self, monkeypatch):
        monkeypatch.setattr(writer.time, "sleep", lambda _s: None)
        flaky, calls = self._conflicting(1, message_only=True)
        assert writer.write_row(flaky, _row(), now=NOW) is writer.WriteOutcome.WRITTEN
        assert calls["n"] == 2

    def test_a_conflict_that_never_clears_is_raised_after_the_attempts(self, monkeypatch):
        monkeypatch.setattr(writer.time, "sleep", lambda _s: None)
        flaky, calls = self._conflicting(100)
        with pytest.raises(ClientError):
            writer.write_row(flaky, _row(), now=NOW)
        assert calls["n"] == writer.CONFLICT_ATTEMPTS

    def test_a_row_of_an_erased_tenant_is_not_written(self, table):
        table.put_item(Item=writer.erased_marker_key(_row()["tenant_id"]))
        assert writer.write_row(table, _row(), now=NOW) is writer.WriteOutcome.ERASED
        assert "Item" not in table.get_item(Key={"PK": _row()["PK"], "SK": "ROW"})

    def test_a_purge_of_an_erased_tenant_is_not_written_either(self, table):
        table.put_item(Item=writer.erased_marker_key(_row()["tenant_id"]))
        outcome = writer.write_row(table, _row(version=9, status="purged"), now=NOW)
        assert outcome is writer.WriteOutcome.ERASED

    def test_the_marker_of_one_tenant_does_not_stop_another(self, table):
        table.put_item(Item=writer.erased_marker_key("tnt-gone"))
        assert writer.write_row(table, _row(), now=NOW) is writer.WriteOutcome.WRITTEN

    def test_a_marker_that_is_not_the_tenants_exact_id_does_not_match(self, table):
        table.put_item(Item=writer.erased_marker_key(_row()["tenant_id"] + "-2"))
        assert writer.write_row(table, _row(), now=NOW) is writer.WriteOutcome.WRITTEN

    def test_a_stale_row_of_a_live_tenant_is_still_stale(self, table):
        writer.write_row(table, _row(version=7), now=NOW)
        assert writer.write_row(table, _row(version=6), now=NOW) is writer.WriteOutcome.STALE


# ── handler ───────────────────────────────────────────────────────────────


@pytest.fixture
def worker(table, monkeypatch):
    monkeypatch.setenv("AUTHZ_PROJECTION_TABLE_NAME", TABLE)
    module = _load_handler()
    module._table = None
    return module


class _Context:
    function_name = "auth-collection-access"
    memory_limit_in_mb = 256
    invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:auth-collection-access"
    aws_request_id = "req-1"


CONTEXT = _Context()


def _record(message_id: str, body) -> dict:
    return {"messageId": message_id, "body": body if isinstance(body, str) else json.dumps(body)}


class TestHandler:
    def test_a_batch_is_projected_and_nothing_fails(self, worker, table):
        event = {
            "Records": [
                _record("m1", _envelope(collection_id="col-a")),
                _record("m2", _envelope(collection_id="col-b")),
            ]
        }
        assert worker.handler(event, CONTEXT) == {"batchItemFailures": []}
        assert _stored(table, _row(collection_id="col-a"))["resource_id"] == "col-a"
        assert _stored(table, _row(collection_id="col-b"))["resource_id"] == "col-b"

    def test_a_stale_or_duplicate_event_is_acknowledged(self, worker, table):
        newer = _record("m1", _envelope(version=7, event_id="e7"))
        older = _record("m2", _envelope(version=6, event_id="e6"))
        duplicate = _record("m3", _envelope(version=7, event_id="e7"))
        result = worker.handler({"Records": [newer, older, duplicate]}, CONTEXT)
        assert result == {"batchItemFailures": []}
        assert _stored(table, _row())["last_event_id"] == "e7"

    def test_a_malformed_event_is_reported_so_it_reaches_the_dlq(self, worker, table):
        invalid = _fixture("collection-access-changed.invalid.json")
        event = {
            "Records": [
                _record("bad-schema", invalid),
                _record("bad-json", "{not json"),
                _record("not-an-object", "[1, 2]"),
                _record("empty", ""),
                _record("good", _envelope()),
            ]
        }
        result = worker.handler(event, CONTEXT)
        assert result == {
            "batchItemFailures": [
                {"itemIdentifier": "bad-schema"},
                {"itemIdentifier": "bad-json"},
                {"itemIdentifier": "not-an-object"},
                {"itemIdentifier": "empty"},
            ]
        }
        assert _stored(table, _row())["version"] == 12

    def test_an_event_from_another_source_is_reported(self, worker):
        envelope = _envelope()
        envelope["source"] = "media-lake.other"
        result = worker.handler({"Records": [_record("m1", envelope)]}, CONTEXT)
        assert result == {"batchItemFailures": [{"itemIdentifier": "m1"}]}

    def test_a_storage_failure_fails_only_that_record(self, worker, table, monkeypatch):
        real_client = table.meta.client

        class FlakyClient:
            @staticmethod
            def transact_write_items(**kwargs):
                put = kwargs["TransactItems"][0]["Put"]
                if put["Item"]["resource_id"] == "col-bad":
                    raise ClientError(
                        {"Error": {"Code": "InternalServerError"}}, "TransactWriteItems"
                    )
                return real_client.transact_write_items(**kwargs)

        class Flaky:
            name = TABLE

            class meta:  # noqa: N801
                client = FlakyClient

        monkeypatch.setattr(worker, "_table", Flaky())
        event = {
            "Records": [
                _record("m1", _envelope(collection_id="col-bad")),
                _record("m2", _envelope(collection_id="col-ok")),
            ]
        }
        assert worker.handler(event, CONTEXT) == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
        assert _stored(table, _row(collection_id="col-ok"))["resource_id"] == "col-ok"

    def test_a_purge_through_the_handler_leaves_a_tombstone(self, worker, table):
        event = {
            "Records": [
                _record("m1", _envelope(version=5)),
                _record("m2", _envelope(version=6, status="purged")),
                _record("m3", _envelope(version=5, event_id="late")),
            ]
        }
        assert worker.handler(event, CONTEXT) == {"batchItemFailures": []}
        assert _stored(table, _row())["status"] == "purged"

    def test_events_of_an_erased_tenant_are_dropped_and_acknowledged(self, worker, table):
        table.put_item(Item=writer.erased_marker_key(_row()["tenant_id"]))
        event = {"Records": [_record("m1", _envelope()), _record("m2", _envelope(version=40))]}
        assert worker.handler(event, CONTEXT) == {"batchItemFailures": []}
        assert "Item" not in table.get_item(Key={"PK": _row()["PK"], "SK": "ROW"})

    def test_an_empty_batch_reports_nothing(self, worker):
        assert worker.handler({"Records": []}, CONTEXT) == {"batchItemFailures": []}
        assert worker.handler({}, CONTEXT) == {"batchItemFailures": []}

    def test_lag_is_measured_from_the_event_timestamp(self, worker):
        from datetime import UTC, datetime

        now = datetime(2026, 12, 8, 10, 0, 4, tzinfo=UTC)
        assert worker._lag_ms({"timestamp": "2026-12-08T10:00:00Z"}, now) == 4000
        assert worker._lag_ms({"timestamp": "2026-12-08T10:00:05Z"}, now) == 0
        assert worker._lag_ms({"timestamp": "garbage"}, now) is None
        assert worker._lag_ms({}, now) is None
