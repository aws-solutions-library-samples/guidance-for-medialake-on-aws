"""Item repository under moto: the transition table as real conditional writes, and races."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from domain import keys
from domain.errors import ItemWriteConflictError
from domain.models import MANUAL_INCLUSION, ItemKind, ItemRef, Transition, rule_inclusion_id
from infra import item_repository
from infra.item_repository import ItemRepository

from .support import TABLE_NAME, TENANT

C = "c1"
R1 = rule_inclusion_id("r1")
R2 = rule_inclusion_id("r2")


def ref(asset_id="a1") -> ItemRef:
    return ItemRef(
        kind=ItemKind.ASSET, ref_key=f"ASSET#{asset_id}", ref={"kind": "asset", "assetId": asset_id}
    )


def segment(asset_id="a1", start=0, end=5) -> ItemRef:
    return ItemRef(
        kind=ItemKind.ASSET_SEGMENT,
        ref_key=f"ASEG#{asset_id}#T#{start:016d}#{end:016d}",
        ref={"kind": "asset_segment", "assetId": asset_id},
    )


def entity(entity_id="e1") -> ItemRef:
    return ItemRef(
        kind=ItemKind.ENTITY,
        ref_key=f"ENTITY#{entity_id}",
        ref={"kind": "entity", "entityId": entity_id},
    )


@pytest.fixture
def repo(dynamodb, clock):
    return ItemRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


def add(repo, r=None, collection=C, order_key="a0"):
    return repo.add_manual(collection, r or ref(), order_key=order_key, actor="u1")


def hit(repo, r=None, *, rule="r1", version=1, seq=10, collection=C):
    return repo.rule_hit(
        collection,
        r or ref(),
        rule_id=rule,
        rule_version=version,
        seq=seq,
        order_key="a0",
        actor="sys",
    )


def miss(repo, key="ASSET#a1", *, rule="r1", seq=10, collection=C):
    return repo.rule_miss(collection, key, rule_id=rule, seq=seq, actor="sys")


class TestAddManual:
    def test_creates_the_row_with_tenant_keys(self, repo, dynamodb):
        result = add(repo)
        assert (result.transition, result.item_version, result.changed) == (
            Transition.ADDED,
            1,
            True,
        )
        raw = dynamodb.Table(TABLE_NAME).get_item(
            Key={"PK": f"TENANT#{TENANT}#COLLECTION#c1", "SK": "ITEM#ASSET#a1"}
        )["Item"]
        assert raw["refLookupKey"] == f"TENANT#{TENANT}#REF#ASSET#a1"
        assert raw["collectionKey"] == "c1#ASSET#a1"
        item = repo.get(C, "ASSET#a1")
        assert set(item.inclusions) == {MANUAL_INCLUSION}
        assert (item.order_key, item.excluded, item.item_version, item.created_by) == (
            "a0",
            False,
            1,
            "u1",
        )
        assert item.ref == {"kind": "asset", "assetId": "a1"}

    def test_second_add_is_a_no_op_and_writes_nothing(self, repo):
        add(repo)
        again = add(repo, order_key="zz")
        assert (again.transition, again.item_version, again.changed) == (Transition.NONE, 1, False)
        assert repo.get(C, "ASSET#a1").order_key == "a0"

    def test_adding_to_a_rule_item_adds_manual_silently(self, repo):
        hit(repo)
        result = add(repo)
        assert (result.transition, result.item_version) == (Transition.NONE, 2)
        assert set(repo.get(C, "ASSET#a1").inclusions) == {R1, MANUAL_INCLUSION}

    def test_adding_an_excluded_item_brings_it_back(self, repo):
        hit(repo)
        repo.remove_manual(C, "ASSET#a1", actor="u")
        assert repo.get(C, "ASSET#a1").excluded is True
        result = add(repo)
        assert result.transition is Transition.ADDED
        item = repo.get(C, "ASSET#a1")
        assert item.excluded is False and item.present

    def test_collections_hold_separate_rows(self, repo):
        add(repo, collection="c1")
        assert repo.get("c2", "ASSET#a1") is None

    def test_other_tenants_do_not_see_the_row(self, repo, dynamodb, clock):
        add(repo)
        other = ItemRepository(TABLE_NAME, "tenant-2", dynamodb=dynamodb, clock=clock)
        assert other.get(C, "ASSET#a1") is None
        assert other.list_by_ref("ASSET#a1").items == []


class TestRemoveManual:
    def test_manual_only_deletes_the_row(self, repo):
        add(repo)
        result = repo.remove_manual(C, "ASSET#a1", actor="u")
        assert (result.transition, result.item_version, result.item) == (
            Transition.REMOVED,
            2,
            None,
        )
        assert repo.get(C, "ASSET#a1") is None

    def test_with_a_rule_inclusion_keeps_the_row_excluded(self, repo):
        hit(repo)
        add(repo)
        result = repo.remove_manual(C, "ASSET#a1", actor="u")
        assert result.transition is Transition.REMOVED
        item = repo.get(C, "ASSET#a1")
        assert item.excluded and set(item.inclusions) == {R1} and not item.present

    def test_removing_a_missing_item_is_a_no_op(self, repo):
        result = repo.remove_manual(C, "ASSET#nope", actor="u")
        assert (result.transition, result.changed) == (Transition.NONE, False)

    def test_exclude_is_the_same_write(self, repo):
        hit(repo)
        result = repo.exclude(C, "ASSET#a1", actor="u")
        assert result.transition is Transition.REMOVED
        assert repo.get(C, "ASSET#a1").excluded is True

    def test_removing_twice_reports_one_removal(self, repo):
        add(repo)
        first = repo.remove_manual(C, "ASSET#a1", actor="u")
        second = repo.remove_manual(C, "ASSET#a1", actor="u")
        assert (first.transition, second.transition) == (Transition.REMOVED, Transition.NONE)


class TestRuleHitAndMiss:
    def test_hit_creates_the_row(self, repo):
        result = hit(repo)
        assert (result.transition, result.item_version) == (Transition.ADDED, 1)
        inclusion = repo.get(C, "ASSET#a1").inclusions[R1]
        assert (inclusion.rule_version, inclusion.seq) == (1, 10)

    def test_newer_seq_wins_older_loses(self, repo):
        hit(repo, seq=10)
        newer = hit(repo, seq=12)
        older = hit(repo, seq=11)
        assert newer.changed and not older.changed
        assert repo.get(C, "ASSET#a1").inclusions[R1].seq == 12

    def test_duplicate_delivery_is_harmless(self, repo):
        hit(repo)
        duplicate = hit(repo)
        assert (duplicate.transition, duplicate.changed, duplicate.item_version) == (
            Transition.NONE,
            False,
            1,
        )

    def test_a_hit_never_clears_excluded(self, repo):
        hit(repo)
        repo.exclude(C, "ASSET#a1", actor="u")
        result = hit(repo, seq=50)
        assert result.transition is Transition.NONE
        assert repo.get(C, "ASSET#a1").excluded is True

    def test_miss_deletes_when_nothing_remains(self, repo):
        hit(repo)
        result = miss(repo)
        assert (result.transition, result.item_version) == (Transition.REMOVED, 2)
        assert repo.get(C, "ASSET#a1") is None

    def test_miss_keeps_a_row_another_rule_includes(self, repo):
        hit(repo)
        hit(repo, rule="r2")
        result = miss(repo)
        assert result.transition is Transition.NONE
        assert set(repo.get(C, "ASSET#a1").inclusions) == {R2}

    def test_miss_keeps_a_manual_row(self, repo):
        add(repo)
        hit(repo)
        assert miss(repo).transition is Transition.NONE
        assert repo.get(C, "ASSET#a1").present

    def test_a_stale_miss_is_ignored(self, repo):
        hit(repo, seq=20)
        result = miss(repo, seq=19)
        assert (result.transition, result.changed) == (Transition.NONE, False)
        assert repo.get(C, "ASSET#a1").present

    def test_miss_then_late_older_hit_order_is_the_documented_limit(self, repo):
        # No tombstone is kept: a hit older than a miss that already removed the row recreates it.
        hit(repo, seq=5)
        miss(repo, seq=6)
        assert repo.get(C, "ASSET#a1") is None

    def test_miss_on_excluded_item_with_no_other_rule_deletes_silently(self, repo):
        hit(repo)
        repo.exclude(C, "ASSET#a1", actor="u")
        result = miss(repo)
        assert result.transition is Transition.NONE
        assert repo.get(C, "ASSET#a1") is None

    def test_sweep_drops_only_old_rule_versions(self, repo):
        hit(repo, version=1)
        hit(repo, r=ref("a2"), version=2)
        old = repo.rule_sweep(C, "ASSET#a1", rule_id="r1", below_rule_version=2, actor="sys")
        kept = repo.rule_sweep(C, "ASSET#a2", rule_id="r1", below_rule_version=2, actor="sys")
        assert (old.transition, kept.changed) == (Transition.REMOVED, False)
        assert repo.get(C, "ASSET#a1") is None and repo.get(C, "ASSET#a2") is not None

    def test_a_later_hit_with_a_newer_rule_version_protects_the_row_from_the_sweep(self, repo):
        hit(repo, version=1, seq=10)
        hit(repo, version=2, seq=5)  # backfill hit for the new version, older document seq
        swept = repo.rule_sweep(C, "ASSET#a1", rule_id="r1", below_rule_version=2, actor="sys")
        assert swept.changed is False
        assert repo.get(C, "ASSET#a1").inclusions[R1].seq == 10


class TestRestore:
    def test_restore_brings_back_a_rule_item(self, repo):
        hit(repo)
        repo.exclude(C, "ASSET#a1", actor="u")
        result = repo.restore(C, "ASSET#a1", actor="u")
        assert result.transition is Transition.ADDED
        assert repo.get(C, "ASSET#a1").present

    def test_restore_when_not_excluded_is_a_no_op(self, repo):
        add(repo)
        assert repo.restore(C, "ASSET#a1", actor="u").changed is False

    def test_restore_of_a_missing_row(self, repo):
        assert repo.restore(C, "ASSET#nope", actor="u").changed is False


class TestPurgeAndOrder:
    def test_purge_removes_whatever_the_row_holds(self, repo):
        add(repo)
        hit(repo)
        result = repo.purge(C, "ASSET#a1")
        assert result.transition is Transition.REMOVED
        assert repo.get(C, "ASSET#a1") is None
        assert repo.purge(C, "ASSET#a1").changed is False

    def test_set_order_key_bumps_the_version_only(self, repo):
        add(repo)
        assert repo.set_order_key(C, "ASSET#a1", "a5", actor="u") == 2
        item = repo.get(C, "ASSET#a1")
        assert (item.order_key, item.item_version, item.present) == ("a5", 2, True)

    def test_set_order_key_on_a_missing_row_creates_nothing(self, repo):
        assert repo.set_order_key(C, "ASSET#nope", "a5", actor="u") is None
        assert repo.get(C, "ASSET#nope") is None


class TestRaces:
    def _race_once(self, repo, monkeypatch, competing):
        """Run ``competing`` between the repository's read and its write, once."""
        real_get = repo.get
        state = {"done": False}

        def get_then_race(collection_id, ref_key):
            found = real_get(collection_id, ref_key)
            if not state["done"]:
                state["done"] = True
                competing()
            return found

        monkeypatch.setattr(repo, "get", get_then_race)

    def test_concurrent_creates_of_one_row_both_land(self, repo, monkeypatch):
        self._race_once(repo, monkeypatch, lambda: hit(repo, rule="r2"))
        result = add(repo)
        assert result.transition is Transition.NONE  # the row was already present when retried
        item = repo.get(C, "ASSET#a1")
        assert set(item.inclusions) == {MANUAL_INCLUSION, R2}
        assert item.item_version == 2

    def test_remove_decided_on_a_stale_read_is_decided_again(self, repo, monkeypatch):
        add(repo)
        # While the remove reads "manual only", a rule hit lands. The remove must then
        # keep the row (excluded) instead of deleting a row the rule still includes.
        self._race_once(repo, monkeypatch, lambda: hit(repo))
        result = repo.remove_manual(C, "ASSET#a1", actor="u")
        assert result.transition is Transition.REMOVED
        item = repo.get(C, "ASSET#a1")
        assert item is not None and item.excluded and set(item.inclusions) == {R1}

    def test_miss_racing_a_manual_add_keeps_the_row(self, repo, monkeypatch):
        hit(repo)
        self._race_once(repo, monkeypatch, lambda: add(repo))
        result = miss(repo)
        assert result.transition is Transition.NONE
        item = repo.get(C, "ASSET#a1")
        assert set(item.inclusions) == {MANUAL_INCLUSION} and item.present

    def test_stale_hit_cannot_overwrite_a_newer_one_written_in_between(self, repo, monkeypatch):
        hit(repo, seq=1)
        self._race_once(repo, monkeypatch, lambda: hit(repo, seq=30))
        hit(repo, seq=20)
        assert repo.get(C, "ASSET#a1").inclusions[R1].seq == 30

    def test_delete_racing_a_change_is_retried_not_applied_blindly(self, repo, monkeypatch):
        add(repo)
        self._race_once(repo, monkeypatch, lambda: hit(repo))
        repo.purge(C, "ASSET#a1")
        assert repo.get(C, "ASSET#a1") is None

    def test_retries_run_out_with_a_typed_error(self, repo, dynamodb, clock, monkeypatch):
        add(repo)
        rival = ItemRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        real_get = repo.get
        reads = {"n": 0}

        def always_stale(collection_id, ref_key):
            found = real_get(collection_id, ref_key)
            reads["n"] += 1
            hit(rival, rule=f"x{reads['n']}")  # the row changes after every read
            return found

        monkeypatch.setattr(repo, "get", always_stale)
        monkeypatch.setattr(item_repository, "MAX_WRITE_ATTEMPTS", 3)
        with pytest.raises(ItemWriteConflictError):
            repo.remove_manual(C, "ASSET#a1", actor="u")
        assert reads["n"] == 3

    def test_many_rules_hitting_one_item_at_once_lose_no_inclusion(self, repo):
        rules = [f"r{i}" for i in range(10)]
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda r: hit(repo, rule=r), rules))
        item = repo.get(C, "ASSET#a1")
        assert set(item.inclusions) == {rule_inclusion_id(r) for r in rules}
        assert item.item_version == 10
        assert sum(r.transition is Transition.ADDED for r in results) == 1

    def test_concurrent_add_and_remove_ends_in_a_consistent_state(self, repo):
        hit(repo)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(add, repo)
            b = pool.submit(repo.remove_manual, C, "ASSET#a1", actor="u")
            a.result(), b.result()
        item = repo.get(C, "ASSET#a1")
        assert item is not None
        assert item.present == (MANUAL_INCLUSION in item.inclusions)

    def test_only_one_of_many_concurrent_manual_adds_reports_added(self, repo):
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: add(repo), range(6)))
        assert sum(r.transition is Transition.ADDED for r in results) == 1
        assert repo.get(C, "ASSET#a1").item_version == 1


