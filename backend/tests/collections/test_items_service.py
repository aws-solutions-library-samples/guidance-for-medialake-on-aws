"""The item service over a moto table: the design's transition table row by row, bulk calls,
access, ordering, paging and the reverse lookup. Only the items index is a stand-in (it reads
the table with no lag)."""

from __future__ import annotations

import pytest
from domain.errors import (
    BatchSizeExceededError,
    CollectionNotFoundError,
    CollectionValidationError,
    InvalidPageTokenError,
)
from domain.items_service import TypeRuleViolation
from domain.models import GrantLevel, Owner, OwnerKind, Transition, rule_inclusion_id

from shared_utilities.exceptions import ForbiddenError, MediaLakeError, NotFoundError

from .items_support import (
    ADMIN,
    CONTRIBUTOR,
    OWNER,
    STRANGER,
    VIEWER,
    World,
    asset,
    asset_key,
    caller,
    entity,
    make_collection,
    pages,
    segment_key,
)

C = "c1"
RULE = rule_inclusion_id("r1")


@pytest.fixture
def world(dynamodb, clock):
    w = World(dynamodb, clock)
    w.create(C, grants={CONTRIBUTOR: GrantLevel.CONTRIBUTOR, VIEWER: GrantLevel.VIEWER})
    return w


def me():
    return caller(OWNER)


def listed(world, **kwargs):
    return [d["refKey"] for d in world.service.list_items(me(), C, **kwargs).documents]


def feed(world, ref_key="ASSET#a1", *, rule="r1", seq=10):
    """A saved-match hit, written the way the rules worker will write it."""
    from domain.models import ItemKind, ItemRef

    kind = ItemKind.ASSET if ref_key.startswith("ASSET") else ItemKind.ENTITY
    return world.items.rule_hit(
        C,
        ItemRef(kind=kind, ref_key=ref_key),
        rule_id=rule,
        rule_version=1,
        seq=seq,
        order_key="a5",
        actor="sys",
    )


class TestAddByHand:
    """Design table: 'Add by hand'."""

    def test_creates_the_row_with_manual(self, world):
        outcome = world.service.add_items(me(), C, [asset()])
        [result] = outcome.results
        assert (result.status, result.transition) == ("added", Transition.ADDED)
        assert list(result.item.inclusions) == ["manual"]
        assert outcome.view()["summary"] == {"added": 1, "removed": 0, "skipped": 0, "failed": 0}
        assert outcome.view()["items"][0]["refKey"] == "ASSET#a1"

    def test_adding_again_changes_nothing(self, world):
        world.service.add_items(me(), C, [asset()])
        [result] = world.service.add_items(me(), C, [asset()]).results
        assert (result.status, result.code) == ("skipped", "ALREADY_A_MEMBER")
        assert result.item.item_version == 1

    def test_manual_on_a_rule_item_adds_the_inclusion_without_a_presence_change(self, world):
        feed(world)
        [result] = world.service.add_items(me(), C, [asset()]).results
        assert (result.status, result.transition) == ("added", Transition.NONE)
        assert set(result.item.inclusions) == {"manual", RULE}

    def test_manual_on_an_excluded_rule_item_clears_the_exclusion(self, world):
        feed(world)
        world.service.remove_items(me(), C, [asset_key()])
        assert world.items.get(C, asset_key()).excluded
        [result] = world.service.add_items(me(), C, [asset()]).results
        assert (result.status, result.transition) == ("added", Transition.ADDED)
        assert not result.item.excluded
        assert set(result.item.inclusions) == {"manual", RULE}

    def test_kinds_and_their_keys(self, world):
        outcome = world.service.add_items(me(), C, [asset(), pages(), entity()])
        assert [r.ref_key for r in outcome.results] == [
            "ASSET#a1",
            segment_key(),
            "ENTITY#e1",
        ]
        assert [r.item.kind.value for r in outcome.results] == [
            "asset",
            "asset_segment",
            "entity",
        ]


