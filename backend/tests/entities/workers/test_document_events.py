"""Every writer of an entity search document announces it (``DocumentIndexed``/``Deleted``).

The audit is ``openwiki/records/specs/collections-redesign/audit-document-writers.md``.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

pytest_plugins = ["tests._support.document_events"]

TENANT = "default"
_CORE = {
    "entity_id": "e1",
    "tenant_id": TENANT,
    "entity_type_id": "person",
    "name": "Ada",
    "status": "active",
}


def _repo(item, *, seq=7, current=None):
    repo = MagicMock()
    repo.next_doc_seq.return_value = seq
    repo.current_doc_seq.return_value = current
    repo.get.side_effect = lambda *_a, **_k: dict(item) if item is not None else None
    return repo


def _run(logic, repo, client, *, event="EntityUpdated"):
    with (
        patch.object(logic, "_repository", repo),
        patch.object(logic, "_thumbnail_field_for", return_value=None),
        patch.object(logic, "_metadata_field_rows", return_value=[]),
        patch("workers.index_entities.search_gateway._get_client", return_value=client),
        patch("workers.index_entities.search_gateway.content_indexes.delete_by_query"),
    ):
        logic.process_event("evt", TENANT, event, {"entity_id": "e1"})


def _only(published):
    assert len(published) == 1, published
    return published[0]


def test_an_indexed_entity_is_announced_with_the_sequence_it_was_written_under(published):
    from workers.index_entities import logic

    _run(logic, _repo(_CORE, seq=7), MagicMock())
    event = _only(published)
    assert (event["source"], event["detail-type"]) == ("media-lake.entities", "DocumentIndexed")
    detail = event["detail"]
    assert (detail["tenant_id"], detail["kind"], detail["id"], detail["docSeq"]) == (
        TENANT,
        "entity",
        "e1",
        7,
    )


def test_a_trashed_entitys_minimal_document_is_announced_too(published):
    from workers.index_entities import logic

    _run(logic, _repo({**_CORE, "status": "deleted"}, seq=4), MagicMock())
    assert _only(published)["detail"]["docSeq"] == 4
    assert published[0]["detail-type"] == "DocumentIndexed"


def test_a_stale_rebuild_is_not_announced(published):
    from workers.index_entities import logic

    class Conflict(Exception):
        status_code = 409

    client = MagicMock()
    client.index.side_effect = Conflict("version_conflict_engine_exception")
    _run(logic, _repo(_CORE, seq=2), client)
    assert published == []


def test_both_sides_of_a_merge_are_announced(published):
    from workers.index_entities import logic

    repo = _repo(_CORE)
    with (
        patch.object(logic, "_repository", repo),
        patch.object(logic, "_thumbnail_field_for", return_value=None),
        patch.object(logic, "_metadata_field_rows", return_value=[]),
        patch("workers.index_entities.search_gateway._get_client", return_value=MagicMock()),
    ):
        logic.process_event(
            "evt", TENANT, "EntityMerged", {"merged_entity_id": "m", "canonical_entity_id": "c"}
        )
    assert [e["detail"]["id"] for e in published] == ["m", "c"]


def test_an_entity_whose_row_is_gone_is_announced_as_deleted_under_its_allocated_sequence(
    published,
):
    from workers.index_entities import logic

    _run(logic, _repo(None, seq=9), MagicMock())
    event = _only(published)
    assert (event["source"], event["detail-type"]) == ("media-lake.entities", "DocumentDeleted")
    assert (event["detail"]["kind"], event["detail"]["id"], event["detail"]["docSeq"]) == (
        "entity",
        "e1",
        9,
    )


def test_a_purging_entity_is_announced_as_deleted_and_never_reindexed(published):
    from workers.index_entities import logic

    client = MagicMock()
    _run(logic, _repo({**_CORE, "status": "purging"}, seq=5), client)
    assert [e["detail-type"] for e in published] == ["DocumentDeleted"]
    client.index.assert_not_called()


def test_a_purged_entity_is_announced_as_deleted_after_its_last_sequence(published):
    from workers.index_entities import logic

    repo = _repo(None, current=6)
    _run(logic, repo, MagicMock(), event="EntityPurged")
    assert _only(published)["detail"]["docSeq"] == 7
    repo.next_doc_seq.assert_not_called()  # a delete never recreates the SEQ row


def test_a_purge_with_no_sequence_row_is_announced_from_one(published):
    from workers.index_entities import logic

    _run(logic, _repo(None, current=None), MagicMock(), event="EntityPurged")
    assert _only(published)["detail"]["docSeq"] == 1


def test_current_doc_seq_is_a_read_not_an_allocation():
    from infra import repositories

    table = MagicMock()
    table.get_item.return_value = {"Item": {"doc_seq": 5}}
    with patch.object(repositories, "_table", return_value=table):
        assert repositories.EntityRepository().current_doc_seq("default", "e1") == 5
    table.update_item.assert_not_called()
    assert table.get_item.call_args.kwargs["Key"]["SK"] == "SEQ"
    table.get_item.return_value = {}
    with patch.object(repositories, "_table", return_value=table):
        assert repositories.EntityRepository().current_doc_seq("default", "e1") is None
