"""The automatic cover: the head merge, the debounce, and the items service hook."""

from __future__ import annotations

import pytest
from domain.auto_cover import (
    AutoCoverRecomputer,
    SearcherHead,
    merge_head,
    touches_head,
)

from .items_support import OWNER, World, asset, asset_key, caller

C = "c1"
HEAD4 = [("a", "ASSET#1"), ("b", "ASSET#2"), ("c", "ASSET#3"), ("d", "ASSET#4")]


class TestMerge:
    def test_an_add_inside_the_head_pushes_the_last_one_out(self):
        merged = merge_head([*HEAD4, ("e", "ASSET#5")], [("aa", "ASSET#9")], [])
        assert [r for _, r in merged] == ["ASSET#1", "ASSET#9", "ASSET#2", "ASSET#3"]

    def test_a_removal_is_filled_from_behind(self):
        merged = merge_head([*HEAD4, ("e", "ASSET#5")], [], ["ASSET#2"])
        assert [r for _, r in merged] == ["ASSET#1", "ASSET#3", "ASSET#4", "ASSET#5"]

    def test_a_stale_index_is_corrected_by_the_write_itself(self):
        # The index still shows the old position of a moved item and lacks a new one.
        merged = merge_head(HEAD4, [("zz", "ASSET#1"), ("b0", "ASSET#7")], [])
        assert [r for _, r in merged] == ["ASSET#2", "ASSET#7", "ASSET#3", "ASSET#4"]

    def test_fewer_than_four_items(self):
        assert merge_head([("a", "ASSET#1")], [("b", "ASSET#2")], []) == [
            ("a", "ASSET#1"),
            ("b", "ASSET#2"),
        ]
        assert merge_head([("a", "ASSET#1")], [], ["ASSET#1"]) == []


class TestDebounce:
    def test_an_add_behind_the_fourth_does_not_touch_the_head(self):
        assert not touches_head(HEAD4, [("z", "ASSET#99")], [])
        assert touches_head(HEAD4, [], ["ASSET#99"])  # a removal is recomputed, not guessed

    def test_a_write_in_or_before_the_head_does(self):
        assert touches_head(HEAD4, [("aa", "ASSET#99")], [])
        assert touches_head(HEAD4, [("d", "ASSET#0")], [])  # ties on the order key go by ref key
        assert touches_head(HEAD4, [], ["ASSET#3"])
        assert touches_head(HEAD4, [("zz", "ASSET#2")], [])  # a head item moved away

    def test_a_short_head_is_always_touched(self):
        assert touches_head(HEAD4[:3], [("z", "ASSET#99")], [])

    def test_nothing_changed(self):
        assert not touches_head(HEAD4, [], [])


class FakeSource:
    def __init__(self, head):
        self.rows = list(head)
        self.reads = 0

    def head(self, tenant_id, collection_id, limit):
        self.reads += 1
        return sorted(self.rows)[:limit]


class FakeStore:
    def __init__(self, stored=None):
        self.writes: list[list[str]] = []
        self.stored = stored

    def get_auto_cover(self, collection_id):
        return self.stored

    def set_auto_cover(self, collection_id, refs):
        self.writes.append(refs)
        return True