class TestRemoveByHand:
    """Design table: 'Remove by hand'."""

    def test_no_rule_inclusion_deletes_the_row(self, world):
        world.service.add_items(me(), C, [asset()])
        [result] = world.service.remove_items(me(), C, [asset_key()]).results
        assert (result.status, result.transition, result.item) == (
            "removed",
            Transition.REMOVED,
            None,
        )
        assert world.items.get(C, asset_key()) is None

    def test_a_rule_inclusion_left_excludes_and_keeps_the_row(self, world):
        feed(world)
        world.service.add_items(me(), C, [asset()])
        [result] = world.service.remove_items(me(), C, [asset_key()]).results
        assert (result.status, result.transition) == ("removed", Transition.REMOVED)
        assert result.item.excluded
        assert set(result.item.inclusions) == {RULE}

    def test_a_rule_fed_item_with_no_manual_is_excluded_the_same_way(self, world):
        feed(world)
        [result] = world.service.remove_items(me(), C, [asset_key()]).results
        assert result.item.excluded and result.transition is Transition.REMOVED

    def test_an_absent_item_and_an_already_excluded_item_are_skipped(self, world):
        feed(world)
        world.service.remove_items(me(), C, [asset_key()])
        outcome = world.service.remove_items(me(), C, [asset_key(), asset_key("zzz")])
        assert [(r.status, r.code) for r in outcome.results] == [
            ("skipped", "NOT_A_MEMBER"),
            ("skipped", "NOT_A_MEMBER"),
        ]


class TestRuleRowsAroundExclusion:
    """Rule hit and miss (design table), seen through the service's lists."""

    def test_a_hit_never_clears_the_exclusion(self, world):
        feed(world, seq=10)
        world.service.remove_items(me(), C, [asset_key()])
        feed(world, seq=20)
        assert listed(world) == []
        assert listed(world, excluded=True) == [asset_key()]

    def test_a_miss_ends_the_record_of_an_excluded_item(self, world):
        feed(world)
        world.service.remove_items(me(), C, [asset_key()])
        world.items.rule_miss(C, asset_key(), rule_id="r1", seq=30, actor="sys")
        assert listed(world, excluded=True) == []

    def test_a_miss_removes_a_rule_only_item(self, world):
        feed(world)
        world.items.rule_miss(C, asset_key(), rule_id="r1", seq=30, actor="sys")
        assert listed(world) == []


class TestRestore:
    """Design table: 'Restore'."""

    def test_clears_the_exclusion(self, world):
        feed(world)
        world.service.remove_items(me(), C, [asset_key()])
        result = world.service.restore_item(me(), C, asset_key())
        assert (result.status, result.transition) == ("restored", Transition.ADDED)
        assert not result.item.excluded
        assert listed(world) == [asset_key()]
        assert listed(world, excluded=True) == []

    def test_a_present_item_is_left_alone(self, world):
        world.service.add_items(me(), C, [asset()])
        result = world.service.restore_item(me(), C, asset_key())
        assert (result.status, result.item.item_version) == ("skipped", 1)

    def test_an_unknown_item_is_404(self, world):
        with pytest.raises(NotFoundError):
            world.service.restore_item(me(), C, asset_key("nope"))

    def test_a_bad_key_is_400(self, world):
        with pytest.raises(CollectionValidationError):
            world.service.restore_item(me(), C, "not-a-key")

    def test_restore_returns_the_item_to_its_old_place(self, world):
        world.service.add_items(me(), C, [asset("a1"), asset("a2"), asset("a3")])
        feed(world, "ASSET#a2")
        world.service.remove_items(me(), C, [asset_key("a2")])
        world.service.restore_item(me(), C, asset_key("a2"))
        assert listed(world) == [asset_key("a1"), asset_key("a2"), asset_key("a3")]


