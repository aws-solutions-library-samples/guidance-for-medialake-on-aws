"""Search's erasure of a deleted tenant's saved-match data on ``TenantDeletionRequested``.

Backs the ``search-saved-match-erasure`` entry in ``contracts/consumers.json``. The two tables
are moto's DynamoDB with the stack's keys, so the partition query, the batched deletes and the
resume after a partial run are the tables' behaviour. OpenSearch is a fake that records the
calls it receives.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from domain.tenant_erasure import ERASURE_CONTRACT_VERSION, ERASURE_DOMAIN, TenantDataErased
from jsonschema import Draft202012Validator
from moto import mock_aws
from referencing import Registry, Resource
from workers.tenant_erasure import handler as worker
from workers.tenant_erasure import logic

T = "tnt_0000000000000001"
OTHER = "tnt_0000000000000002"
# A tenant whose id is a prefix of nothing but is easy to confuse with ``T`` in a key.
PREFIXED = "tnt_00000000000000011"

SAVED = "test-search-saved-matches"
STATE = "test-search-saved-match-state"
CONFIG = "test-search-config"
CONTEXT = MagicMock(get_remaining_time_in_millis=MagicMock(return_value=300_000))
_CONTRACTS = Path(__file__).resolve().parents[4] / "contracts" / "events"


class NotFound(Exception):
    status_code = 404


class FakeIndices:
    def __init__(self, existing: set[str]):
        self.existing = existing
        self.deleted: list[str] = []

    def delete(self, index):
        self.deleted.append(index)
        if index not in self.existing:
            raise NotFound("index_not_found_exception")
        self.existing.discard(index)


class FakeOpenSearch:
    """Only ``indices.delete`` exists: any other call is an ``AttributeError``."""

    def __init__(self, *indexes: str):
        self.indices = FakeIndices(set(indexes))


@pytest.fixture
def tables(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv(worker.SAVED_MATCHES_TABLE_ENV, SAVED)
        monkeypatch.setenv(worker.MATCH_STATE_TABLE_ENV, STATE)
        monkeypatch.setenv(worker.SEARCH_CONFIG_TABLE_ENV, CONFIG)
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        for name in (SAVED, STATE, CONFIG):
            resource.create_table(
                TableName=name,
                BillingMode="PAY_PER_REQUEST",
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
            )
        yield SimpleNamespace(
            saved=resource.Table(SAVED), state=resource.Table(STATE), config=resource.Table(CONFIG)
        )


def _fill_saved(table, tenant: str, matches: int) -> None:
    """Saved matches with their backfill job rows, the count row and the limit row."""
    pk = f"TENANT#{tenant}"
    with table.batch_writer() as batch:
        for i in range(matches):
            batch.put_item(Item={"PK": pk, "SK": f"SAVEDMATCH#owner{i}"})
            batch.put_item(Item={"PK": pk, "SK": f"BACKFILL#owner{i}"})
        batch.put_item(Item={"PK": pk, "SK": "SAVEDMATCHCOUNT", "count": matches})
        batch.put_item(Item={"PK": pk, "SK": "SAVEDMATCHSETTINGS", "limit": 10})


def _fill_state(table, tenant: str, documents: int) -> None:
    with table.batch_writer() as batch:
        for i in range(documents):
            batch.put_item(Item={"PK": f"TENANT#{tenant}", "SK": f"DOC#asset#a{i}", "doc_seq": 1})


def _fill_config(table, tenant: str) -> None:
    """A search profile, its default pointer, a binding projection and a provider."""
    with table.batch_writer() as batch:
        for sk in (
            "SEARCHPROFILE#p1",
            "SEARCHPROFILE#DEFAULT",
            "BINDINGPROJECTION#assets#000001",
            "SEARCHPROVIDER#ACTIVE",
        ):
            batch.put_item(Item={"PK": f"TENANT#{tenant}", "SK": sk})


def _rows(table, tenant: str) -> int:
    return len(_all(table, tenant))


def _all(table, tenant: str) -> list[dict]:
    items, start = [], {}
    while True:
        page = table.scan(**start)
        items += [i for i in page["Items"] if i["PK"] == f"TENANT#{tenant}"]
        if "LastEvaluatedKey" not in page:
            return items
        start = {"ExclusiveStartKey": page["LastEvaluatedKey"]}


def _erase(tables, client, tenant=T, **kwargs):
    return logic.erase_tenant(
        tenant,
        saved_matches_table=tables.saved,
        match_state_table=tables.state,
        search_config_table=tables.config,
        client=client,
        **kwargs,
    )


class TestErasePartitions:
    def test_every_row_of_both_tables_goes_across_pages(self, tables):
        _fill_saved(tables.saved, T, logic.PAGE_SIZE + 30)
        _fill_state(tables.state, T, logic.PAGE_SIZE * 2 + 5)
        erased = _erase(tables, FakeOpenSearch())
        # Saved match + backfill row each, plus the count and the limit row.
        assert erased.saved_match_rows == 2 * (logic.PAGE_SIZE + 30) + 2
        assert erased.match_state_rows == logic.PAGE_SIZE * 2 + 5
        assert _rows(tables.saved, T) == 0
        assert _rows(tables.state, T) == 0

    def test_other_tenants_keep_everything(self, tables):
        _fill_saved(tables.saved, T, 3)
        _fill_saved(tables.saved, OTHER, 4)
        _fill_saved(tables.saved, PREFIXED, 2)
        _fill_state(tables.state, T, 3)
        _fill_state(tables.state, OTHER, 5)
        _erase(tables, FakeOpenSearch())
        assert _rows(tables.saved, OTHER) == 2 * 4 + 2
        assert _rows(tables.saved, PREFIXED) == 2 * 2 + 2
        assert _rows(tables.state, OTHER) == 5

    def test_a_tenant_with_no_data_is_erased(self, tables):
        erased = _erase(tables, FakeOpenSearch())
        assert erased.counts() == {
            "saved_match_rows": 0,
            "match_state_rows": 0,
            "search_config_rows": 0,
            "percolator_index_deleted": 0,
        }

    def test_the_query_is_by_the_tenant_key_and_never_a_scan(self, tables):
        _fill_saved(tables.saved, T, 2)
        spy = MagicMock(wraps=tables.saved)
        _erase(
            SimpleNamespace(saved=spy, state=tables.state, config=tables.config),
            FakeOpenSearch(),
        )
        spy.scan.assert_not_called()
        assert spy.query.call_count >= 1
        for call in spy.query.call_args_list:
            assert call.kwargs["ConsistentRead"] is True
            assert call.kwargs["ProjectionExpression"] == "PK, SK"

    def test_a_run_out_of_time_stops_and_the_next_run_finishes(self, tables):
        _fill_saved(tables.saved, T, logic.PAGE_SIZE)  # 2 * PAGE_SIZE + 2 rows: three pages
        _fill_state(tables.state, T, 7)
        client = FakeOpenSearch(logic.index_name(T))
        budget = iter([True, False])
        with pytest.raises(logic.ErasureIncomplete):
            _erase(tables, client, has_time=lambda: next(budget, False))
        left = _rows(tables.saved, T)
        assert 0 < left < 2 * logic.PAGE_SIZE + 2
        assert _rows(tables.state, T) == 7
        # The index is not touched before the rows are gone.
        assert client.indices.deleted == []

        resumed = _erase(tables, client)
        assert resumed.saved_match_rows == left
        assert resumed.match_state_rows == 7
        assert _rows(tables.saved, T) == 0
        assert client.indices.deleted == [logic.index_name(T)]


class TestPercolatorIndex:
    def test_the_tenants_index_is_deleted_by_exact_name(self, tables):
        client = FakeOpenSearch(logic.index_name(T), logic.index_name(OTHER))
        erased = _erase(tables, client)
        assert erased.index_deleted is True
        assert client.indices.deleted == [f"saved-matches_{T}"]
        assert client.indices.existing == {f"saved-matches_{OTHER}"}

    def test_an_absent_index_is_success(self, tables):
        erased = _erase(tables, FakeOpenSearch())
        assert erased.index_deleted is False

    def test_a_missing_index_named_in_the_message_is_success(self, tables):
        client = MagicMock()
        client.indices.delete.side_effect = RuntimeError("index_not_found_exception: no such index")
        assert _erase(tables, client).index_deleted is False

    def test_another_failure_propagates_so_the_message_is_retried(self, tables):
        client = MagicMock()
        client.indices.delete.side_effect = PermissionError("security_exception")
        with pytest.raises(PermissionError):
            _erase(tables, client)

    def test_no_existence_probe_is_made(self, tables):
        client = MagicMock(spec=["indices"])
        client.indices = MagicMock(spec=["delete"])
        _erase(tables, client)
        client.indices.delete.assert_called_once_with(index=f"saved-matches_{T}")

    @pytest.mark.parametrize("tenant", ["*", "tnt_*", "", "a,b", "tnt-0000000000000001", "x"])
    def test_a_value_that_is_not_a_tenant_id_deletes_nothing(self, tables, tenant):
        client = FakeOpenSearch()
        with pytest.raises(logic.InvalidTenant):
            _erase(tables, client, tenant=tenant)
        assert client.indices.deleted == []


def _envelope(tenant=T, **over):
    return {
        "detail-type": "TenantDeletionRequested",
        "source": "media-lake.tenants",
        "detail": {"tenant_id": tenant},
        **over,
    }


@pytest.fixture
def acks(monkeypatch):
    sent: list[TenantDataErased] = []

    def publish(event):
        sent.append(event)
        return "evt-1"

    monkeypatch.setattr(worker, "publish_event", publish)
    return sent


@pytest.fixture
def opensearch(monkeypatch):
    client = FakeOpenSearch(logic.index_name(T))
    monkeypatch.setattr(worker, "_client", lambda: client)
    return client


def _run(*bodies):
    records = [
        {"messageId": f"m{i}", "body": body if isinstance(body, str) else json.dumps(body)}
        for i, body in enumerate(bodies)
    ]
    return worker.handler({"Records": records}, CONTEXT)


class TestHandler:
    def test_it_erases_and_acknowledges_once_the_index_is_gone(self, tables, acks, opensearch):
        _fill_saved(tables.saved, T, 2)
        _fill_state(tables.state, T, 3)
        _fill_config(tables.config, T)
        _fill_config(tables.config, OTHER)
        assert _run(_envelope()) == {"batchItemFailures": []}
        assert _rows(tables.config, T) == 0 and _rows(tables.config, OTHER) == 4
        (ack,) = acks
        assert (ack.tenant_id, ack.domain, ack.erasure_contract_version) == (
            T,
            "search-saved-matches",
            "1",
        )
        assert ack.counts == {
            "saved_match_rows": 6,
            "match_state_rows": 3,
            "search_config_rows": 4,
            "percolator_index_deleted": 1,
        }
        assert (ack.source, ack.detail_type) == ("media-lake.search", "TenantDataErased")
        assert ack.erased_at.endswith("Z")
        assert opensearch.indices.existing == set()

    def test_a_redelivery_after_a_complete_run_acknowledges_again(self, tables, acks, opensearch):
        _run(_envelope())
        assert _run(_envelope()) == {"batchItemFailures": []}
        assert len(acks) == 2
        assert acks[1].counts == {
            "saved_match_rows": 0,
            "match_state_rows": 0,
            "search_config_rows": 0,
            "percolator_index_deleted": 0,
        }

    def test_a_failed_publish_fails_the_record(self, tables, opensearch, monkeypatch):
        monkeypatch.setattr(worker, "publish_event", lambda event: None)
        assert _run(_envelope()) == {"batchItemFailures": [{"itemIdentifier": "m0"}]}

    def test_a_run_out_of_time_fails_the_record_and_acknowledges_nothing(
        self, tables, acks, opensearch
    ):
        _fill_saved(tables.saved, T, 3)
        short = MagicMock(get_remaining_time_in_millis=MagicMock(return_value=1_000))
        result = worker.handler(
            {"Records": [{"messageId": "m0", "body": json.dumps(_envelope())}]}, short
        )
        assert result == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
        assert acks == []
        assert _rows(tables.saved, T) == 2 * 3 + 2

    def test_an_opensearch_failure_fails_the_record_and_acknowledges_nothing(
        self, tables, acks, monkeypatch
    ):
        client = MagicMock()
        client.indices.delete.side_effect = PermissionError("security_exception")
        monkeypatch.setattr(worker, "_client", lambda: client)
        assert _run(_envelope()) == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
        assert acks == []

    @pytest.mark.parametrize(
        "body",
        [
            "not json",
            "[]",
            _envelope(**{"detail-type": "TenantCreated"}),
            _envelope(source="media-lake.users"),
            _envelope(tenant=""),
            _envelope(tenant="*"),
            {"detail-type": "TenantDeletionRequested", "source": "media-lake.tenants"},
            {**_envelope(), "detail": {"tenant_id": 7}},
        ],
    )
    def test_an_unusable_event_is_never_acknowledged_or_acted_on(
        self, tables, acks, opensearch, body
    ):
        _fill_saved(tables.saved, T, 1)
        assert _run(body) == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
        assert acks == []
        assert opensearch.indices.deleted == []
        assert _rows(tables.saved, T) == 4

    def test_one_bad_record_does_not_block_the_others(self, tables, acks, opensearch):
        result = _run("not json", _envelope())
        assert result == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
        assert [a.tenant_id for a in acks] == [T]


class TestContract:
    @pytest.fixture
    def validator(self):
        resources = [
            (path.name, Resource.from_contents(json.loads(path.read_text())))
            for path in _CONTRACTS.glob("*.json")
        ]
        registry = Registry().with_resources(resources)
        schema = json.loads((_CONTRACTS / "tenant-data-erased.schema.json").read_text())
        return Draft202012Validator(schema, registry=registry)

    def test_the_ack_validates_against_the_schema(self, tables, validator, monkeypatch):
        captured = {}

        def publish(event):
            captured["event"] = event
            return "evt-1"

        monkeypatch.setattr(worker, "publish_event", publish)
        monkeypatch.setattr(worker, "_client", lambda: FakeOpenSearch())
        worker.process(_envelope(), context=CONTEXT)
        ack = captured["event"]
        envelope = {
            "detail-type": ack.detail_type,
            "source": ack.source,
            "detail": {
                "tenant_id": ack.tenant_id,
                "domain": ack.domain,
                "counts": ack.counts,
                "erased_at": ack.erased_at,
                "erasure_contract_version": ack.erasure_contract_version,
            },
        }
        assert sorted(validator.iter_errors(envelope), key=str) == []

    def test_the_domain_is_the_one_audit_waits_for(self):
        from audit.domain.erasure_verification import EXPECTED_ERASURE_DOMAINS

        assert ERASURE_DOMAIN in EXPECTED_ERASURE_DOMAINS
        assert ERASURE_CONTRACT_VERSION == "1"

    def test_the_tables_and_index_name_match_the_stores_that_wrote_them(self):
        from infra import profile_store, saved_match_state, saved_match_store

        assert worker.SAVED_MATCHES_TABLE_ENV == saved_match_store.TABLE_ENV_VAR
        assert worker.MATCH_STATE_TABLE_ENV == saved_match_state.TABLE_ENV_VAR
        assert worker.SEARCH_CONFIG_TABLE_ENV == profile_store.SEARCH_CONFIG_TABLE_ENV_VAR
        assert logic.partition_key(T) == profile_store._pk(T)
        assert logic.partition_key(T) == saved_match_store.pk(T) == saved_match_state.pk(T)
