"""The result-set cache store.

Two properties carry the design and both are asserted directly:

* **Isolation is structural.** The tenant is the partition key, so a cross-tenant read is
  unexpressible rather than merely unlikely — and the domain checks the stored tenant a
  second time on top of that.
* **Every failure is a MISS, never an error.** Absent, expired, corrupt, or a DynamoDB
  fault all resolve to "re-run the pipeline". A miss costs latency; an exception would cost
  a search its answer for a cache problem.

Run against moto so the TTL attribute, the key shape and the item ceiling are exercised
against real DynamoDB semantics rather than a mock's.

"""

from __future__ import annotations

import importlib
import time

import boto3
import pytest
from moto import mock_aws

TABLE_NAME = "test-search-result-set"


@pytest.fixture
def store(monkeypatch):
    """A live moto-backed store module."""
    with mock_aws():
        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE_NAME,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setenv("SEARCH_RESULT_SET_TABLE_NAME", TABLE_NAME)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        import infra.result_set_store as module

        module = importlib.reload(module)
        yield module


@pytest.fixture
def domain():
    from domain import result_set

    return result_set


def _set(domain, *, tenant_id="t-1", key="k1", rows=2, bounded_at=300):
    return domain.MaterializedResultSet(
        key=key,
        tenant_id=tenant_id,
        profile_id="sp-1",
        profile_revision=3,
        rows=tuple(
            domain.ResultRow(
                doc_id=f"d{i}",
                document_kind="segment",
                matched_by=("assets",),
                score=1.0 / (i + 1),
                asset_id="a1",
            )
            for i in range(rows)
        ),
        bounded_at=bounded_at,
        stages={"fusion": {"strategy": "rrf"}},
    )


class TestRoundTrip:
    def test_a_saved_set_reads_back_identically(self, store, domain):
        original = _set(domain)
        assert store.save(original) is True
        assert store.load("t-1", "k1") == original

    def test_a_float_score_survives(self, store, domain):
        """DynamoDB rejects Python floats outright. The payload is one JSON string
        precisely so a fused score does not need stringifying in a second place where that
        could be forgotten."""
        loaded = store.load("t-1", "k1") if store.save(_set(domain)) else None
        assert loaded is not None
        assert loaded.rows[1].score == pytest.approx(0.5)

    def test_provenance_survives(self, store, domain):
        store.save(_set(domain))
        assert store.load("t-1", "k1").rows[0].matched_by == ("assets",)

    def test_the_bound_survives(self, store, domain):
        """`bounded_at` decides whether running out of rows is reported as the bound. Losing
        it would turn "we stopped ranking" into "there are no more"."""
        store.save(_set(domain, bounded_at=300))
        assert store.load("t-1", "k1").bounded_at == 300


class TestTheKeyShape:
    def test_the_tenant_is_the_partition_key(self, store, domain):
        """Isolation is structural: a get_item scoped to one partition cannot return another
        tenant's row whatever the hash does."""
        store.save(_set(domain))
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME)
        item = table.get_item(Key={"PK": "TENANT#t-1", "SK": "RESULTSET#k1"})["Item"]
        assert item["PK"] == "TENANT#t-1"

    def test_a_ttl_attribute_is_written_as_absolute_epoch_seconds(self, store, domain):
        """A relative value would silently never expire, and the TTL is a correctness
        bound."""
        store.save(_set(domain), ttl_seconds=600)
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME)
        item = table.get_item(Key={"PK": "TENANT#t-1", "SK": "RESULTSET#k1"})["Item"]
        expires_at = int(item["expires_at"])
        assert int(time.time()) < expires_at <= int(time.time()) + 601

    def test_two_tenants_do_not_collide_on_one_key(self, store, domain):
        store.save(_set(domain, tenant_id="t-1", key="same"))
        store.save(_set(domain, tenant_id="t-2", key="same", rows=5))
        assert len(store.load("t-1", "same").rows) == 2
        assert len(store.load("t-2", "same").rows) == 5


