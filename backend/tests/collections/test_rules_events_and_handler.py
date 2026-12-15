"""CollectionRuleStateChanged from real rule rows, and the SQS handler of the consumer."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
from domain import keys
from domain.models import RuleState
from domain.stream_events import classify
from infra.table import from_dynamo

from .items_support import OWNER, asset_key, caller
from .rules_support import DOC2, C, RulesWorld, completed, hit, miss
from .support import TENANT
from .test_relay import assert_valid, record

# --- relay -------------------------------------------------------------------------------


def _raw(world, rule_id):
    key = {"PK": keys.collection_pk(TENANT, C), "SK": keys.rule_sk(rule_id)}
    row = world.rule_rows._table.get_item(Key=key, ConsistentRead=True).get("Item")
    return from_dynamo(row)


@pytest.fixture
def world(dynamodb, clock):
    return RulesWorld(dynamodb, clock)


def _states(old, new):
    events = classify(record(old, new)).events
    for event in events:
        assert_valid(event)
    return [e.detail["state"] for e in events]


class TestRuleStateEvents:
    def test_each_state_change_and_a_new_version_emit_one_valid_event(self, world):
        rule = world.new_rule()
        before = _raw(world, rule.rule_id)
        world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        after = _raw(world, rule.rule_id)
        assert _states(before, after) == ["backfilling"]
        assert classify(record(before, after)).events[0].detail["ruleVersion"] == 2

    def test_the_completion_event_carries_the_backfill_counts(self, world):
        rule = world.new_rule()
        before = _raw(world, rule.rule_id)
        world.consumer().handle(*completed(rule.rule_id, rule.backfill_id, hits=4))
        after = _raw(world, rule.rule_id)
        (event,) = classify(record(before, after)).events
        assert_valid(event)
        assert event.detail["state"] == "ready"
        assert event.detail["backfill"]["hitCount"] == 4
        assert event.detail["backfill"]["backfillId"] == rule.backfill_id

    def test_deleting_is_a_valid_state_and_progress_writes_are_silent(self, world):
        rule = world.new_rule()
        before = _raw(world, rule.rule_id)
        world.rules.delete_rule(caller(OWNER), C, rule.rule_id)
        deleting = _raw(world, rule.rule_id)
        assert _states(before, deleting) == ["deleting"]
        world.rule_rows.save_progress(
            C,
            rule.rule_id,
            expected_rule_version=1,
            updated_by="x",
            not_states=(),
            checkpoint={"kind": "delete", "token": "t", "processed": 3, "removed": 1, "kept": 2},
        )
        assert _states(deleting, _raw(world, rule.rule_id)) == []

    def test_sweep_progress_and_drift_writes_are_silent(self, world):
        rule = world.new_rule()
        world.consumer().handle(*completed(rule.rule_id, rule.backfill_id, hits=0))
        row = world.rule_rows.get(C, rule.rule_id)
        assert row.state == RuleState.READY
        before = _raw(world, rule.rule_id)
        world.rule_rows.save_progress(
            C, rule.rule_id, expected_rule_version=1, updated_by="x", last_backfill={"drift": 2}
        )
        assert _states(before, _raw(world, rule.rule_id)) == []


# --- handler -----------------------------------------------------------------------------


class _Context:
    function_name = "collections-saved-match"
    memory_limit_in_mb = 128
    invoked_function_arn = "arn:aws:lambda:us-east-1:111122223333:function:collections-saved-match"
    aws_request_id = "req-1"

    @staticmethod
    def get_remaining_time_in_millis() -> int:
        return 600_000


CONTEXT = _Context()
_HANDLER = Path(__file__).resolve().parents[2] / "src" / "collections" / "workers" / "saved_match"


def _load():
    spec = importlib.util.spec_from_file_location("_saved_match_handler", _HANDLER / "handler.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["_saved_match_handler"] = module
    spec.loader.exec_module(module)
    return module


def _record(message_id, detail_type, detail, *, arn="arn:aws:sqs:us-east-1:111122223333:q"):
    body = {"detail-type": detail_type, "source": "media-lake.search", "detail": detail}
    return {"messageId": message_id, "body": json.dumps(body), "eventSourceARN": arn}


@pytest.fixture
def module(world, monkeypatch):
    mod = _load()
    seen = {}

    def factory(tenant_id, arn, deadline):
        seen["arn"] = arn
        return world.consumer()

    monkeypatch.setattr(mod, "consumer_factory", factory)
    mod.seen = seen
    return mod


class TestHandler:
    def test_applies_hits_and_reports_nothing_failed(self, world, module):
        rule = world.new_rule()
        event = {
            "Records": [
                _record("m1", *hit(rule.rule_id, "a1")),
                _record("m2", *hit(rule.rule_id, "a2")),
                _record("m3", *miss(rule.rule_id, "a2", seq=2)),
            ]
        }
        assert module.handler(event, CONTEXT) == {"batchItemFailures": []}
        assert world.items.get(C, asset_key("a1")).present
        assert world.items.get(C, asset_key("a2")) is None

    def test_a_bad_record_fails_alone(self, world, module):
        rule = world.new_rule()
        event = {
            "Records": [
                {"messageId": "bad", "body": "not json"},
                _record("ok", *hit(rule.rule_id, "a1")),
                _record("unknown", "SavedMatchHit", {"tenant_id": TENANT, "owner_ref": "x"}),
                {"messageId": "notenant", "body": json.dumps({"detail-type": "x", "detail": {}})},
            ]
        }
        failed = {f["itemIdentifier"] for f in module.handler(event, CONTEXT)["batchItemFailures"]}
        assert failed == {"bad", "unknown", "notenant"}
        assert world.items.get(C, asset_key("a1")).present

    def test_a_completion_before_its_registration_is_saved_is_reported_to_retry(
        self, world, module
    ):
        rule = world.new_rule()
        world.rule_rows.set_state(
            C,
            rule.rule_id,
            RuleState.PENDING,
            expected_rule_version=1,
            updated_by="u",
            backfill_id=None,
        )
        event = {"Records": [_record("late", *completed(rule.rule_id, "bf9"))]}
        assert module.handler(event, CONTEXT) == {"batchItemFailures": [{"itemIdentifier": "late"}]}

    def test_a_storage_error_fails_the_record(self, world, module, monkeypatch):
        rule = world.new_rule()

        def boom(*a, **k):
            raise RuntimeError("table down")

        monkeypatch.setattr(world.items, "rule_hit", boom)
        event = {"Records": [_record("m1", *hit(rule.rule_id, "a1"))]}
        assert module.handler(event, CONTEXT)["batchItemFailures"] == [{"itemIdentifier": "m1"}]

    def test_the_consumer_gets_the_queue_it_came_from(self, world, module):
        rule = world.new_rule()
        module.handler({"Records": [_record("m1", *hit(rule.rule_id, "a1"))]}, CONTEXT)
        assert module.seen["arn"] == "arn:aws:sqs:us-east-1:111122223333:q"

    def test_job_messages_run_through_the_same_path(self, world, module):
        rule = world.new_rule()
        world.rules.delete_rule(caller(OWNER), C, rule.rule_id, items="remove")
        job = {
            "tenant_id": TENANT,
            "collection_id": C,
            "rule_id": rule.rule_id,
            "job": "delete",
        }
        assert module.handler({"Records": [_record("j", "CollectionRuleJob", job)]}, CONTEXT) == {
            "batchItemFailures": []
        }
        assert world.rule_rows.get(C, rule.rule_id) is None

    def test_an_empty_batch(self, module):
        assert module.handler({}, CONTEXT) == {"batchItemFailures": []}

    def test_the_old_stub_message_is_gone(self):
        assert not hasattr(_load(), "NOT_IMPLEMENTED")


class TestSizeWatchWiring:
    """The consumer's role cannot search the collections index, so its watch must not."""

    def test_the_watch_counts_through_the_items_index_only(self, monkeypatch):
        mod = _load()
        searched: list[str] = []

        class Client:
            def search(self, *, index, routing, body):  # noqa: ARG002
                searched.append(index)
                if index != "items-index":
                    raise PermissionError(index)
                return {"hits": {"total": {"value": 3}}}

        fake = types.ModuleType("opensearch_client")
        fake.get_client = lambda: Client()
        monkeypatch.setitem(sys.modules, "opensearch_client", fake)
        monkeypatch.setenv("OPENSEARCH_COLLECTION_INDEX", "collections-index")
        monkeypatch.setenv("OPENSEARCH_COLLECTION_ITEMS_INDEX", "items-index")
        mod._cache.pop("size_watch", None)
        try:
            counter = mod._size_watch()._counter
            assert counter.item_count("t1", "c1") == 3
        finally:
            mod._cache.pop("size_watch", None)
        assert searched == ["items-index"]
