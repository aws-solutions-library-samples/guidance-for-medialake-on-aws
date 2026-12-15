"""The per-collection rule limit is a counter on the core row, changed with the rule row.

A read-then-write check lets two concurrent creates both take the last place. The counter is
incremented under a condition in the same transaction as the rule row, so one of them loses.
"""

from __future__ import annotations

import threading

import pytest
from domain.errors import CollectionNotFoundError, RuleConflictError, RuleLimitExceededError
from domain.models import MAX_RULES_PER_COLLECTION, Rule

from .rules_support import DOC, C, RulesWorld
from .support import TENANT


@pytest.fixture
def world(dynamodb, clock):
    return RulesWorld(dynamodb, clock)


def _rule(rule_id: str, collection: str = C) -> Rule:
    return Rule(
        tenant_id=TENANT,
        collection_id=collection,
        rule_id=rule_id,
        name="n",
        document=DOC,
        created_by="u",
        updated_by="u",
    )


def _count(world: RulesWorld, collection: str = C) -> int:
    return world.collections.require(collection).rule_count


class TestCounter:
    def test_a_new_collection_has_no_rules(self, world):
        assert _count(world) == 0

    def test_create_counts_and_does_not_bump_the_version(self, world):
        before = world.collections.require(C).version
        world.rule_rows.create(_rule("a"))
        world.rule_rows.create(_rule("b"))
        core = world.collections.require(C)
        assert (core.rule_count, core.version) == (2, before)

    def test_delete_releases_the_place(self, world):
        world.rule_rows.create(_rule("a"))
        assert world.rule_rows.delete(C, "a") is True
        assert _count(world) == 0

    def test_deleting_a_missing_rule_changes_nothing(self, world):
        world.rule_rows.create(_rule("a"))
        assert world.rule_rows.delete(C, "zz") is False
        assert _count(world) == 1

    def test_a_duplicate_rule_id_does_not_count_twice(self, world):
        world.rule_rows.create(_rule("a"))
        with pytest.raises(RuleConflictError):
            world.rule_rows.create(_rule("a"))
        assert _count(world) == 1

    def test_a_collection_that_does_not_exist_is_refused(self, world):
        with pytest.raises(CollectionNotFoundError):
            world.rule_rows.create(_rule("a", "nope"))
        assert world.rule_rows.get("nope", "a") is None

    def test_a_deleted_place_can_be_taken_again(self, world):
        for i in range(MAX_RULES_PER_COLLECTION):
            world.rule_rows.create(_rule(f"r{i}"))
        with pytest.raises(RuleLimitExceededError):
            world.rule_rows.create(_rule("extra"))
        world.rule_rows.delete(C, "r0")
        world.rule_rows.create(_rule("extra"))
        assert _count(world) == MAX_RULES_PER_COLLECTION

    def test_a_rule_row_with_no_collection_row_is_still_deleted(self, world):
        world.rule_rows.create(_rule("a"))
        world.collections._table.delete_item(Key=world.collections._core_key(C))
        assert world.rule_rows.delete(C, "a") is True
        assert world.rule_rows.get(C, "a") is None

    def test_a_zero_counter_does_not_go_negative(self, world):
        world.rule_rows.create(_rule("a"))
        world.collections._table.update_item(
            Key=world.collections._core_key(C),
            UpdateExpression="SET rule_count = :z",
            ExpressionAttributeValues={":z": 0},
        )
        assert world.rule_rows.delete(C, "a") is True
        assert _count(world) == 0


class TestRace:
    def test_concurrent_creates_cannot_exceed_the_limit(self, world):
        for i in range(MAX_RULES_PER_COLLECTION - 1):
            world.rule_rows.create(_rule(f"r{i}"))
        outcomes: list[str] = []
        barrier = threading.Barrier(6)

        def attempt(n: int) -> None:
            barrier.wait()
            try:
                world.rule_rows.create(_rule(f"race{n}"))
                outcomes.append("created")
            except RuleLimitExceededError:
                outcomes.append("limit")

        threads = [threading.Thread(target=attempt, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(outcomes) == ["created"] + ["limit"] * 5
        assert _count(world) == MAX_RULES_PER_COLLECTION
        assert len(world.rule_rows.list(C, limit=100).items) == MAX_RULES_PER_COLLECTION
