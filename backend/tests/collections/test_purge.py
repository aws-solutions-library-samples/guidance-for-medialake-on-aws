"""The purge of a deleted subtree under moto: what goes, in what order, and how it survives a
crash, a retry and a recovery that races it.

The table is real (moto). The index, Search, the Display bucket and the schedule are fakes that
record what the plan asked of them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from boto3.dynamodb.conditions import Key
from domain import keys
from domain.errors import CollectionStateError
from domain.models import (
    Collection,
    CollectionStatus,
    Grant,
    GranteeKind,
    GrantLevel,
    ItemKind,
    ItemRef,
    Rule,
)
from domain.purge import (
    BATCH_SIZE,
    PurgeOutcome,
    PurgePlan,
    rule_owner_ref,
)
from infra.aux_repositories import FavoriteRepository, RuleRepository
from infra.item_repository import ItemRepository
from infra.purge_store import PurgeRepository
from infra.repositories import CollectionRepository

from .items_support import make_collection
from .support import TABLE_NAME, TENANT

NOW = datetime(2026, 3, 1, tzinfo=UTC)
DELETED_AT = "2026-01-01T00:00:00.000000Z"
DUE = NOW  # 59 days after DELETED_AT
EARLY = datetime(2026, 1, 15, tzinfo=UTC)


#: The one row left after the tree of ``build_tree`` is purged: a favorite of another collection.
OUTSIDE_FAVORITE = [("TENANT#tenant-1#USER#u1", "FAVORITE#COLLECTION#other")]


# --- fakes ---


class FakeIndex:
    """The collections index. ``ids`` is what it knows; ``lag`` hides some collections."""

    def __init__(self) -> None:
        self.ids: list[str] = []
        self.calls = 0

    def descendant_ids(self, tenant_id, root_id, *, after, size):
        self.calls += 1
        rest = sorted(i for i in self.ids if after is None or i > after)
        return rest[:size]


class FakeSavedMatches:
    def __init__(self) -> None:
        self.removed: list[tuple[str, str]] = []
        self.fail_on: str | None = None

    def deregister(self, tenant_id, owner_ref):
        if owner_ref == self.fail_on:
            raise RuntimeError("search is down")
        self.removed.append((tenant_id, owner_ref))


class FakeCovers:
    """Records each release and what the table held at that moment."""

    def __init__(self, repo: CollectionRepository) -> None:
        self._repo = repo
        self.released: list[tuple[str, list[str], bool]] = []
        self.fail = False

    def reclaim(self, tenant_id, keys):
        if self.fail:
            raise RuntimeError("s3 is down")
        # Upload keys are ``tenant/<tenant>/collections/<id>/cover/<sha256>``.
        collection_id = keys[0].split("/")[3]
        self.released.append((collection_id, list(keys), self._repo.get(collection_id) is None))


class FakeSchedule:
    def __init__(self) -> None:
        self.cancelled: list[tuple[str, str]] = []

    def cancel(self, tenant_id, collection_id):
        self.cancelled.append((tenant_id, collection_id))


class SpyStore(PurgeRepository):
    """The real store, with hooks to crash or to interleave another writer."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.hard_deletes: list[str] = []
        self.stamped_rows: dict[str, str | None] = {}
        self.crash_after_hard_deletes: int | None = None
        self.before_claim = None

    def claim(self, collection_id, *, started_at):
        if self.before_claim:
            hook, self.before_claim = self.before_claim, None
            hook()
        return super().claim(collection_id, started_at=started_at)

    def hard_delete(self, collection_id, *, under_root=None):
        raw = self._table.get_item(Key=self._core_key(collection_id)).get("Item") or {}
        self.stamped_rows[collection_id] = raw.get("purge_root_id")
        if self.crash_after_hard_deletes is not None:
            if len(self.hard_deletes) >= self.crash_after_hard_deletes:
                raise RuntimeError("the worker died")
        removed = super().hard_delete(collection_id, under_root=under_root)
        self.hard_deletes.append(collection_id)
        return removed


