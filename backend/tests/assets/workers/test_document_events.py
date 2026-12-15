"""Every writer of an asset search document announces it (``DocumentIndexed``/``Deleted``).

The audit is ``openwiki/records/specs/collections-redesign/audit-document-writers.md``.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

pytest_plugins = ["tests._support.document_events"]

TENANT = "default"


def _tree():
    return [
        {
            "entity_type": "asset_core",
            "tenant_id": TENANT,
            "asset_id": "a1",
            "title": "Clip",
            "asset_type": "video",
            "status": "active",
            "rev": 4,
        },
    ]


@patch("workers.index_assets.logic.entity_links_for_asset", return_value=None)
@patch("workers.index_assets.logic.build_namespace_metadata", return_value={})
@patch("workers.index_assets.logic._repository")
def test_an_indexed_asset_is_announced_with_the_sequence_it_was_written_under(
    repo, _meta, _links, published
):
    from workers.index_assets import logic

    repo.next_doc_seq.return_value = 7
    repo.get_asset_tree.return_value = _tree()
    with patch("workers.index_assets.search_gateway._get_client", return_value=MagicMock()):
        logic.process_event("e1", TENANT, "AssetStatusChanged", {"asset_id": "a1"})

    assert [(e["source"], e["detail-type"]) for e in published] == [
        ("media-lake.assets", "DocumentIndexed")
    ]
    detail = published[0]["detail"]
    assert (detail["tenant_id"], detail["kind"], detail["id"], detail["docSeq"]) == (
        TENANT,
        "asset",
        "a1",
        7,
    )


@patch("workers.index_assets.logic.entity_links_for_asset", return_value=None)
@patch("workers.index_assets.logic.build_namespace_metadata", return_value={})
@patch("workers.index_assets.logic._repository")
def test_an_entity_event_reindex_of_a_linked_asset_is_announced_too(repo, _meta, _links, published):
    from workers.index_assets import logic

    repo.next_doc_seq.return_value = 2
    repo.get_asset_tree.return_value = _tree()
    with (
        patch.object(logic, "assets_linked_to_entity", return_value={"a1"}),
        patch("workers.index_assets.search_gateway._get_client", return_value=MagicMock()),
    ):
        logic.process_event(
            "e1", TENANT, "EntityMerged", {"merged_entity_id": "m", "canonical_entity_id": "c"}
        )

    assert [e["detail"]["id"] for e in published] == ["a1"]


@patch("workers.index_assets.logic.entity_links_for_asset", return_value=None)
@patch("workers.index_assets.logic.build_namespace_metadata", return_value={})
@patch("workers.index_assets.logic._repository")
def test_a_stale_rebuild_is_not_announced(repo, _meta, _links, published):
    from workers.index_assets import logic

    class Conflict(Exception):
        status_code = 409

    repo.next_doc_seq.return_value = 3
    repo.get_asset_tree.return_value = _tree()
    client = MagicMock()
    client.index.side_effect = Conflict("version_conflict_engine_exception")
    with patch("workers.index_assets.search_gateway._get_client", return_value=client):
        logic.process_event("e1", TENANT, "AssetUpdated", {"asset_id": "a1"})

    assert published == []


@patch("workers.index_assets.logic._repository")
def test_a_purging_asset_that_is_not_indexed_is_not_announced(repo, published):
    from workers.index_assets import logic

    repo.next_doc_seq.return_value = 9
    tree = _tree()
    tree[0]["status"] = "purging"
    repo.get_asset_tree.return_value = tree
    logic.process_event("e1", TENANT, "AssetStatusChanged", {"asset_id": "a1"})
    assert published == []


@patch("workers.index_assets.logic._repository")
def test_a_purged_asset_is_announced_as_deleted_after_its_last_sequence(repo, published):
    from workers.index_assets import logic

    repo.current_doc_seq.return_value = 7
    client = MagicMock()
    with patch("workers.index_assets.search_gateway._get_client", return_value=client):
        with patch(
            "workers.index_assets.search_gateway.content_indexes.delete_by_query",
            return_value={"deleted": 1},
        ):
            logic.process_event("e1", TENANT, "AssetPermanentlyDeleted", {"asset_id": "a1"})

    assert [(e["source"], e["detail-type"]) for e in published] == [
        ("media-lake.assets", "DocumentDeleted")
    ]
    detail = published[0]["detail"]
    assert (detail["kind"], detail["id"], detail["docSeq"]) == ("asset", "a1", 8)
    repo.next_doc_seq.assert_not_called()  # a delete never recreates the SEQ row


@patch("workers.index_assets.logic._repository")
def test_a_delete_with_no_sequence_row_is_announced_from_one(repo, published):
    from workers.index_assets import logic

    repo.current_doc_seq.return_value = None
    with (
        patch(
            "workers.index_assets.search_gateway.content_indexes.delete_by_query", return_value={}
        ),
        patch("workers.index_assets.search_gateway._get_client", return_value=MagicMock()),
    ):
        logic.process_event("e1", TENANT, "AssetPermanentlyDeleted", {"asset_id": "a1"})
    assert published[0]["detail"]["docSeq"] == 1
