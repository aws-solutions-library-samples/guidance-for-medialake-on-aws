"""The path rewrite worker: rows from the real repositories (moto), candidates from a fake index.

The index is filled by the real indexer (``process_batch``) from the rows as they were *before*
the move, which is what the worker sees in production: documents that still hold the old paths.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import sys
import time
from pathlib import Path

import pytest
from domain.stream_events import classify
from infra import path_rewrite as pr
from infra.index_writer import IndexWriter
from infra.stream_indexer import process_batch

from .stream_support import COLL, ITEMS, FakeOpenSearch, World, record
from .support import TENANT

T = TENANT
_src = Path(__file__).resolve().parents[2] / "src" / "collections"


@pytest.fixture
def os_client() -> FakeOpenSearch:
    return FakeOpenSearch()


@pytest.fixture
def writer(os_client: FakeOpenSearch) -> IndexWriter:
    return IndexWriter(os_client, COLL, ITEMS)


@pytest.fixture
def world(dynamodb, clock) -> World:
    return World(dynamodb, clock)


@pytest.fixture
def index(os_client) -> pr.OpenSearchDescendants:
    return pr.OpenSearchDescendants(os_client, COLL, page_size=100)


def index_all(world: World, writer: IndexWriter, ids: list[str]) -> None:
    for start in range(0, len(ids), 200):
        batch = [record(world.core_row(i)) for i in ids[start : start + 200]]
        assert process_batch(batch, writer).failed == []


def paths(world: World, ids: list[str]) -> dict[str, list[str]]:
    return {i: world.collections.require(i).path for i in ids}


def three_levels(world: World, writer: IndexWriter) -> list[str]:
    """r > a > (a1 > a11, a2) and r > b; q and z are other roots. Indexed before any move."""
    world.create("r")
    world.create("q")
    world.create("z")
    world.create("a", parent="r")
    world.create("b", parent="r")
    world.create("a1", parent="a")
    world.create("a2", parent="a")
    world.create("a11", parent="a1")
    ids = ["r", "q", "z", "a", "b", "a1", "a2", "a11"]
    index_all(world, writer, ids)
    return ids


def run(world: World, index, collection_id: str, **kw) -> pr.RewriteResult:
    return pr.rewrite_descendants(world.collections, index, collection_id, **kw)


class TestRewrite:
    def test_a_three_level_subtree_follows_its_moved_root(self, world, writer, index):
        ids = three_levels(world, writer)
        world.move("a", "q")
        result = run(world, index, "a")
        assert result.complete and result.rewritten == 3
        assert paths(world, ids) == {
            "r": [],
            "q": [],
            "z": [],
            "a": ["q"],
            "b": ["r"],
            "a1": ["q", "a"],
            "a2": ["q", "a"],
            "a11": ["q", "a", "a1"],
        }

    def test_a_move_under_a_deep_parent_prefixes_the_whole_path(self, world, writer, index):
        ids = three_levels(world, writer)
        world.move("q", "a2")  # q: path [r, a, a2]; q has no descendants yet
        world.create("q1", parent="q")
        index_all(world, writer, ["q", "q1"])
        world.move("q", "z")
        result = run(world, index, "q")
        assert result.rewritten == 1
        assert world.collections.require("q1").path == ["z", "q"]
        assert paths(world, ids)["a11"] == ["r", "a", "a1"]

    def test_a_moved_root_to_the_top_drops_the_old_prefix(self, world, writer, index):
        three_levels(world, writer)
        world.move("a", None)
        run(world, index, "a")
        assert paths(world, ["a1", "a11"]) == {"a1": ["a"], "a11": ["a", "a1"]}

    def test_path_version_is_set_and_never_lowered(self, world, writer, index):
        three_levels(world, writer)
        for _ in range(3):  # a1 moves itself three times, ending where it started
            world.move("a1", "b")
            world.move("a1", "a")
        before = world.collections.require("a1").path_version
        world.move("a", "q")
        run(world, index, "a")
        a1 = world.collections.require("a1")
        assert a1.path == ["q", "a"]
        assert a1.path_version == max(before, world.collections.require("a").path_version)
        assert world.collections.require("a2").path_version == 1

    def test_a_descendant_with_more_own_moves_than_its_ancestor_is_still_rewritten(
        self, world, writer, index
    ):
        three_levels(world, writer)
        for _ in range(5):
            world.move("a1", "b")
            world.move("a1", "a")
        index_all(world, writer, ["a1"])
        world.move("a", "q")  # path_version 1 < a1's 10
        run(world, index, "a")
        assert world.collections.require("a1").path == ["q", "a"]

    def test_the_rewritten_row_is_an_access_change_and_never_a_second_move(
        self, world, writer, index
    ):
        three_levels(world, writer)
        world.move("a", "q")
        old = world.core_row("a2")
        run(world, index, "a")
        events = classify(record(world.core_row("a2"), old)).events
        assert [e.detail_type for e in events] == ["CollectionAccessChanged"]

    def test_collections_outside_the_subtree_and_other_tenants_are_untouched(
        self, world, dynamodb, clock, writer, index
    ):
        three_levels(world, writer)
        other = World(dynamodb, clock, tenant="tenant-2")
        other.create("a")  # the same id in another tenant
        other.create("kid", parent="a")
        index_all(other, writer, ["a", "kid"])
        world.move("a", "q")
        run(world, index, "a")
        assert other.collections.require("kid").path == ["a"]
        assert world.collections.require("b").path == ["r"]
        assert all(
            c["body"]["query"]["bool"]["filter"][0] == {"term": {"tenantId": T}}
            for c in writer._client.search_calls
        )

    def test_a_soft_deleted_descendant_is_rewritten_too(self, world, writer, index):
        three_levels(world, writer)
        world.collections.soft_delete("a2", deleted_by="u")
        index_all(world, writer, ["a2"])
        world.move("a", "q")
        run(world, index, "a")
        assert world.collections.require("a2").path == ["q", "a"]


class TestDepthGuard:
    """The move-time depth check reads a lagging index; the worker re-checks each new path."""

    @pytest.fixture(autouse=True)
    def _shallow(self, monkeypatch):
        monkeypatch.setattr(pr, "MAX_PATH_DEPTH", 3)  # a path of 3 or more ids is too deep

    def test_a_descendant_whose_new_path_is_too_deep_keeps_its_old_path_and_is_flagged(
        self, world, writer, index
    ):
        three_levels(world, writer)
        world.move("a", "q")
        result = run(world, index, "a")
        assert result.complete  # a blocked branch is a final state, not a retry
        assert result.blocked == ["a11"] and result.rewritten == 2
        a11 = world.collections.require("a11")
        assert a11.path == ["r", "a", "a1"]  # untouched: the OLD path
        assert a11.path_rewrite_blocked is True
        assert world.collections.require("a1").path == ["q", "a"]
        assert world.collections.require("a1").path_rewrite_blocked is None

    def test_a_replay_changes_nothing_more(self, world, writer, index):
        three_levels(world, writer)
        world.move("a", "q")
        run(world, index, "a")
        version = world.collections.require("a11").version
        again = run(world, index, "a")
        assert again.blocked == ["a11"] and again.rewritten == 0
        assert world.collections.require("a11").version == version

    def test_a_later_shallower_move_rewrites_the_row_and_clears_the_flag(
        self, world, writer, index
    ):
        three_levels(world, writer)
        world.move("a", "q")
        run(world, index, "a")
        world.move("a", None)  # a1 ["a"], a11 ["a", "a1"]: both under the limit
        result = run(world, index, "a")
        assert result.blocked == []
        a11 = world.collections.require("a11")
        assert a11.path == ["a", "a1"] and a11.path_rewrite_blocked is None

    def test_access_to_a_blocked_row_fails_closed_but_a_tenant_admin_can_repair_it(
        self, world, writer, index
    ):
        from datetime import UTC, datetime

        from domain.access import Caller, build_chain, decide

        three_levels(world, writer)
        world.move("a", "q")
        run(world, index, "a")
        a11 = world.collections.require("a11")
        rows = world.collections.get_many(a11.path)
        chain = build_chain(a11, rows)
        now = datetime(2026, 1, 1, tzinfo=UTC)
        owner = Caller(user_id=a11.owner.id, tenant_id=T, is_tenant_admin=False, team_roles={})
        admin = Caller(user_id="admin", tenant_id=T, is_tenant_admin=True, team_roles={})
        assert decide(owner, a11, chain, now).level == 0
        assert decide(admin, a11, chain, now).level > 0

    def test_the_relay_event_carries_the_flag(self, world, writer, index):

        three_levels(world, writer)
        world.move("a", "q")
        run(world, index, "a")
        a11 = world.collections.require("a11")
        from domain import events as ev

        event = ev.collection_access_changed(
            ev.Stamp(tenant_id=T, collection_id="a11", timestamp="t", row_key="k"),
            version=a11.version,
            status="active",
            owner=a11.owner.model_dump(mode="json"),
            parent_id=a11.parent_id,
            path=a11.path,
            path_version=a11.path_version,
            inherit=a11.inherit,
            grants={},
            path_rewrite_blocked=a11.path_rewrite_blocked is True,
        )
        assert event.detail["pathRewriteBlocked"] is True
        clear = ev.collection_access_changed(
            ev.Stamp(tenant_id=T, collection_id="a1", timestamp="t", row_key="k"),
            version=1,
            status="active",
            owner=a11.owner.model_dump(mode="json"),
            parent_id="a",
            path=["q", "a"],
            path_version=1,
            inherit=True,
            grants={},
        )
        assert "pathRewriteBlocked" not in clear.detail


class TestOrderingAndReplay:
    def test_a_replay_changes_nothing(self, world, writer, index):
        ids = three_levels(world, writer)
        world.move("a", "q")
        first = run(world, index, "a")
        snapshot = {i: world.collections.require(i).version for i in ids}
        second = run(world, index, "a")
        assert first.rewritten == 3 and second.rewritten == 0 and second.skipped == 3
        assert {i: world.collections.require(i).version for i in ids} == snapshot

    def test_two_moves_then_both_messages_converge_on_the_latest(self, world, writer, index):
        three_levels(world, writer)
        world.move("a", "q")
        world.move("a", "z")
        run(world, index, "a")  # the message of the first move reads the table: the latest
        again = run(world, index, "a")  # the message of the second move
        assert again.rewritten == 0
        assert paths(world, ["a1", "a11"]) == {"a1": ["z", "a"], "a11": ["z", "a", "a1"]}

    def test_a_worker_holding_the_position_before_a_second_move_cannot_write_it(
        self, world, writer
    ):
        three_levels(world, writer)
        world.move("a", "q")
        stale_moved = world.collections.require("a")
        world.move("a", "z")
        row = world.collections.require("a1")
        assert pr._rewrite_one(world.collections, stale_moved, row) == "stale"
        assert world.collections.require("a1").path == ["r", "a"]  # untouched

    def test_a_second_move_during_the_pass_is_finished_by_a_new_pass(self, world, writer, index):
        three_levels(world, writer)
        world.move("a", "q")
        calls = {"n": 0}
        original = world.collections.rewrite_path

        def move_again_once(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                world.move("a", "z")
            return original(*args, **kwargs)

        world.collections.rewrite_path = move_again_once
        result = run(world, index, "a")
        assert result.complete and result.passes == 2
        assert paths(world, ["a1", "a2", "a11"]) == {
            "a1": ["z", "a"],
            "a2": ["z", "a"],
            "a11": ["z", "a", "a1"],
        }

    def test_a_pass_that_never_settles_is_reported_incomplete(self, world, writer, index):
        three_levels(world, writer)
        world.move("a", "q")
        targets = itertools.cycle(["z", "q"])
        original = world.collections.rewrite_path

        def keep_moving(*args, **kwargs):
            world.move("a", next(targets))
            return original(*args, **kwargs)

        world.collections.rewrite_path = keep_moving
        assert run(world, index, "a").unsettled


class TestMidRewriteChanges:
    def test_a_descendant_moved_elsewhere_after_the_index_page_is_skipped(
        self, world, writer, index
    ):
        three_levels(world, writer)
        world.move("a", "q")
        world.move("a2", "b")  # a2 left the subtree; its index document still says [r, a]
        result = run(world, index, "a")
        assert result.complete
        assert world.collections.require("a2").path == ["r", "b"]
        assert world.collections.require("a1").path == ["q", "a"]

    def test_a_descendant_moved_between_the_read_and_the_write_is_left_alone(
        self, world, writer, index
    ):
        three_levels(world, writer)
        world.move("a", "q")
        original = world.collections.rewrite_path
        moved_once = []

        def move_a2_first(collection_id, **kwargs):
            if collection_id == "a2" and not moved_once:
                moved_once.append(1)
                world.move("a2", "b")
            return original(collection_id, **kwargs)

        world.collections.rewrite_path = move_a2_first
        result = run(world, index, "a")
        assert result.complete and moved_once
        assert world.collections.require("a2").path == ["r", "b"]
        assert world.collections.require("a2").parent_id == "b"
        assert world.collections.require("a1").path == ["q", "a"]

    def test_a_descendant_renamed_between_the_read_and_the_write_is_still_rewritten(
        self, world, writer, index
    ):
        three_levels(world, writer)
        world.move("a", "q")
        original = world.collections.rewrite_path
        renamed = []

        def rename_first(collection_id, **kwargs):
            if collection_id == "a2" and not renamed:
                renamed.append(1)
                world.rename("a2", "new name")
            return original(collection_id, **kwargs)

        world.collections.rewrite_path = rename_first
        result = run(world, index, "a")
        a2 = world.collections.require("a2")
        assert result.complete and a2.path == ["q", "a"] and a2.name == "new name"

    def test_a_purged_descendant_is_skipped(self, world, writer, index):
        three_levels(world, writer)
        world.move("a", "q")
        world.collections.soft_delete("a2", deleted_by="u")
        world.collections.hard_delete("a2")
        result = run(world, index, "a")
        assert result.complete and result.rewritten == 2

    def test_a_purged_moved_collection_is_nothing_to_do(self, world, writer, index):
        three_levels(world, writer)
        world.collections.soft_delete("a", deleted_by="u")
        world.collections.hard_delete("a")
        assert run(world, index, "a").moved_missing


class TestFailureAndRetry:
    def test_a_failing_descendant_is_reported_and_the_rest_are_done(self, world, writer, index):
        three_levels(world, writer)
        world.move("a", "q")
        original = world.collections.rewrite_path
        failing = {"on": True}

        def flaky(collection_id, **kwargs):
            if collection_id == "a1" and failing["on"]:
                raise ConnectionError("throttled")
            return original(collection_id, **kwargs)

        world.collections.rewrite_path = flaky
        first = run(world, index, "a")
        assert first.failed == ["a1"] and not first.complete and first.rewritten == 2
        assert world.collections.require("a1").path == ["r", "a"]
        failing["on"] = False
        second = run(world, index, "a")
        assert second.complete and second.rewritten == 1 and second.skipped == 2
        assert world.collections.require("a11").path == ["q", "a", "a1"]

    def test_an_index_failure_raises_so_the_message_retries(self, world, writer, os_client, index):
        three_levels(world, writer)
        world.move("a", "q")
        os_client.fail_search = True
        with pytest.raises(ConnectionError):
            run(world, index, "a")

    def test_a_pass_out_of_time_raises_after_keeping_what_it_did(self, world, writer, index):
        three_levels(world, writer)
        world.move("a", "q")
        with pytest.raises(pr.DeadlineExceeded):
            run(world, index, "a", deadline=-1.0, clock=lambda: 0.0)
        assert run(world, index, "a").complete


class TestScale:
    def test_a_thousand_node_subtree_is_rewritten_in_pages_without_a_scan(
        self, world, writer, os_client, index
    ):
        world.create("top")
        world.create("dest")
        world.create("m", parent="top")
        ids = []
        for n in range(10):
            world.create(f"k{n}", parent="m")
            ids.append(f"k{n}")
            for j in range(99):
                world.create(f"k{n}-{j}", parent=f"k{n}")
                ids.append(f"k{n}-{j}")
        assert len(ids) == 1000
        index_all(world, writer, ["top", "dest", "m", *ids])
        world.move("m", "dest")
        # moto copies the whole table for every transaction it emulates, which makes a guarded run
        # quadratic in the table size (real DynamoDB does not). The guard has its own tests; the
        # scale run drops it so it measures paging, concurrency and the conditional writes.
        guarded = world.collections.rewrite_path
        world.collections.rewrite_path = lambda cid, **kw: guarded(cid, **{**kw, "guard": None})
        started = time.monotonic()
        result = run(world, index, "m")
        assert time.monotonic() - started < 120
        assert result.complete and result.rewritten == 1000 and result.pages == 10
        assert world.collections.require("k3-7").path == ["dest", "m", "k3"]
        assert world.collections.require("k9").path == ["dest", "m"]
        calls = [c["body"] for c in os_client.search_calls]
        assert all("search_after" not in b for b in calls[:1])
        assert all("search_after" in b for b in calls[1:])
        assert {c["routing"] for c in os_client.search_calls} == {T}
        # Nothing but the descendants of ``m`` was written.
        assert world.collections.require("top").version == 1

    def test_every_search_is_bounded_by_tenant_and_the_moved_id(
        self, world, writer, os_client, index
    ):
        three_levels(world, writer)
        world.move("a", "q")
        run(world, index, "a")
        for call in os_client.search_calls:
            assert call["body"]["query"]["bool"]["filter"] == [
                {"term": {"tenantId": T}},
                {"term": {"path": "a"}},
            ]
            assert call["index"] == COLL


class _Context:
    function_name = "collections-path-rewrite"
    memory_limit_in_mb = 128
    invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:collections-path-rewrite"
    aws_request_id = "req-1"

    def get_remaining_time_in_millis(self) -> int:
        return 300_000


def message(message_id: str, collection_id: str = "a", **detail) -> dict:
    body = {
        "detail-type": "CollectionMoved",
        "source": "media-lake.collections",
        "detail": {
            "event_id": f"evt-{message_id}",
            "tenant_id": T,
            "collection_id": collection_id,
            "old_parent_id": "r",
            "new_parent_id": "q",
            "pathVersion": 1,
            "timestamp": "2026-01-01T00:00:00Z",
            **detail,
        },
    }
    return {"messageId": message_id, "body": json.dumps(body)}


@pytest.fixture
def handler_module(monkeypatch, world, index):
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "collections-path-rewrite")
    path = _src / "workers" / "path_rewrite" / "handler.py"
    spec = importlib.util.spec_from_file_location("_collections_path_rewrite_handler", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_repository", lambda tenant_id: world.collections)
    monkeypatch.setattr(module, "_descendants", lambda: index)
    return module


class TestHandler:
    def test_a_batch_is_rewritten_and_acknowledged(self, handler_module, world, writer):
        three_levels(world, writer)
        world.move("a", "q")
        result = handler_module.handler({"Records": [message("m1"), message("m2")]}, _Context())
        assert result == {"batchItemFailures": []}
        assert world.collections.require("a11").path == ["q", "a", "a1"]

    def test_a_too_deep_branch_is_acknowledged_logged_and_counted(
        self, handler_module, world, writer, monkeypatch
    ):
        monkeypatch.setattr(pr, "MAX_PATH_DEPTH", 3)
        three_levels(world, writer)
        world.move("a", "q")
        result = handler_module.handler({"Records": [message("m1")]}, _Context())
        assert result == {"batchItemFailures": []}
        assert world.collections.require("a11").path_rewrite_blocked is True
        assert world.collections.require("a11").path == ["r", "a", "a1"]

    def test_an_unparseable_message_is_reported_not_dropped(self, handler_module, world, writer):
        three_levels(world, writer)
        bad = [
            {"messageId": "x1", "body": "not json"},
            {"messageId": "x2", "body": json.dumps({"detail-type": "Other", "detail": {}})},
            {
                "messageId": "x3",
                "body": json.dumps({"detail-type": "CollectionMoved", "detail": {}}),
            },
        ]
        result = handler_module.handler({"Records": bad}, _Context())
        assert result == {"batchItemFailures": [{"itemIdentifier": m} for m in ("x1", "x2", "x3")]}

    def test_only_the_incomplete_message_is_reported(self, handler_module, world, writer):
        three_levels(world, writer)
        world.create("c", parent="b")
        index_all(world, writer, ["c"])
        world.move("a", "q")
        world.move("b", "q")
        original = world.collections.rewrite_path

        def fail_for_c(collection_id, **kwargs):
            if collection_id == "c":
                raise ConnectionError("down")
            return original(collection_id, **kwargs)

        world.collections.rewrite_path = fail_for_c
        result = handler_module.handler(
            {"Records": [message("good", "a"), message("bad", "b")]}, _Context()
        )
        assert result == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
        assert world.collections.require("a11").path == ["q", "a", "a1"]

    def test_a_message_for_a_purged_collection_is_acknowledged(self, handler_module, world, writer):
        three_levels(world, writer)
        world.collections.soft_delete("a", deleted_by="u")
        world.collections.hard_delete("a")
        assert handler_module.handler({"Records": [message("m1")]}, _Context()) == {
            "batchItemFailures": []
        }

    def test_the_message_is_retried_to_completion_after_a_failure(
        self, handler_module, world, writer
    ):
        three_levels(world, writer)
        world.move("a", "q")
        original = world.collections.rewrite_path
        down = {"on": True}

        def flaky(collection_id, **kwargs):
            if down["on"] and collection_id == "a1":
                raise ConnectionError("down")
            return original(collection_id, **kwargs)

        world.collections.rewrite_path = flaky
        batch = {"Records": [message("m1")]}
        assert handler_module.handler(batch, _Context())["batchItemFailures"] == [
            {"itemIdentifier": "m1"}
        ]
        down["on"] = False
        assert handler_module.handler(batch, _Context()) == {"batchItemFailures": []}
        assert world.collections.require("a11").path == ["q", "a", "a1"]

    def test_the_lag_is_the_age_of_the_move(self):
        assert pr.seconds_since("2026-01-01T00:00:10Z", 1767225600.0 + 70.0) == 60.0
        assert pr.seconds_since("garbage", 1.0) is None
        assert pr.seconds_since(None, 1.0) is None
