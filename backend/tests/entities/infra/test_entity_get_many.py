"""``EntityRepository.get_many`` — the batched existence read the OMC import writes from.

The import mints whatever this read reports absent, so its contract is stricter than
``workflow_tombstones``'s (whose caller reads absence as "not deleted" and survives a
short answer): a short answer here would be duplicate entities. Throttling must FAIL
the request, not shrink the answer.

``_table()`` is mocked, so these run without AWS.

"""

from unittest.mock import MagicMock, patch

import pytest

_TENANT = "tenant-abc"
_TABLE = "test-entities-table"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_TABLE_NAME", _TABLE)
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", _TABLE)


@pytest.fixture
def client():
    table = MagicMock()
    table.meta.client.batch_get_item.return_value = {"Responses": {_TABLE: []}}
    with patch("infra.repositories._table", return_value=table):
        yield table.meta.client


def _repo():
    from infra.repositories import EntityRepository

    return EntityRepository()


def _row(entity_id: str) -> dict:
    return {"PK": f"TENANT#{_TENANT}", "SK": f"ENTITY#{entity_id}", "entity_id": entity_id}


def _keys_of(call) -> list[str]:
    return [key["PK"] for key in call.kwargs["RequestItems"][_TABLE]["Keys"]]


class TestTheRead:
    def test_returns_what_exists_keyed_by_id_without_table_keys(self, client):
        client.batch_get_item.return_value = {"Responses": {_TABLE: [_row("e-2")]}}

        found = _repo().get_many(_TENANT, ["e-1", "e-2"])

        assert found == {"e-2": {"entity_id": "e-2"}}
        assert _keys_of(client.batch_get_item.call_args) == [
            f"TENANT#{_TENANT}#ENTITY#e-1",
            f"TENANT#{_TENANT}#ENTITY#e-2",
        ]

    def test_it_chunks_at_100_keys_and_dedupes(self, client):
        client.batch_get_item.side_effect = [{"Responses": {_TABLE: []}}] * 3
        ids = [f"e-{n}" for n in range(250)] + ["e-0", "", None]

        _repo().get_many(_TENANT, ids)

        assert [len(_keys_of(c)) for c in client.batch_get_item.call_args_list] == [100, 100, 50]

    def test_no_request_for_no_ids(self, client):
        assert _repo().get_many(_TENANT, []) == {}
        assert client.batch_get_item.call_count == 0


class TestThrottling:
    def test_unprocessed_keys_are_retried(self, client):
        client.batch_get_item.side_effect = [
            {
                "Responses": {_TABLE: [_row("e-1")]},
                "UnprocessedKeys": {
                    _TABLE: {"Keys": [{"PK": f"TENANT#{_TENANT}", "SK": "ENTITY#e-2"}]}
                },
            },
            {"Responses": {_TABLE: [_row("e-2")]}},
        ]

        assert set(_repo().get_many(_TENANT, ["e-1", "e-2"])) == {"e-1", "e-2"}

    def test_a_read_that_never_completes_raises_rather_than_answering_short(self, client):
        from shared_utilities.exceptions import RateLimitedError

        client.batch_get_item.return_value = {
            "Responses": {_TABLE: []},
            "UnprocessedKeys": {
                _TABLE: {"Keys": [{"PK": f"TENANT#{_TENANT}", "SK": "ENTITY#e-1"}]}
            },
        }

        with pytest.raises(RateLimitedError):
            _repo().get_many(_TENANT, ["e-1"])
        assert client.batch_get_item.call_count == 3