class TestBulk:
    def test_250_are_accepted_and_251_rejected(self, world):
        outcome = world.service.add_items(me(), C, [asset(f"a{i}") for i in range(250)])
        assert outcome.count("added") == 250
        with pytest.raises(BatchSizeExceededError):
            world.service.add_items(me(), C, [asset(f"b{i}") for i in range(251)])
        assert world.items.get(C, asset_key("b0")) is None
        with pytest.raises(BatchSizeExceededError):
            world.service.remove_items(me(), C, [asset_key(f"a{i}") for i in range(251)])
        assert len(listed(world, limit=200)) == 200

    def test_an_empty_call_is_rejected(self, world):
        with pytest.raises(CollectionValidationError):
            world.service.add_items(me(), C, [])

    def test_new_items_get_increasing_keys_in_request_order(self, world):
        world.service.add_items(me(), C, [asset(f"a{i:03d}") for i in range(60)][::-1])
        keys_ = [d["orderKey"] for d in world.service.list_items(me(), C, limit=200).documents]
        assert keys_ == sorted(keys_) and len(set(keys_)) == 60
        assert listed(world, limit=200) == [asset_key(f"a{i:03d}") for i in range(60)][::-1]

    def test_a_second_call_appends_after_the_first(self, world):
        world.service.add_items(me(), C, [asset("a1"), asset("a2")])
        world.service.add_items(me(), C, [asset("a3")])
        assert listed(world) == [asset_key("a1"), asset_key("a2"), asset_key("a3")]

    def test_mixed_results_keep_request_order(self, world):
        world.service.add_items(me(), C, [asset("have")])
        outcome = world.service.add_items(
            me(),
            C,
            [asset("new"), {"kind": "bogus"}, asset("have"), asset("new"), entity("e9")],
        )
        assert [(r.ref_key, r.status, r.code) for r in outcome.results] == [
            ("ASSET#new", "added", None),
            (None, "failed", "INVALID_REF"),
            ("ASSET#have", "skipped", "ALREADY_A_MEMBER"),
            ("ASSET#new", "skipped", "DUPLICATE_IN_REQUEST"),
            ("ENTITY#e9", "added", None),
        ]
        view = outcome.view()
        assert view["summary"] == {"added": 2, "removed": 0, "skipped": 2, "failed": 1}
        assert [i["refKey"] for i in view["items"]] == ["ASSET#new", "ENTITY#e9"]
        assert view["results"][1]["error"]["code"] == "INVALID_REF"

    @pytest.mark.parametrize(
        "bad_ref",
        [
            asset("x" * 1000),
            asset("a" * 129),
            asset("a#b"),
            asset("has space"),
            {"kind": "entity", "entityId": "e" * 5000},
            {"kind": "bogus"},
            {"kind": "asset"},
            {"kind": "asset", "assetId": 7},
        ],
    )
    def test_a_bad_reference_fails_alone_with_a_short_message(self, world, bad_ref):
        outcome = world.service.add_items(me(), C, [asset("ok"), bad_ref])
        assert [r.status for r in outcome.results] == ["added", "failed"]
        failed = outcome.results[1]
        assert failed.code == "INVALID_REF"
        assert len(failed.message) < 200
        for leaked in ("pydantic", "validation error", "http", "[type=", "input_value"):
            assert leaked not in failed.message.lower()

    def test_a_ref_id_at_the_limit_is_accepted(self, world):
        outcome = world.service.add_items(me(), C, [asset("a" * 128)])
        assert outcome.results[0].status == "added"

    def test_an_overlong_ref_key_to_remove_is_refused_without_echoing_it(self, world):
        outcome = world.service.remove_items(me(), C, ["ASSET#" + "x" * 1000])
        assert outcome.results[0].code == "INVALID_REF_KEY"
        assert outcome.results[0].ref_key is None

    def test_a_failing_row_fails_alone(self, dynamodb, clock):
        class Flaky:
            def __init__(self, inner):
                self.inner = inner

            def __getattr__(self, name):
                return getattr(self.inner, name)

            def add_manual(self, collection_id, ref, **kw):
                if ref.ref_key == "ASSET#bad":
                    raise RuntimeError("boom")
                return self.inner.add_manual(collection_id, ref, **kw)

        world = World(dynamodb, clock)
        world.service._store = Flaky(world.items)
        world.create(C)
        outcome = world.service.add_items(me(), C, [asset("ok1"), asset("bad"), asset("ok2")])
        assert [(r.status, r.code) for r in outcome.results] == [
            ("added", None),
            ("failed", "INTERNAL_ERROR"),
            ("added", None),
        ]
        # The failed entry is safe to send again.
        assert world.service.add_items(me(), C, [asset("ok1")]).results[0].status == "skipped"

    def test_type_rules_refuse_per_item(self, dynamodb, clock):
        class Rules:
            def check_add(self, collection_id, refs, known_media=None):
                return {
                    r.ref_key: TypeRuleViolation("KIND_NOT_ALLOWED", "no entities here")
                    for r in refs
                    if r.kind.value == "entity"
                }

        world = World(dynamodb, clock, type_rules=Rules())
        world.create(C)
        outcome = world.service.add_items(me(), C, [asset(), entity(), asset("a2")])
        assert [(r.status, r.code) for r in outcome.results] == [
            ("added", None),
            ("failed", "KIND_NOT_ALLOWED"),
            ("added", None),
        ]
        assert world.items.get(C, "ENTITY#e1") is None

    def test_default_type_rules_allow_everything(self, world):
        assert world.service.add_items(me(), C, [asset(), pages(), entity()]).count("added") == 3

    def test_remove_mixed(self, world):
        world.service.add_items(me(), C, [asset("a1"), asset("a2")])
        outcome = world.service.remove_items(
            me(), C, [asset_key("a1"), "junk", asset_key("a1"), asset_key("zz"), asset_key("a2")]
        )
        assert [(r.status, r.code) for r in outcome.results] == [
            ("removed", None),
            ("failed", "INVALID_REF_KEY"),
            ("skipped", "DUPLICATE_IN_REQUEST"),
            ("skipped", "NOT_A_MEMBER"),
            ("removed", None),
        ]
        assert listed(world) == []

    def test_concurrent_calls_lose_nothing(self, world):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(4) as pool:
            list(
                pool.map(
                    lambda n: world.service.add_items(
                        me(), C, [asset(f"a{n}-{i}") for i in range(30)]
                    ),
                    range(4),
                )
            )
        assert len(listed(world, limit=200)) == 120


