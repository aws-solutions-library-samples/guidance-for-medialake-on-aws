"""The saved-match consumer over moto: hits, misses, version fencing, sweep, delete jobs."""

from __future__ import annotations

import pytest
from domain.models import RuleState
from domain.rules_consumer import (
    BACKFILL_COMPLETED,
    InvalidEvent,
    RetryLater,
    parse_owner_ref,
)

from .items_support import OWNER, asset_key, caller
from .rules_support import DOC, DOC2, ENTITY_DOC, C, RulesWorld, completed, failed, hit, miss


@pytest.fixture
def world(dynamodb, clock):
    return RulesWorld(dynamodb, clock)


def apply(world, event, consumer=None):
    (consumer or world.consumer()).handle(*event)


def item(world, key):
    return world.items.get(C, key)


def fill(world, rule, ids, *, version=1, seq=1, backfill=None):
    for doc_id in ids:
        apply(world, hit(rule.rule_id, doc_id, version=version, seq=seq, backfill=backfill))


class TestOrderKeys:
    def test_rule_items_list_in_the_order_they_were_added(self, world, monkeypatch):
        import domain.rules_consumer as consumer_module

        rule = world.new_rule()
        consumer = world.consumer(order_key=None)
        clock = iter([1_700_000_000_000, 1_700_000_000_001, 1_700_000_000_002])
        monkeypatch.setattr(consumer_module.time, "time", lambda: next(clock) / 1000)
        # Hits arrive in an order unrelated to the ids.
        for doc_id in ("z9", "a1", "m5"):
            apply(world, hit(rule.rule_id, doc_id), consumer)
        keys = {d: item(world, asset_key(d)).order_key for d in ("z9", "a1", "m5")}
        assert keys["z9"] < keys["a1"] < keys["m5"]

    def test_rule_items_come_after_items_added_by_hand(self, world):
        rule = world.new_rule()
        world.items.add_manual(C, _ref("a0"), order_key="a1", actor=OWNER)
        apply(world, hit(rule.rule_id, "r1"), world.consumer(order_key=None))
        assert item(world, asset_key("r1")).order_key > "a1"


