"""Favorite, type and rule repositories under moto."""

from __future__ import annotations

import pytest
from domain.errors import (
    CollectionTypeConflictError,
    CollectionTypeNotFoundError,
    RuleConflictError,
    RuleNotFoundError,
    VersionConflictError,
)
from domain.models import (
    ActionTarget,
    CollectionType,
    ItemKind,
    Rule,
    RuleState,
    TypeAction,
    TypeActions,
    TypeBlockRef,
)
from infra.aux_repositories import FavoriteRepository, RuleRepository, TypeRepository
from infra.repositories import CollectionRepository

from .items_support import make_collection
from .support import TABLE_NAME, TENANT


@pytest.fixture
def favorites(dynamodb, clock):
    return FavoriteRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


@pytest.fixture
def types(dynamodb, clock):
    return TypeRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


@pytest.fixture
def rules(dynamodb, clock):
    # Rules count against their collection's row, so the collections must exist.
    core = CollectionRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)
    for collection_id in ("c1", "c2"):
        core.create(make_collection(collection_id))
    return RuleRepository(TABLE_NAME, TENANT, dynamodb=dynamodb, clock=clock)


class TestFavorites:
    def test_add_is_idempotent_and_keeps_the_first_time(self, favorites):
        first = favorites.add("u1", "c1")
        second = favorites.add("u1", "c1")
        assert second.created_at == first.created_at
        assert [f.collection_id for f in favorites.list("u1").items] == ["c1"]

    def test_remove_and_remove_again(self, favorites):
        favorites.add("u1", "c1")
        favorites.remove("u1", "c1")
        favorites.remove("u1", "c1")
        assert favorites.list("u1").items == []

    def test_no_cap_and_paging(self, favorites):
        ids = [f"c{i:03d}" for i in range(130)]
        for cid in ids:
            favorites.add("u1", cid)
        seen, token = [], None
        while True:
            page = favorites.list("u1", limit=40, token=token)
            seen += [f.collection_id for f in page.items]
            token = page.next_token
            if token is None:
                break
        assert seen == ids

    def test_users_are_separate(self, favorites):
        favorites.add("u1", "c1")
        favorites.add("u2", "c2")
        assert [f.collection_id for f in favorites.list("u2").items] == ["c2"]

    def test_among_decorates_a_page(self, favorites):
        favorites.add("u1", "c1")
        favorites.add("u1", "c3")
        assert favorites.among("u1", ["c1", "c2", "c3", "c1"]) == {"c1", "c3"}
        assert favorites.among("u2", ["c1"]) == set()


def make_type(type_id="default", name="Default", **extra):
    return CollectionType(
        tenant_id=TENANT, type_id=type_id, name=name, created_by="u", updated_by="u", **extra
    )