class TestAccess:
    def test_a_stranger_gets_404_everywhere(self, world):
        stranger = caller(STRANGER)
        for call in (
            lambda: world.service.list_items(stranger, C),
            lambda: world.service.list_items(stranger, C, excluded=True),
            lambda: world.service.add_items(stranger, C, [asset()]),
            lambda: world.service.remove_items(stranger, C, [asset_key()]),
            lambda: world.service.restore_item(stranger, C, asset_key()),
            lambda: world.service.move_item(
                stranger, C, asset_key(), after=asset_key("x"), before=None
            ),
            lambda: world.service.replace_segment(stranger, C, segment_key(), pages()),
        ):
            with pytest.raises(CollectionNotFoundError):
                call()
        assert world.items.get(C, asset_key()) is None

    def test_an_unknown_collection_is_404(self, world):
        with pytest.raises(CollectionNotFoundError):
            world.service.list_items(me(), "nope")

    def test_a_viewer_reads_but_cannot_write(self, world):
        world.service.add_items(me(), C, [asset()])
        viewer = caller(VIEWER)
        assert listed_by(world, viewer) == [asset_key()]
        for call in (
            lambda: world.service.add_items(viewer, C, [asset("a2")]),
            lambda: world.service.remove_items(viewer, C, [asset_key()]),
            lambda: world.service.restore_item(viewer, C, asset_key()),
            lambda: world.service.move_item(
                viewer, C, asset_key(), after=None, before=asset_key("x")
            ),
        ):
            with pytest.raises(ForbiddenError):
                call()
        assert listed(world) == [asset_key()]

    def test_a_contributor_writes(self, world):
        outcome = world.service.add_items(caller(CONTRIBUTOR), C, [asset()])
        assert outcome.count("added") == 1
        assert world.items.get(C, asset_key()).created_by == CONTRIBUTOR
        assert (
            world.service.remove_items(caller(CONTRIBUTOR), C, [asset_key()]).count("removed") == 1
        )

    def test_a_tenant_admin_writes(self, world):
        assert world.service.add_items(caller(ADMIN, admin=True), C, [asset()]).count("added") == 1

    def test_a_deleted_collection_takes_no_item_commands(self, world):
        world.service.add_items(me(), C, [asset()])
        world.collections.soft_delete(C, deleted_by=OWNER)
        for call in (
            lambda: world.service.add_items(me(), C, [asset("a2")]),
            lambda: world.service.list_items(me(), C),
        ):
            with pytest.raises(CollectionNotFoundError):
                call()

    def test_access_is_inherited_from_a_parent_until_a_child_stops_it(self, world):
        parent = world.create("parent", grants={CONTRIBUTOR: GrantLevel.CONTRIBUTOR})
        world.create("child", parent=parent)
        world.create("closed", parent=parent, inherit=False)
        assert world.service.add_items(caller(CONTRIBUTOR), "child", [asset()]).count("added") == 1
        with pytest.raises(CollectionNotFoundError):
            world.service.add_items(caller(CONTRIBUTOR), "closed", [asset()])

    def test_a_path_with_a_missing_ancestor_fails_closed(self, world):
        world.collections.create(
            make_collection(
                "orphan",
                owner=Owner(kind=OwnerKind.USER, id=OWNER),
                path=["ghost"],
                parent_id="ghost",
            )
        )
        # The owner needs no ancestor grant, but the path must be whole: not found.
        with pytest.raises(CollectionNotFoundError):
            world.service.list_items(me(), "orphan")
        assert world.service.list_items(caller(ADMIN, admin=True), "orphan").documents == []

    def test_other_tenants_are_not_found(self, world):
        with pytest.raises(CollectionNotFoundError):
            world.service.list_items(caller(OWNER, tenant="tenant-2"), C)