class Env:
    """A tenant's table with a tree, and a purge plan over it."""

    def __init__(self, dynamodb, clock) -> None:
        self.dynamodb = dynamodb
        self.clock = clock
        self.repo = CollectionRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.items = ItemRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.rules = RuleRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.favorites = FavoriteRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.store = SpyStore(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
        self.index = FakeIndex()
        self.saved = FakeSavedMatches()
        self.covers = FakeCovers(self.repo)
        self.schedule = FakeSchedule()
        self.now = DUE
        self.has_time = lambda: True

    def plan(self) -> PurgePlan:
        return PurgePlan(
            self.store,
            self.index,
            self.saved,
            self.covers,
            self.schedule,
            now=lambda: self.now,
            timestamp=self.clock,
            has_time=lambda: self.has_time(),
        )

    def add(self, collection_id, parent=None, **extra) -> Collection:
        parent_row = self.repo.get(parent) if parent else None
        row = self.repo.create(make_collection(collection_id, parent=parent_row, **extra))
        self.index.ids.append(collection_id)
        return row

    def add_item(self, collection_id, asset_id):
        ref = ItemRef(kind=ItemKind.ASSET, ref_key=f"ASSET#{asset_id}", ref={"assetId": asset_id})
        self.items.add_manual(collection_id, ref, order_key="a0", actor="u")

    def _rule(self, collection_id, rule_id):
        return Rule(
            tenant_id=TENANT,
            collection_id=collection_id,
            rule_id=rule_id,
            document={"target": "asset"},
            created_by="u",
            updated_by="u",
        )

    def add_rule(self, collection_id, rule_id):
        self.rules.create(self._rule(collection_id, rule_id))

    def add_rule_row(self, collection_id, rule_id):
        """A rule row written past the per-collection limit, so a purge has more rules than one
        batch to page through (the repository refuses the 21st)."""
        rule = self._rule(collection_id, rule_id)
        self.dynamodb.Table(TABLE_NAME).put_item(
            Item={
                "PK": keys.collection_pk(TENANT, collection_id),
                "SK": keys.rule_sk(rule_id),
                **rule.model_dump(mode="json", exclude_none=True),
            }
        )

    def delete_root(self, collection_id, *, at=DELETED_AT):
        self.repo.soft_delete(collection_id, deleted_by="u")
        # Pin deleted_at so the due check is deterministic.
        self.repo._table.update_item(
            Key={"PK": keys.collection_pk(TENANT, collection_id), "SK": keys.CORE_SK},
            UpdateExpression="SET deleted_at = :d",
            ExpressionAttributeValues={":d": at},
        )

    def partition(self, collection_id) -> list[str]:
        """The sort keys left in a collection's partition."""
        table = self.dynamodb.Table(TABLE_NAME)
        rows = table.query(
            KeyConditionExpression=Key("PK").eq(keys.collection_pk(TENANT, collection_id)),
            ConsistentRead=True,
        )["Items"]
        return sorted(r["SK"] for r in rows)

    def all_rows(self) -> list[tuple[str, str]]:
        table = self.dynamodb.Table(TABLE_NAME)
        return sorted((r["PK"], r["SK"]) for r in table.scan()["Items"])


@pytest.fixture
def env(dynamodb, clock):
    return Env(dynamodb, clock)


def build_tree(env: Env) -> None:
    """root -> a -> b, root -> c. Items, rules, grants, favorites and covers throughout."""
    env.add(
        "root",
        cover={"hero": {"source": "upload", "key": "tenant/tenant-1/collections/root/cover/h"}},
    )
    env.add(
        "a",
        "root",
        cover={"poster": {"source": "upload", "key": "tenant/tenant-1/collections/a/cover/p"}},
    )
    env.add("b", "a")
    env.add("c", "root")
    for collection_id in ("root", "a", "b", "c"):
        env.add_item(collection_id, f"{collection_id}-1")
        env.add_item(collection_id, f"{collection_id}-2")
    env.add_rule("a", "r1")
    env.add_rule("a", "r2")
    env.add_rule("root", "r3")
    env.repo.set_grant(
        "a",
        Grant(
            grantee_kind=GranteeKind.USER, grantee_id="u2", level=GrantLevel.VIEWER, granted_by="u"
        ),
        updated_by="u",
    )
    env.repo.set_grant(
        "b",
        Grant(
            grantee_kind=GranteeKind.TEAM, grantee_id="t1", level=GrantLevel.EDITOR, granted_by="u"
        ),
        updated_by="u",
    )
    env.favorites.add("u1", "a")
    env.favorites.add("u2", "a")
    env.favorites.add("u1", "b")
    env.favorites.add("u1", "other")  # a favorite of a collection outside the tree
    env.delete_root("root")


# --- what the run decides before it removes anything ---


class TestDecisions:
    def test_a_missing_root_is_a_replay(self, env):
        result = env.plan().run(TENANT, "ghost")
        assert result.outcome is PurgeOutcome.GONE
        assert env.schedule.cancelled == [(TENANT, "ghost")]

    def test_a_recovered_root_exits_and_releases_its_schedule(self, env):
        build_tree(env)
        env.repo.recover("root", recovered_by="u")
        before = env.all_rows()
        result = env.plan().run(TENANT, "root")
        assert result.outcome is PurgeOutcome.NOT_DELETED
        assert env.all_rows() == before
        assert env.schedule.cancelled == [(TENANT, "root")]

    def test_a_root_before_its_date_is_left_alone_and_unclaimed(self, env):
        build_tree(env)
        env.now = EARLY
        before = env.all_rows()
        assert env.plan().run(TENANT, "root").outcome is PurgeOutcome.NOT_DUE
        assert env.all_rows() == before
        assert env.repo.get("root").purge_started_at is None

    def test_a_schedule_that_fires_a_moment_early_is_due(self, env):
        build_tree(env)
        env.now = datetime(2026, 1, 31, 0, 0, 0, tzinfo=UTC) - timedelta(minutes=1)
        assert env.plan().run(TENANT, "root").outcome is PurgeOutcome.PURGED

    def test_an_active_root_that_was_never_deleted_is_not_touched(self, env):
        env.add("live")
        env.add_item("live", "x")
        before = env.all_rows()
        assert env.plan().run(TENANT, "live").outcome is PurgeOutcome.NOT_DELETED
        assert env.all_rows() == before


# --- the removal ---


class TestRemoval:
    def test_the_whole_subtree_goes_and_nothing_else(self, env):
        build_tree(env)
        env.add("keep")
        env.add_item("keep", "k-1")
        env.add_rule("keep", "rk")
        env.favorites.add("u1", "keep")
        result = env.plan().run(TENANT, "root")

        assert result.outcome is PurgeOutcome.PURGED
        assert result.collections == 4
        assert result.rules == 3
        assert result.favorites == 3
        for gone in ("root", "a", "b", "c"):
            assert env.repo.get(gone) is None
            assert env.partition(gone) == []
        # Grantee index rows and the favorites of the tree are gone; others stay.
        assert env.repo.list_by_grantee("u2").items == []
        assert env.repo.list_by_grantee("t1").items == []
        assert env.favorites.user_ids_for("a").items == []
        assert env.favorites.user_ids_for("b").items == []
        remaining = {sk for _, sk in env.all_rows()}
        assert keys.favorite_sk("other") in remaining
        assert keys.favorite_sk("keep") in remaining
        assert env.repo.get("keep") is not None
        assert env.partition("keep") == sorted(
            [keys.CORE_SK, keys.item_sk("ASSET#k-1"), keys.rule_sk("rk")]
        )

    def test_saved_matches_are_deregistered_with_the_rules_owner_refs(self, env):
        build_tree(env)
        env.plan().run(TENANT, "root")
        assert sorted(env.saved.removed) == sorted(
            (TENANT, rule_owner_ref(c, r)) for c, r in (("a", "r1"), ("a", "r2"), ("root", "r3"))
        )

    def test_the_root_goes_last(self, env):
        build_tree(env)
        env.plan().run(TENANT, "root")
        assert env.store.hard_deletes[-1] == "root"
        assert set(env.store.hard_deletes) == {"root", "a", "b", "c"}

    def test_descendants_are_stamped_with_their_root_before_they_are_removed(self, env):
        build_tree(env)
        env.plan().run(TENANT, "root")
        assert env.store.stamped_rows["a"] == "root"
        assert env.store.stamped_rows["b"] == "root"
        assert env.store.stamped_rows["c"] == "root"
        assert env.store.stamped_rows["root"] is None

    def test_covers_are_released_only_after_their_core_row_is_gone(self, env):
        build_tree(env)
        result = env.plan().run(TENANT, "root")
        released = {c: (cover, gone) for c, cover, gone in env.covers.released}
        assert set(released) == {"root", "a"}
        assert all(gone for _, gone in released.values())
        assert released["a"][0] == ["tenant/tenant-1/collections/a/cover/p"]
        assert result.covers == 2
        # Nothing is left of the purge's own rows.
        assert [p for p in env.partition("root") if p.startswith(keys.PURGE_SK_PREFIX)] == []

    def test_a_collection_with_more_than_a_batch_of_items_and_rules_is_emptied(self, env):
        env.add("root")
        for n in range(BATCH_SIZE + 30):
            env.add_item("root", f"x{n:04d}")
        for n in range(BATCH_SIZE + 5):
            env.add_rule_row("root", f"r{n:04d}")
        env.delete_root("root")
        result = env.plan().run(TENANT, "root")
        assert result.rows == BATCH_SIZE + 30
        assert result.rules == BATCH_SIZE + 5
        assert env.all_rows() == []

    def test_a_collection_with_more_than_a_transaction_of_grants_is_removed(self, env):
        env.add("root")
        for n in range(105):
            env.repo.set_grant(
                "root",
                Grant(
                    grantee_kind=GranteeKind.USER,
                    grantee_id=f"u{n:03d}",
                    level=GrantLevel.VIEWER,
                    granted_by="u",
                ),
                updated_by="u",
            )
        env.delete_root("root")
        env.plan().run(TENANT, "root")
        assert env.all_rows() == []

    def test_other_tenants_are_never_touched(self, env, dynamodb, clock):
        build_tree(env)
        other = CollectionRepository(TABLE_NAME, "tenant-2", dynamodb=dynamodb, clock=clock)
        row = make_collection("root").model_copy(update={"tenant_id": "tenant-2"})
        other.create(row)
        env.plan().run(TENANT, "root")
        assert other.get("root") is not None

    def test_the_schedule_is_released_when_the_purge_ends(self, env):
        build_tree(env)
        env.plan().run(TENANT, "root")
        assert env.schedule.cancelled == [(TENANT, "root")]

    def test_a_redelivered_message_after_the_purge_finds_nothing(self, env):
        build_tree(env)
        env.plan().run(TENANT, "root")
        again = env.plan().run(TENANT, "root")
        assert again.outcome is PurgeOutcome.GONE
        assert again.collections == 0


# --- discovery ---


class TestDiscovery:
    def test_a_collection_the_index_missed_is_found_by_the_by_parent_walk(self, env):
        build_tree(env)
        env.index.ids.remove("b")  # b is not indexed (lag, or a lost document)
        env.index.ids.remove("a")  # and neither is a, which is b's parent
        result = env.plan().run(TENANT, "root")
        assert env.repo.get("b") is None
        assert env.repo.get("a") is None
        assert result.unindexed == 2
        assert env.all_rows() == OUTSIDE_FAVORITE

    def test_when_the_index_is_complete_the_walk_finds_nothing(self, env):
        build_tree(env)
        assert env.plan().run(TENANT, "root").unindexed == 0

    def test_a_stale_index_entry_for_a_moved_collection_is_not_purged(self, env):
        build_tree(env)
        env.add("moved")  # lives outside the tree, but the stale index says it is below root
        result = env.plan().run(TENANT, "root")
        assert env.repo.get("moved") is not None
        assert result.collections == 4

    def test_the_index_is_paged(self, env):
        env.add("root")
        for n in range(BATCH_SIZE + 20):
            env.add(f"d{n:04d}", "root")
        env.delete_root("root")
        result = env.plan().run(TENANT, "root")
        assert result.collections == BATCH_SIZE + 21
        assert env.index.calls >= 3
        assert env.all_rows() == []


# --- crash, retry, out of time ---


class TestResume:
    def test_a_crash_mid_purge_resumes_and_finishes(self, env):
        build_tree(env)
        env.store.crash_after_hard_deletes = 2
        with pytest.raises(RuntimeError, match="died"):
            env.plan().run(TENANT, "root")
        # The root is still there, claimed, and part of the subtree is gone.
        assert env.repo.get("root").purge_started_at is not None
        assert len(env.store.hard_deletes) == 2

        env.store.crash_after_hard_deletes = None
        result = env.plan().run(TENANT, "root")
        assert result.outcome is PurgeOutcome.PURGED
        assert env.all_rows() == OUTSIDE_FAVORITE
        assert env.store.hard_deletes[-1] == "root"
        assert env.store.hard_deletes.count("root") == 1

    def test_a_resumed_run_keeps_the_first_start_time(self, env):
        build_tree(env)
        env.store.crash_after_hard_deletes = 1
        with pytest.raises(RuntimeError):
            env.plan().run(TENANT, "root")
        first = env.repo.get("root").purge_started_at
        env.store.crash_after_hard_deletes = 3
        with pytest.raises(RuntimeError):
            env.plan().run(TENANT, "root")
        assert env.repo.get("root").purge_started_at == first

    def test_a_resumed_run_ignores_the_date_once_claimed(self, env):
        build_tree(env)
        env.store.crash_after_hard_deletes = 1
        with pytest.raises(RuntimeError):
            env.plan().run(TENANT, "root")
        env.store.crash_after_hard_deletes = None
        env.now = EARLY  # a clock that disagrees must not strand a started purge
        assert env.plan().run(TENANT, "root").outcome is PurgeOutcome.PURGED

    def test_a_crash_after_the_core_row_went_does_not_lose_the_cover(self, env):
        build_tree(env)
        env.covers.fail = True
        with pytest.raises(RuntimeError, match="s3"):
            env.plan().run(TENANT, "root")
        # The cover of the collection whose row just went is in the progress rows.
        kept = env.store.kept_covers("root")
        assert len(kept) == 1
        (collection_id,) = kept
        assert env.repo.get(collection_id) is None

        env.covers.fail = False
        env.plan().run(TENANT, "root")
        released = {c for c, _, _ in env.covers.released}
        assert released == {"root", "a"}
        assert env.all_rows() == OUTSIDE_FAVORITE

    def test_a_cover_whose_core_row_is_still_there_is_not_released_early(self, env):
        build_tree(env)
        env.store.keep_cover("root", "a", {"poster": {"source": "upload", "key": "k"}})
        env.store.crash_after_hard_deletes = 0
        with pytest.raises(RuntimeError):
            env.plan().run(TENANT, "root")
        assert env.covers.released == []

    def test_a_failed_deregistration_keeps_the_rule_and_is_retried(self, env):
        build_tree(env)
        env.saved.fail_on = rule_owner_ref("a", "r1")
        with pytest.raises(RuntimeError, match="search"):
            env.plan().run(TENANT, "root")
        assert env.rules.get("a", "r1") is not None
        env.saved.fail_on = None
        env.plan().run(TENANT, "root")
        assert env.all_rows() == OUTSIDE_FAVORITE
        assert (TENANT, rule_owner_ref("a", "r1")) in env.saved.removed

    def test_running_out_of_time_stops_cleanly_and_the_next_run_finishes(self, env):
        build_tree(env)
        budget = {"left": 12}

        def has_time():
            budget["left"] -= 1
            return budget["left"] > 0

        env.has_time = has_time
        first = env.plan().run(TENANT, "root")
        assert first.outcome is PurgeOutcome.INCOMPLETE
        assert env.repo.get("root") is not None
        assert env.schedule.cancelled == []

        env.has_time = lambda: True
        second = env.plan().run(TENANT, "root")
        assert second.outcome is PurgeOutcome.PURGED
        assert env.all_rows() == OUTSIDE_FAVORITE


# --- recover racing purge ---


class TestRecoverRacingPurge:
    def test_a_recovery_that_lands_before_the_claim_wins_and_nothing_is_removed(self, env):
        build_tree(env)
        env.store.before_claim = lambda: env.repo.recover("root", recovered_by="u")
        before_items = env.partition("a")
        result = env.plan().run(TENANT, "root")
        assert result.outcome is PurgeOutcome.NOT_DELETED
        assert env.repo.get("root").status is CollectionStatus.ACTIVE
        assert env.partition("a") == before_items
        assert env.store.hard_deletes == []
        assert env.saved.removed == []

    def test_a_recovery_after_the_claim_is_refused_and_the_purge_finishes(self, env):
        build_tree(env)
        env.store.crash_after_hard_deletes = 1
        with pytest.raises(RuntimeError):
            env.plan().run(TENANT, "root")
        with pytest.raises(CollectionStateError) as refused:
            env.repo.recover("root", recovered_by="u")
        assert refused.value.error_code == "COLLECTION_PURGING"
        assert refused.value.status_code == 409
        assert env.repo.get("root").status is CollectionStatus.DELETED

        env.store.crash_after_hard_deletes = None
        assert env.plan().run(TENANT, "root").outcome is PurgeOutcome.PURGED
        assert env.all_rows() == OUTSIDE_FAVORITE

    def test_a_descendant_is_not_removed_when_its_root_stops_being_deleted(self, env):
        build_tree(env)
        env.repo.recover("root", recovered_by="u")
        with pytest.raises(CollectionStateError):
            env.repo.hard_delete("a", under_root="root")
        assert env.repo.get("a") is not None

    def test_recovering_a_deleted_root_that_is_not_claimed_still_works(self, env):
        build_tree(env)
        recovered = env.repo.recover("root", recovered_by="u")
        assert recovered.status is CollectionStatus.ACTIVE
        assert recovered.purge_started_at is None


# --- repository pieces ---


class TestFavoriteLookup:
    def test_the_users_who_favorited_a_collection_come_from_one_partition(self, env):
        env.favorites.add("u1", "a")
        env.favorites.add("u2", "a")
        env.favorites.add("u3", "b")
        assert sorted(env.favorites.user_ids_for("a").items) == ["u1", "u2"]

    def test_removing_all_favorites_of_a_collection_pages(self, env):
        for n in range(25):
            env.favorites.add(f"u{n:02d}", "a")
        env.favorites.add("u00", "b")
        assert env.favorites.remove_all_for("a", batch=10) == 25
        assert env.favorites.user_ids_for("a").items == []
        assert env.favorites.among("u00", ["a", "b"]) == {"b"}

    def test_a_favorite_added_twice_keeps_one_lookup_row(self, env):
        env.favorites.add("u1", "a")
        env.favorites.add("u1", "a")
        assert env.favorites.user_ids_for("a").items == ["u1"]

    def test_the_items_lookup_partition_is_not_shared(self, env):
        env.add("a")
        env.add_item("a", "x")
        env.favorites.add("u1", "a")
        refs = ItemRepository(TABLE_NAME, TENANT, dynamodb=env.dynamodb).list_by_ref("ASSET#x")
        assert [loc.collection_id for loc in refs.items] == ["a"]
        assert env.favorites.user_ids_for("a").items == ["u1"]


class TestPurgeStore:
    def test_claim_needs_a_deleted_row(self, env):
        env.add("live")
        assert env.store.claim("live", started_at="t") is None
        assert env.store.claim("ghost", started_at="t") is None

    def test_other_row_keys_skip_the_core_and_progress_rows(self, env):
        env.add("a")
        env.add_item("a", "x")
        env.store.keep_cover("a", "z", {"k": "v"})
        keys_found = env.store.other_row_keys("a", limit=10)
        assert [k["SK"] for k in keys_found] == [keys.item_sk("ASSET#x")]

    def test_delete_rows_refuses_another_tenants_keys(self, env):
        with pytest.raises(ValueError):
            env.store.delete_rows([{"PK": "TENANT#other#COLLECTION#x", "SK": keys.CORE_SK}])

    def test_the_stamp_does_not_bump_the_version(self, env):
        env.add("a")
        before = env.repo.get("a").version
        env.store.stamp_purge_root("a", "root")
        assert env.repo.get("a").version == before
        env.store.stamp_purge_root("ghost", "root")  # a missing row is not an error
        assert env.repo.get("ghost") is None
