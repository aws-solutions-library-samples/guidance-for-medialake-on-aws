"""The entity indexer orders rebuilds with doc_seq as the OpenSearch external version."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

_CORE = {
    "entity_id": "e1",
    "tenant_id": "default",
    "entity_type_id": "person",
    "name": "Ada",
    "status": "active",
}


class _Conflict(Exception):
    status_code = 409


def _repo(seqs, calls=None):
    repo = MagicMock()
    it = iter(seqs)
    repo.next_doc_seq.side_effect = lambda *_: (
        (calls.append("seq") if calls is not None else None) or next(it)
    )
    repo.get.side_effect = lambda *_a, **_k: (
        (calls.append("read") if calls is not None else None) or dict(_CORE)
    )
    return repo


@patch("workers.index_entities.logic._thumbnail_field_for", return_value=None)
@patch("workers.index_entities.logic._metadata_field_rows", return_value=[])
def test_the_sequence_is_allocated_before_the_read_and_written_as_the_version(_rows, _thumb):
    from workers.index_entities import logic

    calls: list[str] = []
    client = MagicMock()
    with (
        patch.object(logic, "_repository", _repo([7], calls)),
        patch("workers.index_entities.search_gateway._get_client", return_value=client),
    ):
        logic._reindex("default", "e1")

    assert calls[0] == "seq" and "read" in calls
    kwargs = client.index.call_args.kwargs
    assert kwargs["version"] == 7 and kwargs["version_type"] == "external"
    assert kwargs["body"]["doc_seq"] == 7


@patch("workers.index_entities.logic._thumbnail_field_for", return_value=None)
@patch("workers.index_entities.logic._metadata_field_rows", return_value=[])
def test_two_overlapping_rebuilds_cannot_apply_out_of_order(_rows, _thumb):
    """The rebuild that allocated later wins even when it lands first (external versioning)."""
    from workers.index_entities import logic

    stored = {"version": 0}

    def index(**kwargs):
        if kwargs["version"] <= stored["version"]:
            raise _Conflict("version_conflict_engine_exception")
        stored["version"] = kwargs["version"]

    client = MagicMock()
    client.index.side_effect = index
    repo = _repo([1, 2])
    with (
        patch.object(logic, "_repository", repo),
        patch("workers.index_entities.search_gateway._get_client", return_value=client),
    ):
        # Rebuild A allocated seq 1, rebuild B seq 2; B's write lands first.
        from workers.index_entities import search_gateway

        doc = {**_CORE, "name": "new"}
        assert search_gateway.index_entity(doc, doc_seq=2) is True
        assert search_gateway.index_entity({**_CORE, "name": "old"}, doc_seq=1) is False
    assert stored["version"] == 2


def test_a_stale_write_is_dropped_not_retried():
    from workers.index_entities import search_gateway

    client = MagicMock()
    client.index.side_effect = _Conflict("version_conflict_engine_exception")
    with patch("workers.index_entities.search_gateway._get_client", return_value=client):
        assert search_gateway.index_entity(dict(_CORE), doc_seq=3) is False


def test_any_other_failure_is_raised():
    from workers.index_entities import search_gateway

    client = MagicMock()
    client.index.side_effect = RuntimeError("index_not_found_exception")
    with patch("workers.index_entities.search_gateway._get_client", return_value=client):
        with pytest.raises(RuntimeError):
            search_gateway.index_entity(dict(_CORE), doc_seq=3)


def test_next_doc_seq_is_one_atomic_increment_on_the_seq_row():
    from infra import repositories

    table = MagicMock()
    table.update_item.return_value = {"Attributes": {"doc_seq": 5}}
    with patch.object(repositories, "_table", return_value=table):
        assert repositories.EntityRepository().next_doc_seq("default", "e1") == 5
    kwargs = table.update_item.call_args.kwargs
    assert kwargs["Key"]["SK"] == "SEQ" and "if_not_exists" in kwargs["UpdateExpression"]


@patch("workers.index_entities.logic._delete_document")
def test_an_entity_with_no_core_row_does_not_keep_the_sequence_it_was_allocated(delete):
    from workers.index_entities import logic

    repo = MagicMock()
    repo.next_doc_seq.return_value = 2
    repo.get.return_value = None
    with patch.object(logic, "_repository", repo):
        logic._reindex("default", "e1")
    delete.assert_called_once_with("default", "e1", 2)
    repo.discard_doc_seq.assert_called_once_with("default", "e1")


@patch("workers.index_entities.logic._delete_document")
def test_a_purging_entity_keeps_its_sequence_row(delete):
    from workers.index_entities import logic

    repo = MagicMock()
    repo.next_doc_seq.return_value = 2
    repo.get.return_value = {**_CORE, "status": "purging"}
    with patch.object(logic, "_repository", repo):
        logic._reindex("default", "e1")
    repo.discard_doc_seq.assert_not_called()


@patch("workers.index_entities.logic._thumbnail_field_for", return_value=None)
@patch("workers.index_entities.logic._metadata_field_rows", return_value=[])
def test_a_late_event_for_an_erased_tenant_is_a_quiet_no_op(_rows, _thumb):
    from workers.index_entities import logic

    class _NotFound(Exception):
        status_code = 404

    client = MagicMock()
    client.index.side_effect = _NotFound("index_not_found_exception")
    repo = _repo([4])
    repo.tenant_erasing.return_value = False
    repo.get.side_effect = [dict(_CORE), dict(_CORE), None]  # rows gone by the re-check
    with (
        patch.object(logic, "_repository", repo),
        patch("workers.index_entities.search_gateway._get_client", return_value=client),
    ):
        logic._reindex("default", "e1")  # no raise
    repo.discard_doc_seq.assert_called_once_with("default", "e1")


@patch("workers.index_entities.logic._thumbnail_field_for", return_value=None)
@patch("workers.index_entities.logic._metadata_field_rows", return_value=[])
def test_a_missing_index_with_the_entity_still_present_keeps_failing(_rows, _thumb):
    from workers.index_entities import logic

    client = MagicMock()
    client.index.side_effect = RuntimeError("index_not_found_exception")
    repo = _repo([4])
    repo.tenant_erasing.return_value = False
    with (
        patch.object(logic, "_repository", repo),
        patch("workers.index_entities.search_gateway._get_client", return_value=client),
    ):
        with pytest.raises(RuntimeError):
            logic._reindex("default", "e1")


@patch("workers.index_entities.logic._thumbnail_field_for", return_value=None)
@patch("workers.index_entities.logic._metadata_field_rows", return_value=[])
def test_a_missing_index_while_the_tenant_is_erasing_drops_the_event_with_rows_present(
    _rows, _thumb
):
    from workers.index_entities import logic

    client = MagicMock()
    client.index.side_effect = RuntimeError("index_not_found_exception")
    repo = _repo([4])
    repo.tenant_erasing.return_value = True
    with (
        patch.object(logic, "_repository", repo),
        patch("workers.index_entities.search_gateway._get_client", return_value=client),
    ):
        logic._reindex("default", "e1")  # no raise; the CORE row still exists
    repo.discard_doc_seq.assert_called_once_with("default", "e1")