class TestListing:
    def test_by_ref_finds_every_collection_holding_the_asset_and_its_segments(self, repo):
        add(repo, ref(), collection="c1")
        add(repo, ref(), collection="c2")
        add(repo, segment(), collection="c3")
        add(repo, ref("other"), collection="c4")
        add(repo, entity(), collection="c5")
        found = {(h.collection_id, h.ref_key) for h in repo.list_by_ref("ASSET#a1").items}
        assert found == {("c1", "ASSET#a1"), ("c2", "ASSET#a1"), ("c3", segment().ref_key)}

    def test_by_ref_exact_returns_only_that_key(self, repo):
        add(repo, ref(), collection="c1")
        add(repo, segment(), collection="c3")
        found = repo.list_by_ref(segment().ref_key, exact=True).items
        assert [(h.collection_id, h.ref_key) for h in found] == [("c3", segment().ref_key)]

    def test_by_ref_for_a_segment_key_reaches_the_owning_assets_partition(self, repo):
        add(repo, ref(), collection="c1")
        assert [h.collection_id for h in repo.list_by_ref(segment().ref_key).items] == ["c1"]

    def test_by_ref_entities(self, repo):
        add(repo, entity(), collection="c1")
        assert [h.ref_key for h in repo.list_by_ref("ENTITY#e1").items] == ["ENTITY#e1"]

    def test_by_ref_pages_through_every_collection(self, repo):
        for i in range(23):
            add(repo, collection=f"c{i:02d}")
        seen, token = [], None
        while True:
            page = repo.list_by_ref("ASSET#a1", limit=5, token=token)
            seen += [h.collection_id for h in page.items]
            token = page.next_token
            if token is None:
                break
        assert sorted(seen) == [f"c{i:02d}" for i in range(23)]

    def test_exact_filter_still_resumes_when_most_rows_are_rejected(self, repo):
        for i in range(12):
            add(repo, segment(start=i, end=i + 1), collection="c1")
        add(repo, ref(), collection="c9")
        seen, token = [], None
        while True:
            page = repo.list_by_ref("ASSET#a1", exact=True, limit=2, token=token)
            seen += [h.collection_id for h in page.items]
            token = page.next_token
            if token is None:
                break
        assert seen == ["c9"]

    def test_removed_rows_leave_the_index(self, repo):
        add(repo)
        repo.remove_manual(C, "ASSET#a1", actor="u")
        assert repo.list_by_ref("ASSET#a1").items == []

    def test_list_items_pages_a_collection_and_ignores_other_row_types(self, repo, dynamodb):
        for i in range(17):
            add(repo, ref(f"a{i:02d}"))
        dynamodb.Table(TABLE_NAME).put_item(
            Item={"PK": keys.collection_pk(TENANT, C), "SK": "RULE#r1", "rule_id": "r1"}
        )
        add(repo, ref("z"), collection="c2")
        seen, token = [], None
        while True:
            page = repo.list(C, limit=6, token=token)
            seen += [i.ref_key for i in page.items]
            token = page.next_token
            if token is None:
                break
        assert seen == sorted(f"ASSET#a{i:02d}" for i in range(17))
