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


@patch("workers.index_assets.logic._repository")
def test_an_asset_with_no_rows_does_not_keep_the_sequence_it_was_allocated(mock_repo):
    from workers.index_assets import logic

    mock_repo.next_doc_seq.return_value = 2
    mock_repo.get_asset_tree.return_value = []
    logic.process_event("e1", "default", "AssetUpdated", {"asset_id": "a1"})
    mock_repo.discard_doc_seq.assert_called_once_with("default", "a1")


@patch("workers.index_assets.logic.entity_links_for_asset", return_value=None)
@patch("workers.index_assets.logic.build_namespace_metadata", return_value={})
@patch("workers.index_assets.logic._repository")
def test_a_late_event_for_an_erased_tenant_is_a_quiet_no_op(mock_repo, _meta, _links):
    from workers.index_assets import logic

    mock_repo.next_doc_seq.return_value = 3
    mock_repo.tenant_erasing.return_value = False
    mock_repo.get_asset_tree.side_effect = [_tree(), []]  # rows gone by the re-check
    client = MagicMock()
    client.index.side_effect = RuntimeError("index_not_found_exception")
    with patch("workers.index_assets.search_gateway._get_client", return_value=client):
        logic.process_event("e1", "default", "AssetStatusChanged", {"asset_id": "a1"})
    mock_repo.discard_doc_seq.assert_called_once_with("default", "a1")


@patch("workers.index_assets.logic.entity_links_for_asset", return_value=None)
@patch("workers.index_assets.logic.build_namespace_metadata", return_value={})
@patch("workers.index_assets.logic._repository")
def test_a_missing_index_with_the_asset_still_present_keeps_failing(mock_repo, _meta, _links):
    import pytest
    from workers.index_assets import logic

    mock_repo.next_doc_seq.return_value = 3
    mock_repo.tenant_erasing.return_value = False
    mock_repo.get_asset_tree.side_effect = lambda *_: _tree()
    client = MagicMock()
    client.index.side_effect = RuntimeError("index_not_found_exception")
    with patch("workers.index_assets.search_gateway._get_client", return_value=client):
        with pytest.raises(RuntimeError):
            logic.process_event("e1", "default", "AssetStatusChanged", {"asset_id": "a1"})
    mock_repo.discard_doc_seq.assert_not_called()


@patch("workers.index_assets.logic.entity_links_for_asset", return_value=None)
@patch("workers.index_assets.logic.build_namespace_metadata", return_value={})
@patch("workers.index_assets.logic._repository")
def test_a_missing_index_while_the_erasure_runs_drops_the_event_with_rows_present(
    mock_repo, _meta, _links
):
    from workers.index_assets import logic

    mock_repo.next_doc_seq.return_value = 3
    mock_repo.tenant_erasing.return_value = True
    mock_repo.get_asset_tree.side_effect = lambda *_: _tree()  # the rows still exist
    client = MagicMock()
    client.index.side_effect = RuntimeError("index_not_found_exception")
    with patch("workers.index_assets.search_gateway._get_client", return_value=client):
        logic.process_event("e1", "default", "AssetStatusChanged", {"asset_id": "a1"})
    mock_repo.discard_doc_seq.assert_called_once_with("default", "a1")