def listed_by(world, who):
    return [d["refKey"] for d in world.service.list_items(who, C).documents]


class TestOrdering:
    @pytest.fixture
    def five(self, world):
        world.service.add_items(me(), C, [asset(f"a{i}") for i in range(5)])
        return [asset_key(f"a{i}") for i in range(5)]

    def test_between_two_neighbours(self, world, five):
        result = world.service.move_item(me(), C, five[4], after=five[1], before=five[2])
        assert result.status == "moved"
        k = {r: world.items.get(C, r).order_key for r in five}
        assert k[five[1]] < k[five[4]] < k[five[2]]
        assert listed(world) == [five[0], five[1], five[4], five[2], five[3]]
        assert result.item.order_key == k[five[4]]

    def test_writes_one_key_and_touches_no_other_row(self, world, five):
        before = {r: world.items.get(C, r) for r in five}
        world.service.move_item(me(), C, five[4], after=five[0], before=five[1])
        for ref_key in five[:4]:
            assert world.items.get(C, ref_key) == before[ref_key]
        assert world.items.get(C, five[4]).item_version == before[five[4]].item_version + 1

    def test_to_the_start_and_to_the_end(self, world, five):
        world.service.move_item(me(), C, five[3], after=None, before=five[0])
        assert listed(world)[0] == five[3]
        world.service.move_item(me(), C, five[0], after=five[4], before=None)
        assert listed(world)[-1] == five[0]

    def test_repeated_moves_between_the_same_neighbours_stay_ordered(self, world, five):
        for _ in range(12):
            world.service.move_item(me(), C, five[4], after=five[0], before=five[1])
            world.service.move_item(me(), C, five[3], after=five[0], before=five[4])
        assert listed(world)[:4] == [five[0], five[3], five[4], five[1]]

    def test_neighbours_in_the_wrong_order_conflict(self, world, five):
        with pytest.raises(MediaLakeError) as error:
            world.service.move_item(me(), C, five[4], after=five[2], before=five[1])
        assert (error.value.status_code, error.value.error_code) == (409, "ORDER_CONFLICT")

    def test_a_missing_neighbour_is_400(self, world, five):
        with pytest.raises(CollectionValidationError) as error:
            world.service.move_item(me(), C, five[4], after=asset_key("zz"), before=None)
        assert error.value.error_code == "NEIGHBOUR_NOT_FOUND"

    def test_needs_a_neighbour_and_not_itself(self, world, five):
        with pytest.raises(CollectionValidationError):
            world.service.move_item(me(), C, five[0], after=None, before=None)
        with pytest.raises(CollectionValidationError):
            world.service.move_item(me(), C, five[0], after=five[0], before=None)

    def test_an_absent_or_excluded_item_cannot_move(self, world, five):
        with pytest.raises(NotFoundError):
            world.service.move_item(me(), C, asset_key("zz"), after=five[0], before=None)
        feed(world, five[2])
        world.service.remove_items(me(), C, [five[2]])
        with pytest.raises(NotFoundError):
            world.service.move_item(me(), C, five[2], after=five[0], before=None)