class TestTypes:
    def test_create_get_and_conflict(self, types):
        created = types.create(
            make_type(
                "voice",
                name="Voice",
                allowed_item_kinds=[ItemKind.ASSET],
                block=TypeBlockRef(namespace="voice_dataset", major=1),
                actions=TypeActions(
                    toolbar=[
                        TypeAction(
                            id="x",
                            label="X",
                            requires="collections:read",
                            target=ActionTarget(kind="link", route="/x"),
                        )
                    ]
                ),
            )
        )
        assert created.version == 1
        stored = types.get("voice")
        assert stored.block == TypeBlockRef(namespace="voice_dataset", major=1)
        assert stored.allowed_item_kinds == [ItemKind.ASSET]
        assert [a.id for a in stored.actions.toolbar] == ["x"]
        assert stored.actions.toolbar[0].target.route == "/x"
        with pytest.raises(CollectionTypeConflictError):
            types.create(make_type("voice", name="Other"))
        assert types.get("voice").name == "Voice"

    def test_seed_is_a_conditional_put(self, types):
        assert types.seed(make_type()) is True
        assert types.seed(make_type(name="Changed")) is False
        assert types.get("default").name == "Default"

    def test_require(self, types):
        with pytest.raises(CollectionTypeNotFoundError):
            types.require("nope")

    def test_update_with_version_and_rename_reorders_the_list(self, types):
        types.create(make_type("a", name="Zulu"))
        types.create(make_type("b", name="Mike"))
        updated = types.update("a", expected_version=1, changes={"name": "Alpha"}, updated_by="u2")
        assert (updated.version, updated.name, updated.updated_by) == (2, "Alpha", "u2")
        assert [t.type_id for t in types.list().items] == ["a", "b"]

    def test_stale_update_is_rejected(self, types):
        types.create(make_type())
        types.update("default", expected_version=1, changes={"description": "x"}, updated_by="u")
        with pytest.raises(VersionConflictError):
            types.update(
                "default", expected_version=1, changes={"description": "y"}, updated_by="u"
            )
        assert types.get("default").description == "x"

    def test_update_missing_and_unknown_field(self, types):
        with pytest.raises(CollectionTypeNotFoundError):
            types.update("nope", expected_version=1, changes={"name": "x"}, updated_by="u")
        types.create(make_type())
        with pytest.raises(ValueError):
            types.update("default", expected_version=1, changes={"is_system": True}, updated_by="u")

    def test_delete(self, types):
        types.create(make_type())
        assert types.delete("default", expected_version=1) is True
        assert types.delete("default") is False

    def test_delete_with_stale_version(self, types):
        types.create(make_type())
        with pytest.raises(VersionConflictError):
            types.delete("default", expected_version=7)
        assert types.get("default") is not None

    def test_list_is_tenant_scoped_and_pages_without_a_scan(self, types, dynamodb, clock):
        for i in range(12):
            types.create(make_type(f"t{i:02d}", name=f"Type {i:02d}"))
        other = TypeRepository(TABLE_NAME, "tenant-2", dynamodb=dynamodb, clock=clock)
        other.create(
            CollectionType(
                tenant_id="tenant-2", type_id="x", name="Other", created_by="u", updated_by="u"
            )
        )
        seen, token = [], None
        while True:
            page = types.list(limit=5, token=token)
            seen += [t.type_id for t in page.items]
            token = page.next_token
            if token is None:
                break
        assert seen == [f"t{i:02d}" for i in range(12)]


def make_rule(rule_id="r1", collection_id="c1", **extra):
    return Rule(
        tenant_id=TENANT,
        collection_id=collection_id,
        rule_id=rule_id,
        document={"schemaVersion": 1, "match": {"field": "tags", "op": "in", "value": ["x"]}},
        created_by="u",
        updated_by="u",
        **extra,
    )


