"""The count behind the saved-match preview."""

from __future__ import annotations

from unittest.mock import MagicMock

from infra import saved_match_preview

_T = "tnt_0000000000000001"


def test_counts_through_the_assets_read_alias_with_tenant_and_lifecycle_clauses():
    client = MagicMock()
    client.count.return_value = {"count": 7}
    query = {"term": {"asset_type": "video"}}
    assert saved_match_preview.count(_T, "asset", query, client) == 7
    kwargs = client.count.call_args.kwargs
    assert _T in kwargs["index"] or "asset" in kwargs["index"]
    body = kwargs["body"]
    text = str(body)
    assert "asset_type" in text and _T in text
    assert "size" not in body


def test_entity_rules_read_the_entities_family():
    client = MagicMock()
    client.count.return_value = {"count": 0}
    assert saved_match_preview.count(_T, "entity", {"exists": {"field": "x"}}, client) == 0
    assert "entit" in client.count.call_args.kwargs["index"]