class TestRebalance:
    """A key that would pass 128 characters re-keys the collection first."""

    @pytest.fixture
    def crowded(self, world):
        """Five items, the second and third squeezed so that nothing short fits between them."""
        world.service.add_items(me(), C, [asset(f"a{i}") for i in range(5)])
        refs = [asset_key(f"a{i}") for i in range(5)]
        world.items.set_order_key(C, refs[0], "a1", actor="t")
        world.items.set_order_key(C, refs[1], "a2" + "1" * 130 + "1", actor="t")
        world.items.set_order_key(C, refs[2], "a2" + "1" * 130 + "2", actor="t")
        world.items.set_order_key(C, refs[3], "a3", actor="t")
        world.items.set_order_key(C, refs[4], "a4", actor="t")
        return refs

    def keys_of(self, world, refs):
        return {r: world.items.get(C, r).order_key for r in refs}

    def test_the_collection_is_re_keyed_and_the_item_placed_in_order(self, world, crowded):
        r = crowded
        result = world.service.move_item(me(), C, r[4], after=r[1], before=r[2])
        assert result.status == "moved"
        assert listed(world) == [r[0], r[1], r[4], r[2], r[3]]
        keys = self.keys_of(world, r)
        assert max(len(k) for k in keys.values()) <= 8
        assert result.item.order_key == keys[r[4]]

    def test_every_rewritten_row_bumps_its_version(self, world, crowded):
        before = {ref: world.items.get(C, ref).item_version for ref in crowded}
        world.service.move_item(me(), C, crowded[4], after=crowded[1], before=crowded[2])
        # Every row whose key changed advances by one; the first row was already a1.
        assert world.items.get(C, crowded[2]).item_version == before[crowded[2]] + 1
        assert world.items.get(C, crowded[3]).item_version == before[crowded[3]]  # a3 is a3

    def test_an_excluded_row_keeps_its_place(self, world, crowded):
        feed(world, "ASSET#rule")  # a rule row with the key a5, after the five
        world.service.remove_items(me(), C, ["ASSET#rule"])
        assert world.items.get(C, "ASSET#rule").excluded
        world.service.move_item(me(), C, crowded[4], after=crowded[1], before=crowded[2])
        keys = self.keys_of(world, [*crowded, "ASSET#rule"])
        assert keys["ASSET#rule"] > keys[crowded[3]]
        assert len(keys["ASSET#rule"]) <= 8
        world.service.restore_item(me(), C, "ASSET#rule")
        assert listed(world)[-1] == "ASSET#rule"

    def test_a_short_key_does_not_rebalance(self, world):
        world.service.add_items(me(), C, [asset(f"a{i}") for i in range(3)])
        refs = [asset_key(f"a{i}") for i in range(3)]
        before = {r: world.items.get(C, r).item_version for r in refs}
        world.service.move_item(me(), C, refs[2], after=refs[0], before=refs[1])
        assert world.items.get(C, refs[0]).item_version == before[refs[0]]
        assert world.items.get(C, refs[1]).item_version == before[refs[1]]

    def test_a_collection_over_the_bound_keeps_its_long_key(self, world, crowded, monkeypatch):
        import domain.items_service as module

        monkeypatch.setattr(module, "REBALANCE_MAX_ITEMS", 3)
        world.service.move_item(me(), C, crowded[4], after=crowded[1], before=crowded[2])
        keys = self.keys_of(world, crowded)
        assert len(keys[crowded[4]]) > 128
        assert listed(world) == [crowded[0], crowded[1], crowded[4], crowded[2], crowded[3]]

    def test_a_failed_write_surfaces(self, world, crowded):
        class Broken:
            def __getattr__(self, name):
                return getattr(world.items, name)

            def set_order_key(self, *args, **kwargs):
                raise RuntimeError("throttled")

        world.service._store = Broken()
        with pytest.raises(RuntimeError):
            world.service.move_item(me(), C, crowded[4], after=crowded[1], before=crowded[2])


class TestReplaceSegmentRange:
    def test_the_new_range_takes_the_old_ones_place(self, world):
        world.service.add_items(me(), C, [asset("a0"), pages("a1", 1, 3), asset("a2")])
        old_key = world.items.get(C, segment_key("a1", 1, 3)).order_key
        outcome = world.service.replace_segment(me(), C, segment_key("a1", 1, 3), pages("a1", 2, 9))
        assert [(r.ref_key, r.status) for r in outcome.results] == [
            (segment_key("a1", 2, 9), "added"),
            (segment_key("a1", 1, 3), "removed"),
        ]
        assert world.items.get(C, segment_key("a1", 1, 3)) is None
        assert world.items.get(C, segment_key("a1", 2, 9)).order_key == old_key
        assert listed(world) == [asset_key("a0"), segment_key("a1", 2, 9), asset_key("a2")]

    def test_the_same_range_changes_nothing(self, world):
        world.service.add_items(me(), C, [pages("a1", 1, 3)])
        outcome = world.service.replace_segment(me(), C, segment_key("a1", 1, 3), pages("a1", 1, 3))
        assert outcome.results[0].status == "skipped"

    def test_the_new_range_must_belong_to_the_same_asset(self, world):
        world.service.add_items(me(), C, [pages("a1", 1, 3)])
        for bad in (pages("a2", 1, 3), asset("a1"), {"kind": "nope"}):
            with pytest.raises(CollectionValidationError):
                world.service.replace_segment(me(), C, segment_key("a1", 1, 3), bad)
        assert listed(world) == [segment_key("a1", 1, 3)]

    def test_only_a_segment_has_a_range(self, world):
        world.service.add_items(me(), C, [asset("a1")])
        with pytest.raises(CollectionValidationError):
            world.service.replace_segment(me(), C, asset_key("a1"), pages("a1", 1, 3))
        with pytest.raises(NotFoundError):
            world.service.replace_segment(me(), C, segment_key("a1", 7, 8), pages("a1", 1, 3))

    def test_a_range_that_already_exists_merges(self, world):
        world.service.add_items(me(), C, [pages("a1", 1, 3), pages("a1", 4, 6)])
        outcome = world.service.replace_segment(me(), C, segment_key("a1", 1, 3), pages("a1", 4, 6))
        assert [r.status for r in outcome.results] == ["skipped", "removed"]
        assert listed(world) == [segment_key("a1", 4, 6)]


