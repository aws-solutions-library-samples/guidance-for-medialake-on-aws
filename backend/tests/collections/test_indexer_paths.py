"""The indexer's handling of a move: item documents follow their collection's ``path``.

Rows come from the real repositories (see ``stream_support``), so ``path`` and ``path_version``
are the attributes a real move changes.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from infra.index_writer import IndexWriter
from infra.stream_indexer import process_batch

from .stream_support import COLL, ITEMS, FakeOpenSearch, World, asset, record, seq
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
def other_world(dynamodb, clock) -> World:
    return World(dynamodb, clock, tenant="tenant-2")


@pytest.fixture
def seeded(world, other_world, writer):
    world.create("r")
    world.create("q")
    world.create("z")
    world.create("c1", parent="r")
    world.create("c2", parent="r")
    other_world.create("x")
    other_world.create("c1", parent="x")
    world.add_item("c1", asset("a1"))
    world.add_item("c1", asset("a2"))
    world.add_item("c2", asset("a1"))
    other_world.add_item("c1", asset("a1"))
    rows = [
        *(record(world.core_row(c)) for c in ("r", "q", "z", "c1", "c2")),
        *(record(other_world.core_row(c)) for c in ("x", "c1")),
        record(world.item_row("c1", "ASSET#a1")),
        record(world.item_row("c1", "ASSET#a2")),
        record(world.item_row("c2", "ASSET#a1")),
        record(other_world.item_row("c1", "ASSET#a1")),
    ]
    assert process_batch(rows, writer).failed == []


@pytest.mark.usefixtures("seeded")
class TestPathChange:
    def test_a_move_rewrites_the_path_of_that_collections_items_only(
        self, world, os_client, writer
    ):
        out = process_batch([world.move("c1", "q")], writer)
        assert out.failed == [] and out.path_rewrites == 1
        assert os_client.core(T, "c1")["path"] == ["q"]
        assert os_client.core(T, "c1")["pathVersion"] == 1
        assert os_client.item(T, "c1", "ASSET#a1")["path"] == ["q"]
        assert os_client.item(T, "c1", "ASSET#a2")["path"] == ["q"]
        assert os_client.item(T, "c2", "ASSET#a1")["path"] == ["r"]
        assert os_client.item("tenant-2", "c1", "ASSET#a1")["path"] == ["x"]

    def test_the_rewrite_is_bounded_by_tenant_and_collection(self, world, os_client, writer):
        process_batch([world.move("c1", "q")], writer)
        (call,) = os_client.update_calls
        assert call["index"] == ITEMS and call["routing"] == T
        assert call["body"]["query"]["bool"]["filter"] == [
            {"term": {"tenantId": T}},
            {"term": {"collectionId": "c1"}},
        ]
        assert call["conflicts"] == "proceed" and call["wait_for_completion"] is True

    def test_an_unmoved_update_does_not_fan_out(self, world, os_client, writer):
        process_batch([world.rename("c1", "renamed")], writer)
        assert os_client.update_calls == []

    def test_an_insert_does_not_fan_out(self, world, os_client, writer):
        process_batch([world.create("fresh")], writer)
        assert os_client.update_calls == []

    def test_a_stale_move_does_not_overwrite_the_newer_path(self, world, os_client, writer):
        first = world.move("c1", "q")
        second = world.move("c1", "z")
        process_batch([second], writer)
        out = process_batch([first], writer)
        assert out.stale == 1
        assert os_client.item(T, "c1", "ASSET#a1")["path"] == ["z"]

    def test_two_moves_in_a_batch_end_on_the_last_path(self, world, os_client, writer):
        first = world.move("c1", "q")
        second = world.move("c1", "z")
        out = process_batch([first, second], writer)
        assert out.failed == [] and len(os_client.update_calls) == 1
        assert os_client.item(T, "c1", "ASSET#a1")["path"] == ["z"]

    def test_an_item_written_after_a_move_in_the_batch_gets_the_new_path(
        self, world, os_client, writer
    ):
        move = world.move("c1", "q")
        add = world.add_item("c1", asset("a3"))
        assert process_batch([move, add], writer).failed == []
        assert os_client.item(T, "c1", "ASSET#a3")["path"] == ["q"]

    def test_a_failed_rewrite_reports_the_core_record_so_it_replays(self, world, os_client, writer):
        os_client.fail_update_by_query = True
        move = world.move("c1", "q")
        assert process_batch([move], writer).failed == [seq(move)]
        assert os_client.item(T, "c1", "ASSET#a1")["path"] == ["r"]
        # The replay's core write is a no-op (same version), and it still finishes the rewrite.
        os_client.fail_update_by_query = False
        assert process_batch([move], writer).failed == []
        assert os_client.item(T, "c1", "ASSET#a1")["path"] == ["q"]

    def test_a_failed_core_write_does_not_fan_out(self, world, os_client, writer):
        os_client.fail_ids[f"{T}#c1"] = 503
        move = world.move("c1", "q")
        assert process_batch([move], writer).failed == [seq(move)]
        assert os_client.update_calls == []

    def test_a_descendant_rewritten_by_the_path_rewrite_worker_moves_its_item_documents(
        self, world, os_client, writer
    ):
        world.create("kid", parent="c1")
        world.add_item("kid", asset("k1"))
        process_batch(
            [record(world.core_row("kid")), record(world.item_row("kid", "ASSET#k1"))], writer
        )
        old = world.core_row("kid")
        world.collections.rewrite_path(
            "kid",
            expected=world.collections.require("kid"),
            path=["q", "c1"],
            path_version=4,
            updated_by="sys",
        )
        out = process_batch([record(world.core_row("kid"), old)], writer)
        assert out.failed == [] and out.path_rewrites == 1
        assert os_client.core(T, "kid")["path"] == ["q", "c1"]
        assert os_client.core(T, "kid")["pathVersion"] == 4
        assert os_client.item(T, "kid", "ASSET#k1")["path"] == ["q", "c1"]


class _Context:
    function_name = "collections-indexer"
    memory_limit_in_mb = 128
    invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:collections-indexer"
    aws_request_id = "req-1"


class TestHandler:
    def test_the_handler_returns_item_failures_and_emits_metrics(
        self, monkeypatch, world, os_client, writer
    ):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "collections-indexer")
        path = _src / "workers" / "indexer" / "handler.py"
        spec = importlib.util.spec_from_file_location("_collections_indexer_handler", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        monkeypatch.setattr(module, "_get_writer", lambda: writer)
        os_client.fail_ids[f"{T}#bad"] = 500
        good, bad = world.create("good"), world.create("bad")
        result = module.handler({"Records": [good, bad]}, _Context())
        assert result == {"batchItemFailures": [{"itemIdentifier": seq(bad)}]}
        assert os_client.core(T, "good")
