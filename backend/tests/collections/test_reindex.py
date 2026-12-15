"""The reindex operator tool (``scripts/_collections_reindex.py``) against a real moto table.

The tool scans, so it lives in ``scripts/``. It reads the rows the repositories wrote through a
real DynamoDB client (typed attributes, real ``LastEvaluatedKey``), so the same snake_case rows
the stream indexer sees are the rows it projects.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import boto3
import pytest
from domain.models import Grant
from infra.index_writer import IndexWriter
from infra.stream_indexer import process_batch

from .stream_support import COLL, ITEMS, FakeOpenSearch, World, asset, record
from .support import TENANT

ROOT = Path(__file__).resolve().parents[3]
T = TENANT


def _load():
    path = ROOT / "scripts" / "_collections_reindex.py"
    spec = importlib.util.spec_from_file_location("_collections_reindex", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


reindex_module = _load()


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
def client(dynamodb):
    """A plain low-level client (typed attributes), as the operator script builds it."""
    return boto3.client("dynamodb", region_name="us-east-1")


def _run(client, writer, tenants=(T,), path=None, **kw):
    from .support import TABLE_NAME

    return reindex_module.reindex(
        client,
        writer,
        table=TABLE_NAME,
        tenants=tenants,
        checkpoint_path=path,
        sleep=lambda _s: None,
        **kw,
    )


class TestReindex:
    def _populate(self, world, other_world):
        world.create("r")
        world.create("c1", parent="r")
        world.create("c2")
        world.add_item("c1", asset("a1"))
        other_world.create("c1")
        other_world.add_item("c1", asset("a1"))
        # A rule row, a favorite and a grantee row share the table and must be skipped.
        world.collections.set_grant(
            "c1",
            Grant(grantee_kind="user", grantee_id="u2", level="viewer", granted_by="u1"),
            updated_by="u1",
        )

    def test_rebuilds_both_indexes_for_the_listed_tenants_only(
        self, world, other_world, client, os_client, writer
    ):
        self._populate(world, other_world)
        state = _run(client, writer, page_size=3)
        assert state.done and state.collections == 3 and state.items == 1
        item = os_client.item(T, "c1", "ASSET#a1")
        assert item["path"] == ["r"] and item["itemVersion"] == 1 and item["kind"] == "asset"
        assert os_client.core(T, "c1")["parentId"] == "r"
        assert os_client.core("tenant-2", "c1") is None
        assert os_client.item("tenant-2", "c1", "ASSET#a1") is None

    def test_documents_equal_the_ones_the_stream_indexer_writes(
        self, world, other_world, client, writer
    ):
        self._populate(world, other_world)
        _run(client, writer)
        rebuilt = {k: dict(v) for k, v in writer._client.docs.items()}
        stream = FakeOpenSearch()
        live = IndexWriter(stream, COLL, ITEMS)
        rows = [record(world.core_row(c)) for c in ("r", "c1", "c2")] + [
            record(world.item_row("c1", "ASSET#a1"))
        ]
        assert process_batch(rows, live).failed == []
        assert rebuilt == stream.docs

    def test_an_item_with_no_core_row_is_an_orphan(self, world, client, os_client, writer):
        world.create("c1")
        world.add_item("c1", asset())
        world.table.delete_item(Key={"PK": world.core_row("c1")["PK"], "SK": "META#CORE"})
        state = _run(client, writer)
        assert state.orphans == 1 and os_client.docs == {}

    def test_it_pages_with_the_page_size_and_never_filters_the_scan(
        self, world, other_world, client, os_client, writer, monkeypatch
    ):
        self._populate(world, other_world)
        calls = []
        real = client.scan

        def spy(**kw):
            assert "FilterExpression" not in kw
            calls.append(kw["Limit"])
            return real(**kw)

        monkeypatch.setattr(client, "scan", spy)
        state = _run(client, writer, page_size=2)
        assert state.done and set(calls) == {2} and len(calls) == state.pages > 1

    def test_resumes_from_the_checkpoint(self, world, client, os_client, writer, tmp_path):
        for n in range(6):
            world.create(f"c{n}")
        path = tmp_path / "cp.json"

        def stop_after_two(state):
            if state.pages == 2:
                raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            _run(client, writer, path=path, page_size=2, on_page=stop_after_two)
        assert len(os_client.docs) == 4
        state = _run(client, writer, path=path, page_size=2)
        assert state.done and len(os_client.docs) == 6

    def test_a_finished_checkpoint_does_nothing(self, world, client, os_client, writer, tmp_path):
        path = tmp_path / "cp.json"
        world.create("c1")
        _run(client, writer, path=path)
        world.create("later")
        assert _run(client, writer, path=path).done
        assert os_client.core(T, "later") is None

    def test_a_checkpoint_of_another_tenant_list_is_refused(self, client, writer, tmp_path):
        path = tmp_path / "cp.json"
        _run(client, writer, path=path)
        with pytest.raises(ValueError):
            _run(client, writer, tenants=(T, "t2"), path=path)

    def test_a_tenant_list_is_required(self, client, writer):
        with pytest.raises(ValueError):
            _run(client, writer, tenants=())

    def test_does_not_overwrite_a_newer_document_the_indexer_wrote(
        self, world, client, os_client, writer
    ):
        world.create("c1")
        old = record(world.core_row("c1"))
        world.rename("c1", "live")
        process_batch([record(world.core_row("c1"))], writer)
        process_batch([old], writer)
        _run(client, writer)
        assert os_client.core(T, "c1")["name"] == "live"

    def test_a_failed_document_is_retried_then_stops_the_run_on_that_page(
        self, world, client, os_client, writer, tmp_path
    ):
        world.create("c1")
        path = tmp_path / "cp.json"
        os_client.fail_ids[f"{T}#c1"] = 503
        with pytest.raises(reindex_module.ReindexError):
            _run(client, writer, path=path)
        assert os_client.bulk_calls == 4
        assert not path.exists()  # the page was not committed

    def test_a_transient_failure_succeeds_on_retry(self, world, client, os_client, writer):
        world.create("c1")
        calls = {"n": 0}
        real = os_client.bulk

        def flaky(body, refresh=False):
            calls["n"] += 1
            if calls["n"] == 1:
                os_client.fail_ids[f"{T}#c1"] = 429
            else:
                os_client.fail_ids.clear()
            return real(body, refresh)

        os_client.bulk = flaky
        assert _run(client, writer).done
        assert os_client.core(T, "c1")


def test_script_defaults_match_the_index_constants():
    constants = (ROOT / "infra" / "constants" / "_services" / "opensearch.py").read_text()
    script = (ROOT / "scripts" / "reindex-collections.py").read_text()
    for script_name, constant in (
        ("DEFAULT_COLLECTIONS_INDEX", "INDEX_COLLECTIONS"),
        ("DEFAULT_ITEMS_INDEX", "INDEX_COLLECTION_ITEMS"),
    ):
        value = re.search(rf'^    {constant} = "([^"]+)"', constants, re.M).group(1)
        assert f'{script_name} = "{value}"' in script


def test_the_tool_is_not_part_of_the_package():
    assert not (ROOT / "backend" / "src" / "collections" / "infra" / "reindex.py").exists()
