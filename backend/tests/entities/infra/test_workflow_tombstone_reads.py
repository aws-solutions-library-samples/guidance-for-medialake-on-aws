"""``workflow_tombstones`` — the read shape, not the read's meaning.

What this read MEANS is exercised end-to-end against moto in
`tests/entities/api/routes/test_context_summary.py`. What only a mocked client can show is
the read's SHAPE, and the shape is the whole point of this method: it sits on the entity
page's open path, so its cost has to be a function of round trips rather than of how many
workflows an author bound.

The first implementation was a ``get_item`` per id in a Python ``for``. It was correct and
it made every page open pay one sequential round trip per distinct bound workflow id —
exactly the cost shape the removed ``has_any_live_workflow`` refused to take with its
``Limit=1``, reached from the other direction: not "how many pipelines does the tenant
have" but "how many did an author bind". moto answers both implementations identically, so no behavioural test can tell
them apart; these rows can.

``_table()`` is mocked, so these run without AWS.
"""

from unittest.mock import MagicMock, patch

import pytest

_TENANT = "tenant-abc"
_TABLE = "test-entities-table"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", _TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", _TABLE)


@pytest.fixture
def client():
    """The low-level client reached through ``_table().meta.client``."""
    table = MagicMock()
    table.meta.client.batch_get_item.return_value = {"Responses": {_TABLE: []}}
    with patch("infra.repositories._control", return_value=table):
        yield table.meta.client


def _repo():
    from infra.repositories import EntityRepository

    return EntityRepository()


def _keys_of(call) -> list[str]:
    """The SKs one ``batch_get_item`` call asked for, in order."""
    return [key["SK"] for key in call.kwargs["RequestItems"][_TABLE]["Keys"]]


class TestTheReadIsBatched:
    def test_one_request_for_many_ids(self, client):
        _repo().workflow_tombstones(_TENANT, [f"wf-{n}" for n in range(40)])

        assert client.batch_get_item.call_count == 1
        assert len(_keys_of(client.batch_get_item.call_args)) == 40

    def test_it_chunks_at_the_100_key_service_limit(self, client):
        """``BatchGetItem`` accepts at most 100 keys per request, so 250 ids is 3 calls —
        not one request DynamoDB would reject outright."""
        client.batch_get_item.side_effect = [{"Responses": {_TABLE: []}}] * 3

        _repo().workflow_tombstones(_TENANT, [f"wf-{n}" for n in range(250)])

        assert client.batch_get_item.call_count == 3
        sizes = [len(_keys_of(call)) for call in client.batch_get_item.call_args_list]
        assert sizes == [100, 100, 50]

    def test_no_request_at_all_for_an_empty_id_set(self, client):
        """The common case: a definition with no action slots, or a caller without
        ``pipelines:execute``. It must cost nothing, not an empty round trip."""
        assert _repo().workflow_tombstones(_TENANT, []) == []
        assert client.batch_get_item.call_count == 0

    def test_blank_ids_are_dropped_before_the_request(self, client):
        _repo().workflow_tombstones(_TENANT, ["wf-1", "", None, "wf-2"])

        assert _keys_of(client.batch_get_item.call_args) == [
            "WORKFLOWGONE#wf-1",
            "WORKFLOWGONE#wf-2",
        ]

    def test_duplicate_ids_are_deduplicated(self, client):
        """``BatchGetItem`` REJECTS a request containing duplicate keys outright, so this is
        a correctness requirement rather than an optimisation — and a definition binding the
        same workflow twice with different labels is legal."""
        _repo().workflow_tombstones(_TENANT, ["wf-1", "wf-1", "wf-2", "wf-1"])

        assert _keys_of(client.batch_get_item.call_args) == [
            "WORKFLOWGONE#wf-1",
            "WORKFLOWGONE#wf-2",
        ]

    def test_the_caller_order_is_preserved_after_dedupe(self, client):
        _repo().workflow_tombstones(_TENANT, ["wf-b", "wf-a", "wf-b"])

        assert _keys_of(client.batch_get_item.call_args) == [
            "WORKFLOWGONE#wf-b",
            "WORKFLOWGONE#wf-a",
        ]

    def test_it_reads_the_tombstone_prefix_and_the_tenant_partition(self, client):
        _repo().workflow_tombstones(_TENANT, ["wf-1"])

        keys = client.batch_get_item.call_args.kwargs["RequestItems"][_TABLE]["Keys"]
        assert keys == [{"PK": f"TENANT#{_TENANT}", "SK": "WORKFLOWGONE#wf-1"}]


class TestUnprocessedKeys:
    def test_it_retries_unprocessed_keys(self, client):
        """A partial answer is not a soundness failure — the caller reads absent evidence as
        "not deleted" — but a silently short answer would make a deleted workflow's slot
        reappear intermittently, which is worse than either consistent outcome."""
        client.batch_get_item.side_effect = [
            {
                "Responses": {_TABLE: [{"workflow_id": "wf-1"}]},
                "UnprocessedKeys": {
                    _TABLE: {"Keys": [{"PK": f"TENANT#{_TENANT}", "SK": "WORKFLOWGONE#wf-2"}]}
                },
            },
            {"Responses": {_TABLE: [{"workflow_id": "wf-2"}]}},
        ]

        rows = _repo().workflow_tombstones(_TENANT, ["wf-1", "wf-2"])

        assert client.batch_get_item.call_count == 2
        assert [row["workflow_id"] for row in rows] == ["wf-1", "wf-2"]

    def test_the_retry_is_BOUNDED(self, client):
        """Three attempts, not "until empty". This runs on a page open behind an API Gateway
        timeout, so an unbounded loop against a throttled table would turn a degraded read
        into a failed page."""
        client.batch_get_item.return_value = {
            "Responses": {_TABLE: []},
            "UnprocessedKeys": {
                _TABLE: {"Keys": [{"PK": f"TENANT#{_TENANT}", "SK": "WORKFLOWGONE#wf-1"}]}
            },
        }

        assert _repo().workflow_tombstones(_TENANT, ["wf-1"]) == []
        assert client.batch_get_item.call_count == 3

    def test_an_empty_unprocessed_block_stops_immediately(self, client):
        """DynamoDB returns `UnprocessedKeys: {}` on a complete answer, which must not be
        read as "there is more"."""
        client.batch_get_item.return_value = {
            "Responses": {_TABLE: [{"workflow_id": "wf-1"}]},
            "UnprocessedKeys": {},
        }

        rows = _repo().workflow_tombstones(_TENANT, ["wf-1"])

        assert client.batch_get_item.call_count == 1
        assert [row["workflow_id"] for row in rows] == ["wf-1"]