class TestEveryFailureIsAMiss:
    def test_an_absent_row_is_a_miss(self, store):
        assert store.load("t-1", "never-written") is None

    def test_an_expired_row_is_a_miss_even_before_the_sweep(self, store, domain):
        """DynamoDB's TTL deletion is asynchronous and can lag by hours. Trusting the sweep
        would serve an ordering past the staleness bound the TTL exists to enforce."""
        store.save(_set(domain), ttl_seconds=-1)
        assert store.load("t-1", "k1") is None

    def test_a_corrupt_payload_is_a_miss(self, store):
        """A cache problem must not become a failed search."""
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME).put_item(
            Item={"PK": "TENANT#t-1", "SK": "RESULTSET#bad", "payload": "{not json"}
        )
        assert store.load("t-1", "bad") is None

    def test_a_non_string_payload_is_a_miss(self, store):
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME).put_item(
            Item={"PK": "TENANT#t-1", "SK": "RESULTSET#weird", "payload": 42}
        )
        assert store.load("t-1", "weird") is None

    def test_a_payload_that_is_not_an_object_is_a_miss(self, store):
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME).put_item(
            Item={"PK": "TENANT#t-1", "SK": "RESULTSET#list", "payload": "[1,2,3]"}
        )
        assert store.load("t-1", "list") is None

    def test_a_row_with_no_ttl_attribute_still_loads(self, store, domain):
        """A row written before the TTL existed is stale-able but readable; treating it as a
        miss would be safe, and treating it as an error would not."""
        payload = _set(domain, key="nottl")
        import json

        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME).put_item(
            Item={
                "PK": "TENANT#t-1",
                "SK": "RESULTSET#nottl",
                "payload": json.dumps(payload.as_dict()),
            }
        )
        assert store.load("t-1", "nottl") is not None


class TestCrossTenantReadsRaiseRatherThanMiss:
    def test_a_row_reachable_under_the_wrong_tenant_raises(self, store, domain):
        """Every other problem is a miss. This one is not: quietly re-running the pipeline
        would hide that a row was reachable under the wrong tenant, which is the one failure
        the search design calls the worst available."""
        import json

        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME).put_item(
            Item={
                "PK": "TENANT#t-2",
                "SK": "RESULTSET#leak",
                "payload": json.dumps(_set(domain, tenant_id="t-1", key="leak").as_dict()),
            }
        )
        with pytest.raises(domain.ResultSetTenantMismatch):
            store.load("t-2", "leak")


class TestAnOversizedSetIsDeclinedNotRaised:
    def test_it_returns_false_and_stores_nothing(self, store, domain):
        """A decline degrades to a cache miss, which re-runs the pipeline and returns the
        same ordering. Raising would fail a search that already has its answer."""
        huge = domain.MaterializedResultSet(
            key="huge",
            tenant_id="t-1",
            profile_id="sp-1",
            profile_revision=1,
            rows=tuple(
                domain.ResultRow(doc_id="x" * 4000, document_kind="segment") for _ in range(200)
            ),
        )
        assert store.save(huge) is False
        assert store.load("t-1", "huge") is None

    def test_a_normal_set_is_well_within_the_limit(self, store, domain):
        assert store.save(_set(domain, rows=300)) is True


class TestDelete:
    def test_it_removes_the_row(self, store, domain):
        store.save(_set(domain))
        store.delete("t-1", "k1")
        assert store.load("t-1", "k1") is None

    def test_deleting_an_absent_row_is_not_an_error(self, store):
        store.delete("t-1", "never-written")


class TestQueryVectors:
    """The shared query-vector tier (QUERYVECTOR# rows), 2026-11-22."""

    def test_a_vector_round_trips_exactly(self, store):
        vector = [0.00885009765625, -0.08642578125, 1 / 3, 1e-12] * 128

        assert store.save_query_vector("t-1", "k", vector)
        assert store.load_query_vector("t-1", "k") == vector

    def test_another_tenant_cannot_read_it(self, store):
        store.save_query_vector("t-1", "k", [0.5] * 4)

        assert store.load_query_vector("t-2", "k") is None

    def test_an_expired_row_is_absent(self, store):
        store.save_query_vector("t-1", "k", [0.5] * 4, ttl_seconds=-1)

        assert store.load_query_vector("t-1", "k") is None

    def test_it_never_collides_with_a_router_answer(self, store):
        store.save_router_answer("t-1", "k", {"visual": 1.0})
        store.save_query_vector("t-1", "k", [0.5] * 4)

        assert store.load_router_answer("t-1", "k") == {"visual": 1.0}
        assert store.load_query_vector("t-1", "k") == [0.5] * 4
