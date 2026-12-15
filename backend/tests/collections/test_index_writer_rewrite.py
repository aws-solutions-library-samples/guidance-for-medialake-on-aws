"""The item path rewrite must not ask OpenSearch for shard-level admin actions."""

from __future__ import annotations

from typing import Any

from infra.index_writer import IndexWriter


class _Client:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def update_by_query(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"failures": [], "timed_out": False}


def test_rewrite_item_paths_routes_to_tenant_and_does_not_slice() -> None:
    client = _Client()
    writer = IndexWriter(client, collections_index="c", items_index="i")

    assert writer.rewrite_item_paths("t1", "col_1", ["col_0", "col_1"]) is True

    (call,) = client.calls
    assert call["index"] == "i"
    assert call["routing"] == "t1"
    # slices="auto" needs indices:admin/shards/search_shards, which the writer role lacks.
    assert "slices" not in call