class TestRecomputer:
    def test_it_writes_the_new_head_when_the_head_changed(self):
        store = FakeStore()
        AutoCoverRecomputer(FakeSource(HEAD4), store).refresh("t", C, upserted=[("0", "ASSET#new")])
        assert store.writes == [["ASSET#new", "ASSET#1", "ASSET#2", "ASSET#3"]]

    def test_it_writes_nothing_for_an_add_behind_the_head(self):
        store = FakeStore()
        AutoCoverRecomputer(FakeSource([*HEAD4, ("e", "ASSET#5")]), store).refresh(
            "t", C, upserted=[("z", "ASSET#99")]
        )
        assert store.writes == []

    def test_it_writes_nothing_when_the_result_equals_the_stored_cover(self):
        store = FakeStore(stored=["ASSET#1", "ASSET#2", "ASSET#3", "ASSET#4"])
        AutoCoverRecomputer(FakeSource([*HEAD4, ("e", "ASSET#5")]), store).refresh(
            "t", C, removed=["ASSET#5"]
        )
        assert store.writes == []

    def test_an_empty_change_does_not_even_read_the_index(self):
        source = FakeSource(HEAD4)
        AutoCoverRecomputer(source, FakeStore()).refresh("t", C)
        assert source.reads == 0

    def test_a_failure_is_swallowed(self):
        class Broken:
            def head(self, *args):
                raise RuntimeError("index down")

        AutoCoverRecomputer(Broken(), FakeStore()).refresh("t", C, removed=["ASSET#1"])

    def test_it_empties_the_cover_when_the_last_item_leaves(self):
        store = FakeStore()
        AutoCoverRecomputer(FakeSource([("a", "ASSET#1")]), store).refresh(
            "t", C, removed=["ASSET#1"]
        )
        assert store.writes == [[]]


@pytest.fixture
def world(dynamodb, clock):
    w = World(dynamodb, clock)
    w.create(C)
    # ``World`` builds the service without the cover; wire the one the container builds.
    w.service._auto_cover = AutoCoverRecomputer(SearcherHead(w.searcher), w.collections)  # noqa: SLF001
    return w


def auto(world) -> list[str]:
    return world.collections.get(C).auto_cover


class TestItemsServiceHook:
    def test_adds_fill_the_cover_with_the_first_four_in_order(self, world):
        world.service.add_items(caller(OWNER), C, [asset(f"a{i}") for i in range(6)])
        assert auto(world) == [asset_key(f"a{i}") for i in range(4)]

    def test_an_add_behind_the_head_writes_nothing(self, world, monkeypatch):
        world.service.add_items(caller(OWNER), C, [asset(f"a{i}") for i in range(4)])
        writes = []
        monkeypatch.setattr(
            world.collections, "set_auto_cover", lambda *a: writes.append(a) or True
        )
        world.service.add_items(caller(OWNER), C, [asset("late")])
        assert writes == []
        assert auto(world) == [asset_key(f"a{i}") for i in range(4)]

    def test_removing_a_head_item_pulls_the_fifth_in(self, world):
        world.service.add_items(caller(OWNER), C, [asset(f"a{i}") for i in range(5)])
        world.service.remove_items(caller(OWNER), C, [asset_key("a1")])
        assert auto(world) == [asset_key(n) for n in ("a0", "a2", "a3", "a4")]

    def test_moving_an_item_to_the_front_reorders_the_cover(self, world):
        world.service.add_items(caller(OWNER), C, [asset(f"a{i}") for i in range(6)])
        world.service.move_item(
            caller(OWNER), C, asset_key("a5"), after=None, before=asset_key("a0")
        )
        assert auto(world) == [asset_key(n) for n in ("a5", "a0", "a1", "a2")]

    def test_a_cover_write_never_fails_the_item_write(self, world, monkeypatch):
        def boom(*args):
            raise RuntimeError("table throttled")

        monkeypatch.setattr(world.collections, "set_auto_cover", boom)
        outcome = world.service.add_items(caller(OWNER), C, [asset("a1")])
        assert outcome.results[0].status == "added"

    def test_a_denied_write_does_not_touch_the_cover(self, world):
        from shared_utilities.exceptions import MediaLakeError

        with pytest.raises(MediaLakeError):
            world.service.add_items(caller("u-stranger"), C, [asset("x")])
        assert auto(world) == []

    def test_the_hook_is_optional(self, dynamodb, clock):
        w = World(dynamodb, clock)
        w.create(C)
        w.service.add_items(caller(OWNER), C, [asset("a1")])
        assert w.collections.get(C).auto_cover == []