class TestListing:
    def test_pages_by_cursor_in_order(self, world):
        world.service.add_items(me(), C, [asset(f"a{i}") for i in range(7)])
        seen, cursor = [], None
        while True:
            page = world.service.list_items(me(), C, limit=3, cursor=cursor)
            seen += [d["refKey"] for d in page.documents]
            cursor = page.next_cursor
            if cursor is None:
                break
        assert seen == [asset_key(f"a{i}") for i in range(7)]

    def test_the_last_page_has_no_cursor(self, world):
        world.service.add_items(me(), C, [asset(f"a{i}") for i in range(3)])
        assert world.service.list_items(me(), C, limit=3).next_cursor is None

    def test_excluded_items_are_hidden_and_have_their_own_list(self, world):
        feed(world, "ASSET#r")
        world.service.add_items(me(), C, [asset("a1")])
        world.service.remove_items(me(), C, ["ASSET#r"])
        assert listed(world) == [asset_key("a1")]
        assert listed(world, excluded=True) == ["ASSET#r"]
        view = world.service.list_items(me(), C, excluded=True).view()[0]
        assert view["excluded"] is True
        assert view["inclusions"] == {"manual": False, "ruleIds": ["r1"]}

    def test_the_view_has_the_index_fields(self, world):
        world.service.add_items(me(), C, [pages("a1", 1, 3)])
        [view] = world.service.list_items(me(), C).view()
        assert view == {
            "collectionId": C,
            "kind": "asset_segment",
            "refKey": segment_key("a1", 1, 3),
            "refId": "a1",
            "ref": pages("a1", 1, 3),
            "orderKey": view["orderKey"],
            "inclusions": {"manual": True, "ruleIds": []},
            "excluded": False,
            "itemVersion": 1,
        }

    def test_each_item_carries_its_reference(self, world):
        world.service.add_items(me(), C, [asset("a1"), entity("e1"), pages("a2", 4, 9)])
        by_key = {v["refKey"]: v for v in world.service.list_items(me(), C).view()}
        assert by_key[asset_key("a1")]["ref"] == asset("a1")
        assert by_key["ENTITY#e1"]["ref"] == entity("e1")
        assert by_key[segment_key("a2", 4, 9)]["ref"] == pages("a2", 4, 9)

    def test_a_segment_range_edit_shows_in_the_next_listing(self, world):
        world.service.add_items(me(), C, [pages("a1", 1, 3)])
        world.service.replace_segment(me(), C, segment_key("a1", 1, 3), pages("a1", 2, 5))
        refs = [v["ref"] for v in world.service.list_items(me(), C).view()]
        assert refs == [pages("a1", 2, 5)]

    def test_an_item_a_rule_and_the_owner_both_added_lists_both_reasons(self, world):
        feed(world, "ASSET#a1")
        feed(world, "ASSET#a1", rule="r2", seq=11)
        world.service.add_items(me(), C, [asset("a1")])
        [view] = world.service.list_items(me(), C).view()
        assert view["inclusions"] == {"manual": True, "ruleIds": ["r1", "r2"]}

    def test_a_document_without_a_row_still_names_an_asset_or_entity(self):
        from domain.items_service import document_view

        base = {"collectionId": C, "orderKey": "a0", "inclusions": {}}
        asset_doc = {**base, "kind": "asset", "refKey": "ASSET#a1", "refId": "a1"}
        assert document_view(asset_doc)["ref"] == asset("a1")
        segment_doc = {**base, "kind": "asset_segment", "refKey": "ASEG#a1#x", "refId": "a1"}
        assert document_view(segment_doc)["ref"] is None

    def test_a_cursor_from_another_query_is_refused(self, world):
        world.service.add_items(me(), C, [asset(f"a{i}") for i in range(4)])
        world.create("c2")
        token = world.service.list_items(me(), C, limit=2).next_cursor
        for call in (
            lambda: world.service.list_items(me(), "c2", cursor=token),
            lambda: world.service.list_items(me(), C, cursor=token, excluded=True),
            lambda: world.service.list_items(me(), C, cursor="garbage"),
            lambda: world.service.list_items(caller(OWNER, tenant="tenant-2"), C, cursor=token),
        ):
            with pytest.raises((InvalidPageTokenError, CollectionNotFoundError)):
                call()

    def test_the_page_size_is_bounded(self, world):
        world.service.list_items(me(), C, limit=100000)
        world.service.list_items(me(), C, limit=0)
        world.service.list_items(me(), C, limit=-4)
        world.service.list_items(me(), C)
        assert [c["limit"] for c in world.searcher.calls] == [200, 50, 1, 50]


