"""GET /entities/{id}/relationships reports each entity endpoint's status.

A link to an entity in Trash reads "trashed", to a purged one "gone"; asset
endpoints get no display block, and a failed status read leaves the list intact.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from routes import relationships


def _row(rid, source, target, *, target_type="entity"):
    return {
        "relationship_id": rid,
        "relationship_type": "basedIn",
        "source_id": source,
        "target_id": target,
        "source_type": "entity",
        "target_type": target_type,
    }


@pytest.fixture
def repo(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(relationships, "_repository", fake)
    return fake


def _items(rows):
    return [relationships.RelationshipResponse.from_item(r).model_dump(by_alias=True) for r in rows]


def test_endpoint_status_active_trashed_gone(repo):
    rows = [_row("r1", "a", "live"), _row("r2", "a", "trash"), _row("r3", "a", "purged")]
    repo.batch_get.return_value = {
        "a": {"name": "A", "status": "active"},
        "live": {"name": "Live", "status": "active"},
        "trash": {"name": "Binned", "status": "deleted"},
        "purging": {"status": "purging"},
    }
    items = _items(rows)
    relationships._add_endpoint_display("t", rows, items)
    assert [i["targetDisplay"]["status"] for i in items] == ["active", "trashed", "gone"]
    assert items[1]["targetDisplay"]["name"] == "Binned"
    assert items[2]["targetDisplay"]["name"] is None
    assert all(i["sourceDisplay"]["status"] == "active" for i in items)
    repo.batch_get.assert_called_once_with("t", ["a", "live", "purged", "trash"])


def test_asset_endpoint_has_no_display(repo):
    rows = [_row("r1", "a", "asset-1", target_type="asset")]
    repo.batch_get.return_value = {"a": {"status": "active"}}
    items = _items(rows)
    relationships._add_endpoint_display("t", rows, items)
    assert "targetDisplay" not in items[0]
    assert items[0]["sourceDisplay"]["status"] == "active"


def test_status_read_failure_leaves_items_unchanged(repo):
    rows = [_row("r1", "a", "b")]
    repo.batch_get.side_effect = RuntimeError("dynamodb down")
    items = _items(rows)
    before = [dict(i) for i in items]
    relationships._add_endpoint_display("t", rows, items)
    assert items == before


def test_no_entity_endpoints_reads_nothing(repo):
    relationships._add_endpoint_display("t", [], [])
    repo.batch_get.assert_not_called()