class TestRules:
    def test_create_get_list(self, rules):
        rules.create(make_rule("r1"))
        rules.create(make_rule("r2"))
        rules.create(make_rule("r9", collection_id="c2"))
        stored = rules.get("c1", "r1")
        assert (stored.rule_version, stored.state) == (1, RuleState.PENDING)
        assert stored.document["match"]["value"] == ["x"]
        assert [r.rule_id for r in rules.list("c1").items] == ["r1", "r2"]

    def test_create_forces_version_and_state(self, rules):
        created = rules.create(make_rule(rule_version=9, state=RuleState.READY))
        assert (created.rule_version, created.state) == (1, RuleState.PENDING)

    def test_duplicate_rule_conflicts(self, rules):
        rules.create(make_rule())
        with pytest.raises(RuleConflictError):
            rules.create(make_rule())

    def test_new_document_bumps_version_resets_state_and_clears_error(self, rules):
        rules.create(make_rule())
        rules.set_state(
            "c1", "r1", RuleState.FAILED, expected_rule_version=1, updated_by="s", error="boom"
        )
        updated = rules.update(
            "c1",
            "r1",
            expected_rule_version=1,
            updated_by="u",
            document={"schemaVersion": 1, "match": {}},
        )
        assert (updated.rule_version, updated.state, updated.error) == (2, RuleState.PENDING, None)
        assert updated.document == {"schemaVersion": 1, "match": {}}

    def test_rename_does_not_bump_the_version(self, rules):
        rules.create(make_rule())
        updated = rules.update("c1", "r1", expected_rule_version=1, updated_by="u", name="Nice")
        assert (updated.rule_version, updated.name) == (1, "Nice")

    def test_stale_update_is_rejected(self, rules):
        rules.create(make_rule())
        rules.update("c1", "r1", expected_rule_version=1, updated_by="u", document={"a": 1})
        with pytest.raises(VersionConflictError):
            rules.update("c1", "r1", expected_rule_version=1, updated_by="u", document={"b": 2})
        assert rules.get("c1", "r1").document == {"a": 1}

    def test_a_stale_backfill_completion_cannot_overwrite_a_newer_version(self, rules):
        rules.create(make_rule())
        rules.set_state(
            "c1", "r1", RuleState.BACKFILLING, expected_rule_version=1, updated_by="s",
            saved_match_id="sm1", backfill_id="b1",
        )  # fmt: skip
        rules.update("c1", "r1", expected_rule_version=1, updated_by="u", document={"new": True})
        with pytest.raises(VersionConflictError):
            rules.set_state(
                "c1", "r1", RuleState.READY, expected_rule_version=1, updated_by="s",
                last_backfill={"hit_count": 3},
            )  # fmt: skip
        current = rules.get("c1", "r1")
        assert (current.state, current.rule_version) == (RuleState.PENDING, 2)
        assert current.document == {"new": True}

    def test_set_state_writes_only_what_it_names(self, rules):
        rules.create(make_rule())
        rules.set_state(
            "c1", "r1", RuleState.BACKFILLING, expected_rule_version=1, updated_by="s",
            saved_match_id="sm1", backfill_id="b1",
        )  # fmt: skip
        ready = rules.set_state(
            "c1", "r1", RuleState.READY, expected_rule_version=1, updated_by="s",
            last_backfill={"hit_count": 3, "completed_at": "t"}, backfill_id=None,
        )  # fmt: skip
        assert ready.saved_match_id == "sm1"
        assert ready.backfill_id is None
        assert ready.last_backfill == {"hit_count": 3, "completed_at": "t"}

    def test_set_state_unknown_field_and_missing_rule(self, rules):
        rules.create(make_rule())
        with pytest.raises(ValueError):
            rules.set_state(
                "c1", "r1", RuleState.READY, expected_rule_version=1, updated_by="s", document={}
            )
        with pytest.raises(RuleNotFoundError):
            rules.set_state("c1", "ghost", RuleState.READY, expected_rule_version=1, updated_by="s")
        with pytest.raises(RuleNotFoundError):
            rules.update("c1", "ghost", expected_rule_version=1, updated_by="u", name="x")

    def test_concurrent_state_and_document_changes_do_not_clobber_each_other(self, rules):
        """Two writers that both read version 1: the document change wins, the state write fails."""
        rules.create(make_rule())
        rules.update("c1", "r1", expected_rule_version=1, updated_by="u", document={"v": 2})
        with pytest.raises(VersionConflictError):
            rules.set_state("c1", "r1", RuleState.READY, expected_rule_version=1, updated_by="s")

    def test_delete(self, rules):
        rules.create(make_rule())
        with pytest.raises(VersionConflictError):
            rules.delete("c1", "r1", expected_rule_version=5)
        assert rules.delete("c1", "r1", expected_rule_version=1) is True
        assert rules.delete("c1", "r1") is False
        assert rules.list("c1").items == []

    def test_rules_of_other_tenants_are_not_listed(self, rules, dynamodb, clock):
        rules.create(make_rule())
        other = RuleRepository(TABLE_NAME, "tenant-2", dynamodb=dynamodb, clock=clock)
        assert other.list("c1").items == []
        assert other.get("c1", "r1") is None