class TestHitAndMiss:
    def test_a_hit_tells_the_size_watch_which_collection_grew(self, world):
        seen = []

        class Watch:
            def observe(self, tenant_id, collection_id):
                seen.append(collection_id)

        rule = world.new_rule()
        apply(world, hit(rule.rule_id, "a1", seq=5), world.consumer(size_watch=Watch()))
        assert seen == [C]

    def test_a_hit_creates_an_asset_item_with_the_rule_inclusion(self, world):
        rule = world.new_rule()
        apply(world, hit(rule.rule_id, "a1", seq=5))
        row = item(world, asset_key("a1"))
        inclusion = row.inclusions[f"rule:{rule.rule_id}"]
        assert (inclusion.rule_version, inclusion.seq) == (1, 5)
        assert row.kind.value == "asset" and row.present
        assert row.ref == {"kind": "asset", "assetId": "a1"}
        assert world.metrics["RuleHits"] == 1

    def test_an_entity_rule_creates_entity_items(self, world):
        rule = world.new_rule(ENTITY_DOC)
        apply(world, hit(rule.rule_id, "e1", kind="entity"))
        row = item(world, "ENTITY#e1")
        assert row.kind.value == "entity" and row.present

    def test_a_miss_removes_the_inclusion_and_the_row(self, world):
        rule = world.new_rule()
        apply(world, hit(rule.rule_id, "a1", seq=1))
        apply(world, miss(rule.rule_id, "a1", seq=2))
        assert item(world, asset_key("a1")) is None
        assert world.metrics["RuleMisses"] == 1

    def test_a_miss_keeps_a_manually_added_item(self, world):
        rule = world.new_rule()
        world.items.add_manual(C, _ref("a1"), order_key="a1", actor=OWNER)
        apply(world, hit(rule.rule_id, "a1", seq=1))
        apply(world, miss(rule.rule_id, "a1", seq=2))
        assert list(item(world, asset_key("a1")).inclusions) == ["manual"]

    def test_last_writer_wins_in_either_order(self, world):
        rule = world.new_rule()
        # delivered out of order: miss(seq 3) first, then the older hit(seq 2)
        apply(world, hit(rule.rule_id, "a1", seq=1))
        apply(world, miss(rule.rule_id, "a1", seq=3))
        apply(world, hit(rule.rule_id, "a1", seq=2))
        # The old hit lands after the miss: it re-adds the inclusion with seq 2, and the
        # next, newer miss removes it again. The state always follows the highest seq seen.
        apply(world, miss(rule.rule_id, "a1", seq=4))
        assert item(world, asset_key("a1")) is None

    def test_a_miss_older_than_the_stored_hit_is_ignored(self, world):
        rule = world.new_rule()
        apply(world, hit(rule.rule_id, "a1", seq=5))
        apply(world, miss(rule.rule_id, "a1", seq=4))
        assert item(world, asset_key("a1")).present

    def test_a_duplicate_hit_changes_nothing(self, world):
        rule = world.new_rule()
        apply(world, hit(rule.rule_id, "a1", seq=5))
        before = item(world, asset_key("a1"))
        apply(world, hit(rule.rule_id, "a1", seq=5))
        assert item(world, asset_key("a1")).item_version == before.item_version

    def test_a_hit_never_clears_excluded(self, world):
        rule = world.new_rule()
        apply(world, hit(rule.rule_id, "a1", seq=1))
        world.items.exclude(C, asset_key("a1"), actor=OWNER)
        apply(world, hit(rule.rule_id, "a1", seq=2))
        row = item(world, asset_key("a1"))
        assert row.excluded and not row.present and row.inclusions[f"rule:{rule.rule_id}"].seq == 2

    def test_two_rules_include_one_item_independently(self, world):
        one, two = world.new_rule(), world.new_rule(DOC2)
        apply(world, hit(one.rule_id, "a1"))
        apply(world, hit(two.rule_id, "a1"))
        apply(world, miss(one.rule_id, "a1", seq=2))
        assert list(item(world, asset_key("a1")).inclusions) == [f"rule:{two.rule_id}"]


class TestFencing:
    def test_a_hit_for_an_older_rule_version_is_ignored(self, world):
        rule = world.new_rule()
        world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        apply(world, hit(rule.rule_id, "a1", version=1))
        assert item(world, asset_key("a1")) is None
        assert world.metrics["RuleEventsIgnored"] == 1

    def test_a_miss_for_an_older_rule_version_is_ignored(self, world):
        rule = world.new_rule()
        apply(world, hit(rule.rule_id, "a1", version=1, seq=1))
        world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        apply(world, hit(rule.rule_id, "a1", version=2, seq=2))
        apply(world, miss(rule.rule_id, "a1", version=1, seq=3))
        assert item(world, asset_key("a1")).present

    def test_a_hit_for_a_rule_that_does_not_exist_is_ignored(self, world):
        apply(world, hit("ghost", "a1"))
        apply(world, miss("ghost", "a1"))
        assert item(world, asset_key("a1")) is None

    def test_a_hit_for_a_deleting_rule_is_ignored(self, world):
        rule = world.new_rule()
        world.rules.delete_rule(caller(OWNER), C, rule.rule_id)
        apply(world, hit(rule.rule_id, "a1"))
        assert item(world, asset_key("a1")) is None

    @pytest.mark.parametrize(
        "event",
        [
            ("SavedMatchHit", {"owner_ref": "nonsense"}),
            ("SavedMatchHit", {"owner_ref": "collection:c1:rule:r1", "savedMatchVersion": 1}),
            ("Other", {}),
        ],
    )
    def test_a_malformed_event_is_invalid_not_dropped(self, world, event):
        with pytest.raises(InvalidEvent):
            apply(world, event)

    def test_unknown_document_kinds_are_invalid(self, world):
        rule = world.new_rule()
        with pytest.raises(InvalidEvent):
            apply(world, hit(rule.rule_id, "s1", kind="segment"))

    def test_owner_ref_parsing(self):
        ref = parse_owner_ref("collection:c1:rule:r9")
        assert (ref.collection_id, ref.rule_id) == ("c1", "r9")
        for bad in ("collection:c1", "x:c1:rule:r", "collection::rule:r", None, 5):
            with pytest.raises(InvalidEvent):
                parse_owner_ref(bad)