class TestReverseLookup:
    def test_only_readable_collections_with_the_item_present(self, world):
        world.create("mine", name="Mine")
        world.create("open", name="Open", grants={STRANGER: GrantLevel.VIEWER})
        world.create("secret", name="Secret", owner=_other_owner())
        world.create("gone", name="Gone")
        world.create("excl", name="Excluded here")
        for cid in ("mine", "open", "secret", "gone"):
            world.service.add_items(me() if cid != "secret" else caller("u-other"), cid, [asset()])
        feed_in(world, "excl")
        world.service.remove_items(me(), "excl", [asset_key()])
        world.collections.soft_delete("gone", deleted_by=OWNER)

        lookup = world.service.collections_for_item(me(), "asset", "a1")
        assert [c.collection.collection_id for c in lookup.collections] == ["mine", "open"]
        assert not lookup.truncated
        stranger = world.service.collections_for_item(caller(STRANGER), "asset", "a1")
        assert [c.collection.collection_id for c in stranger.collections] == ["open"]
        assert stranger.collections[0].level == "viewer"
        assert (
            world.service.collections_for_item(caller("u-nobody"), "asset", "a1").collections == []
        )

    def test_view_names_the_collection_and_the_matching_keys(self, world):
        world.service.add_items(me(), C, [asset("a1"), pages("a1", 1, 3), asset("a2")])
        [found] = world.service.collections_for_item(me(), "asset", "a1").collections
        assert found.view() == {
            "collectionId": C,
            "name": f"Collection {C}",
            "parentId": None,
            "typeId": "default",
            "myPermission": {"level": "owner"},
            "refKeys": sorted([asset_key("a1"), segment_key("a1", 1, 3)]),
        }

    def test_entities(self, world):
        world.service.add_items(me(), C, [entity("e1")])
        assert len(world.service.collections_for_item(me(), "entity", "e1").collections) == 1
        assert world.service.collections_for_item(me(), "entity", "e2").collections == []

    def test_admin_sees_every_collection(self, world):
        world.create("secret", owner=_other_owner())
        world.service.add_items(caller("u-other"), "secret", [asset()])
        ids = [
            c.collection.collection_id
            for c in world.service.collections_for_item(
                caller(ADMIN, admin=True), "asset", "a1"
            ).collections
        ]
        assert ids == ["secret"]

    @pytest.mark.parametrize("kind,item_id", [("segment", "a1"), ("", "a1"), ("asset", "")])
    def test_bad_query(self, world, kind, item_id):
        with pytest.raises(CollectionValidationError):
            world.service.collections_for_item(me(), kind, item_id)

    def test_at_most_100_collections(self, world):
        for n in range(103):
            world.create(f"bulk{n:03d}", name=f"B{n:03d}")
            world.items.add_manual(f"bulk{n:03d}", _ref("a9"), order_key="a0", actor=OWNER)
        lookup = world.service.collections_for_item(me(), "asset", "a9")
        assert len(lookup.collections) == 100 and lookup.truncated
        assert lookup.collections[0].collection.name == "B000"


def _other_owner():
    from domain.models import Owner, OwnerKind

    return Owner(kind=OwnerKind.USER, id="u-other")


def _ref(asset_id):
    from domain.models import ItemKind, ItemRef

    return ItemRef(kind=ItemKind.ASSET, ref_key=f"ASSET#{asset_id}")


def feed_in(world, collection_id):
    world.items.rule_hit(
        collection_id,
        _ref("a1"),
        rule_id="r1",
        rule_version=1,
        seq=1,
        order_key="a0",
        actor="sys",
    )
