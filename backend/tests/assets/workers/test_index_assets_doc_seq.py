"""The asset indexer orders rebuilds with doc_seq as the OpenSearch external version."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


def _tree(status="active"):
    return [
        {
            "entity_type": "asset_core",
            "tenant_id": "default",
            "asset_id": "a1",
            "title": "Clip",
            "asset_type": "video",
            "status": status,
            "rev": 4,
            "holds": {"h1": {"kind": "legal"}},
            "lifecycle": {"at": "2026-11-12T00:00:00Z"},
        },
    ]


@patch("workers.index_assets.logic.entity_links_for_asset", return_value=None)
@patch("workers.index_assets.logic.build_namespace_metadata", return_value={})
@patch("workers.index_assets.logic._repository")
def test_the_sequence_is_allocated_before_the_read_and_written_as_the_version(
    mock_repo, _meta, _links
):
    from workers.index_assets import logic

    calls = []
    mock_repo.next_doc_seq.side_effect = lambda *_: calls.append("seq") or 7
    mock_repo.get_asset_tree.side_effect = lambda *_: calls.append("read") or _tree()
    client = MagicMock()
    with patch("workers.index_assets.search_gateway._get_client", return_value=client):
        logic.process_event("e1", "default", "AssetStatusChanged", {"asset_id": "a1"})

    assert calls == ["seq", "read"]
    kwargs = client.index.call_args.kwargs
    assert kwargs["version"] == 7 and kwargs["version_type"] == "external"
    body = kwargs["body"]
    assert body["doc_seq"] == 7
    assert (body["rev"], body["hold_count"], body["status"]) == (4, 1, "active")
    assert "sensitivity" not in body


@patch("workers.index_assets.logic.entity_links_for_asset", return_value=None)
@patch("workers.index_assets.logic.build_namespace_metadata", return_value={})
@patch("workers.index_assets.logic._repository")
def test_a_stale_rebuild_is_dropped_not_retried(mock_repo, _meta, _links):
    from workers.index_assets import logic, search_gateway

    class Conflict(Exception):
        status_code = 409

    mock_repo.next_doc_seq.return_value = 3
    mock_repo.get_asset_tree.return_value = _tree()
    client = MagicMock()
    client.index.side_effect = Conflict("version_conflict_engine_exception")
    with patch.object(search_gateway, "_get_client", return_value=client):
        logic.process_event("e1", "default", "AssetUpdated", {"asset_id": "a1"})  # no raise


@patch("workers.index_assets.logic._repository")
def test_a_purging_asset_is_not_indexed(mock_repo):
    from workers.index_assets import logic

    mock_repo.next_doc_seq.return_value = 9
    mock_repo.get_asset_tree.return_value = _tree(status="purging")
    client = MagicMock()
    with patch("workers.index_assets.search_gateway._get_client", return_value=client):
        logic.process_event("e1", "default", "AssetStatusChanged", {"asset_id": "a1"})
    client.index.assert_not_called()