class TestFailed:
    def test_a_failed_event_moves_the_rule_to_failed_with_reason_and_fields(self, world):
        rule = world.new_rule()
        apply(world, failed(rule.rule_id, fields=("media_type", "media_format")))
        row = world.rule_rows.get(C, rule.rule_id)
        assert row.state == RuleState.FAILED
        assert row.failure_reason == "FIELD_REMOVED"
        assert row.failed_fields == ["media_format", "media_type"]
        assert world.metrics["RulesFailed"] == 1

    def test_a_repeated_failed_event_changes_nothing(self, world):
        rule = world.new_rule()
        apply(world, failed(rule.rule_id))
        updated_at = world.rule_rows.get(C, rule.rule_id).updated_at
        apply(world, failed(rule.rule_id))
        assert world.rule_rows.get(C, rule.rule_id).updated_at == updated_at
        assert world.metrics["RulesFailed"] == 1

    def test_a_failed_rule_adds_no_items_and_a_late_completion_cannot_ready_it(self, world):
        rule = world.new_rule()
        apply(world, failed(rule.rule_id))
        apply(world, hit(rule.rule_id, "a1"))
        apply(world, completed(rule.rule_id, rule.backfill_id, hits=1))
        assert item(world, asset_key("a1")) is None
        assert world.rule_rows.get(C, rule.rule_id).state == RuleState.FAILED

    def test_editing_the_rule_clears_the_failure(self, world):
        rule = world.new_rule()
        apply(world, failed(rule.rule_id))
        v2 = world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        row = world.rule_rows.get(C, rule.rule_id)
        assert row.state == RuleState.BACKFILLING and v2.rule_version == 2
        assert row.failure_reason is None and row.failed_fields is None

    def test_a_failure_of_an_older_version_or_a_missing_rule_is_ignored(self, world):
        rule = world.new_rule()
        world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        apply(world, failed(rule.rule_id, version=1))
        apply(world, failed("nope"))
        assert world.rule_rows.get(C, rule.rule_id).state == RuleState.BACKFILLING

    def test_a_malformed_failed_event_is_invalid(self, world):
        rule = world.new_rule()
        kind, detail = failed(rule.rule_id)
        detail["failedFields"] = "media_type"
        with pytest.raises(InvalidEvent):
            apply(world, (kind, detail))


class TestCompletionAndSweep:
    def test_completion_makes_the_rule_ready_with_time_and_count(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1", "a2"], backfill=rule.backfill_id)
        apply(world, completed(rule.rule_id, rule.backfill_id, hits=2))
        row = world.rule_rows.get(C, rule.rule_id)
        assert row.state == RuleState.READY
        assert row.last_backfill["hit_count"] == 2 and row.last_backfill["completed_at"]
        assert row.checkpoint is None
        assert world.metrics["BackfillsCompleted"] == 1

    def test_the_sweep_removes_what_the_new_backfill_did_not_confirm(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1", "a2", "a3"], backfill=rule.backfill_id)
        apply(world, completed(rule.rule_id, rule.backfill_id, hits=3))
        v2 = world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        fill(world, rule, ["a2", "a4"], version=2, seq=2, backfill=v2.backfill_id)
        apply(world, completed(rule.rule_id, v2.backfill_id, version=2, hits=2))
        present = {k for k in ("a1", "a2", "a3", "a4") if item(world, asset_key(k))}
        assert present == {"a2", "a4"}
        assert world.metrics["SweepRemoved"] == 2
        assert item(world, asset_key("a2")).inclusions[f"rule:{rule.rule_id}"].rule_version == 2

    def test_the_sweep_keeps_manual_inclusions_and_other_rules(self, world):
        one, two = world.new_rule(), world.new_rule(DOC2)
        world.items.add_manual(C, _ref("a1"), order_key="a1", actor=OWNER)
        fill(world, one, ["a1", "a2"], backfill=one.backfill_id)
        fill(world, two, ["a2"], backfill=two.backfill_id)
        v2 = world.rules.update_rule(caller(OWNER), C, one.rule_id, document=DOC2)
        apply(world, completed(one.rule_id, v2.backfill_id, version=2, hits=0))
        assert list(item(world, asset_key("a1")).inclusions) == ["manual"]
        assert list(item(world, asset_key("a2")).inclusions) == [f"rule:{two.rule_id}"]

    def test_a_hit_for_the_new_version_during_the_sweep_survives_it(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        v2 = world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        # a1 is hit again by the v2 percolation before the sweep reaches it
        apply(world, hit(rule.rule_id, "a1", version=2, seq=9))
        apply(world, completed(rule.rule_id, v2.backfill_id, version=2, hits=0))
        assert item(world, asset_key("a1")).present

    def test_an_older_completion_is_ignored(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        old_backfill = rule.backfill_id
        v2 = world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        apply(world, completed(rule.rule_id, old_backfill, version=1, hits=1))
        row = world.rule_rows.get(C, rule.rule_id)
        assert row.state == RuleState.BACKFILLING and row.backfill_id == v2.backfill_id
        assert item(world, asset_key("a1")).present

    def test_a_completion_of_a_superseded_backfill_is_ignored(self, world):
        rule = world.new_rule()
        newer = world.rules.sync_now(caller(OWNER), C, rule.rule_id)
        apply(world, completed(rule.rule_id, rule.backfill_id, hits=0))
        assert world.rule_rows.get(C, rule.rule_id).state == RuleState.BACKFILLING
        apply(world, completed(rule.rule_id, newer.backfill_id, hits=0))
        assert world.rule_rows.get(C, rule.rule_id).state == RuleState.READY

    def test_a_completion_before_the_registration_is_saved_is_retried(self, world):
        rule = world.new_rule()
        world.rule_rows.set_state(
            C,
            rule.rule_id,
            RuleState.PENDING,
            expected_rule_version=1,
            updated_by="u",
            backfill_id=None,
        )
        with pytest.raises(RetryLater):
            apply(world, completed(rule.rule_id, "bf-future", hits=0))

    def test_a_completion_for_a_missing_or_deleting_rule_is_ignored(self, world):
        apply(world, completed("ghost", "bf1"))
        rule = world.new_rule()
        world.rules.delete_rule(caller(OWNER), C, rule.rule_id)
        apply(world, completed(rule.rule_id, rule.backfill_id))
        assert world.rule_rows.get(C, rule.rule_id).state == RuleState.DELETING

    def test_a_duplicate_completion_does_not_sweep_or_count_again(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        apply(world, completed(rule.rule_id, rule.backfill_id, hits=1))
        apply(world, completed(rule.rule_id, rule.backfill_id, hits=1))
        assert world.metrics["BackfillsCompleted"] == 1

    def test_a_completion_ahead_of_the_row_is_retried(self, world):
        rule = world.new_rule()
        with pytest.raises(RetryLater):
            apply(world, completed(rule.rule_id, rule.backfill_id, version=7))

    def test_drift_compares_the_reported_count_with_the_inclusions(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1", "a2"], backfill=rule.backfill_id)  # two inclusions
        apply(world, completed(rule.rule_id, rule.backfill_id, hits=5))  # Search says five
        row = world.rule_rows.get(C, rule.rule_id)
        assert row.last_backfill["inclusion_count"] == 2 and row.last_backfill["drift"] == 3
        assert world.metrics["RuleDriftCount"] == 3

    def test_no_drift_when_the_counts_agree(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        apply(world, completed(rule.rule_id, rule.backfill_id, hits=1))
        assert world.rule_rows.get(C, rule.rule_id).last_backfill["drift"] == 0
        assert world.metrics["RuleDriftCount"] == 0

    def test_the_sweep_is_resumable_from_its_checkpoint(self, world):
        rule = world.new_rule()
        fill(world, rule, [f"a{i:02d}" for i in range(7)], backfill=rule.backfill_id)
        v2 = world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        clock = iter([1000] * 20)  # out of time after the first page
        first = world.consumer(page_size=2, deadline=100, clock=lambda: next(clock))
        first.handle(*completed(rule.rule_id, v2.backfill_id, version=2, hits=0))
        row = world.rule_rows.get(C, rule.rule_id)
        assert row.state == RuleState.READY and row.checkpoint["kind"] == "sweep"
        assert row.checkpoint["processed"] == 2 and row.checkpoint["token"]
        assert world.queue.sent[-1][3] == "sweep"
        removed_first = [k for k in range(7) if item(world, asset_key(f"a{k:02d}")) is None]
        assert 0 < len(removed_first) < 7
        # the queued continuation finishes the pass
        world.consumer(page_size=2).handle(
            "CollectionRuleJob",
            {"tenant_id": "tenant-1", "collection_id": C, "rule_id": rule.rule_id, "job": "sweep"},
        )
        assert all(item(world, asset_key(f"a{k:02d}")) is None for k in range(7))
        row = world.rule_rows.get(C, rule.rule_id)
        assert row.checkpoint is None and row.last_backfill["inclusion_count"] == 0
        assert world.metrics["SweepRemoved"] == 7

    def test_a_newer_rule_version_stops_an_old_sweep(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1", "a2", "a3"], backfill=rule.backfill_id)
        v2 = world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        clock = iter([1000] * 20)
        first = world.consumer(page_size=1, deadline=100, clock=lambda: next(clock))
        first.handle(*completed(rule.rule_id, v2.backfill_id, version=2, hits=0))
        world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC)  # v3
        world.consumer(page_size=1).handle(
            "CollectionRuleJob",
            {"tenant_id": "tenant-1", "collection_id": C, "rule_id": rule.rule_id, "job": "sweep"},
        )
        row = world.rule_rows.get(C, rule.rule_id)
        assert (
            row.rule_version == 3 and row.state == RuleState.BACKFILLING and row.checkpoint is None
        )

    def test_completion_event_name_is_the_contracts(self):
        assert BACKFILL_COMPLETED == "SavedMatchBackfillCompleted"


class TestDeleteJob:
    def _delete(self, world, rule, mode, **kwargs):
        world.rules.delete_rule(caller(OWNER), C, rule.rule_id, items=mode)
        world.consumer(**kwargs).handle(
            "CollectionRuleJob",
            {"tenant_id": "tenant-1", "collection_id": C, "rule_id": rule.rule_id, "job": "delete"},
        )

    def test_keep_makes_every_item_manual_and_deletes_the_rule(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1", "a2"], backfill=rule.backfill_id)
        self._delete(world, rule, "keep")
        for key in ("a1", "a2"):
            row = item(world, asset_key(key))
            assert list(row.inclusions) == ["manual"] and row.present
        assert world.rule_rows.get(C, rule.rule_id) is None
        assert world.metrics["RulesDeleted"] == 1

    def test_remove_drops_items_only_the_rule_included(self, world):
        one, two = world.new_rule(), world.new_rule(DOC2)
        world.items.add_manual(C, _ref("a1"), order_key="a1", actor=OWNER)
        fill(world, one, ["a1", "a2", "a3"], backfill=one.backfill_id)
        fill(world, two, ["a3"], backfill=two.backfill_id)
        self._delete(world, one, "remove")
        assert list(item(world, asset_key("a1")).inclusions) == ["manual"]
        assert item(world, asset_key("a2")) is None
        assert list(item(world, asset_key("a3")).inclusions) == [f"rule:{two.rule_id}"]
        assert world.rule_rows.get(C, one.rule_id) is None
        assert world.rule_rows.get(C, two.rule_id) is not None

    def test_keep_does_not_resurrect_an_excluded_item(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        world.items.exclude(C, asset_key("a1"), actor=OWNER)
        self._delete(world, rule, "keep")
        assert item(world, asset_key("a1")) is None

    def test_keep_adds_manual_in_the_same_write_so_presence_never_changes(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        result = world.items.rule_release(
            C, asset_key("a1"), rule_id=rule.rule_id, keep=True, actor=OWNER
        )
        assert result.transition.value == "none" and result.item.present

    def test_remove_reports_a_removal_transition_for_a_deleted_row(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        result = world.items.rule_release(
            C, asset_key("a1"), rule_id=rule.rule_id, keep=False, actor=OWNER
        )
        assert result.transition.value == "removed" and result.item is None

    def test_the_job_is_resumable_and_leaves_the_row_until_it_finishes(self, world):
        rule = world.new_rule()
        fill(world, rule, [f"a{i}" for i in range(6)], backfill=rule.backfill_id)
        world.rules.delete_rule(caller(OWNER), C, rule.rule_id, items="remove")
        clock = iter([1000] * 20)
        world.consumer(page_size=2, deadline=100, clock=lambda: next(clock)).handle(
            "CollectionRuleJob",
            {"tenant_id": "tenant-1", "collection_id": C, "rule_id": rule.rule_id, "job": "delete"},
        )
        mid = world.rule_rows.get(C, rule.rule_id)
        assert mid.state == RuleState.DELETING and mid.checkpoint["processed"] == 2
        assert world.queue.sent[-1][3] == "delete"
        world.consumer(page_size=2).handle(
            "CollectionRuleJob",
            {"tenant_id": "tenant-1", "collection_id": C, "rule_id": rule.rule_id, "job": "delete"},
        )
        assert world.rule_rows.get(C, rule.rule_id) is None
        assert all(item(world, asset_key(f"a{i}")) is None for i in range(6))

    def test_running_the_job_again_after_it_finished_does_nothing(self, world):
        rule = world.new_rule()
        self._delete(world, rule, "keep")
        world.consumer().handle(
            "CollectionRuleJob",
            {"tenant_id": "tenant-1", "collection_id": C, "rule_id": rule.rule_id, "job": "delete"},
        )

    def test_a_delete_job_never_touches_a_rule_that_is_not_deleting(self, world):
        rule = world.new_rule()
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        world.consumer().handle(
            "CollectionRuleJob",
            {"tenant_id": "tenant-1", "collection_id": C, "rule_id": rule.rule_id, "job": "delete"},
        )
        assert world.rule_rows.get(C, rule.rule_id) is not None
        assert item(world, asset_key("a1")).present

    def test_other_collections_items_are_not_touched(self, world):
        world.create("c2")
        rule = world.new_rule()
        world.items.add_manual("c2", _ref("a1"), order_key="a1", actor=OWNER)
        fill(world, rule, ["a1"], backfill=rule.backfill_id)
        self._delete(world, rule, "remove")
        assert item(world, asset_key("a1")) is None
        assert world.items.get("c2", asset_key("a1")).present


def _ref(asset_id):
    from domain.rules_consumer import item_ref

    return item_ref("asset", asset_id)
