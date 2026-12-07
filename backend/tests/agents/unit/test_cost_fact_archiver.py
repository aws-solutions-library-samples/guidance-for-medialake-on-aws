"""Agents cost-fact archiver: hot to cold, without losing money.

The archiver is where a TTL expiry becomes a durable cold row. What matters:
only cost facts are archived, a fact with no OLD_IMAGE is loud rather than
silent, the flattened shape keeps "unknown" distinguishable from "zero", and a
failure is reported for redelivery instead of swallowed.

"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

import pytest

_ARCHIVER = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "agents"
    / "workers"
    / "cost_fact_archiver"
    / "handler.py"
)


@pytest.fixture(scope="module")
def archiver():
    """Load the archiver by PATH, under a unique module name.

    Deliberately not via ``sys.path`` + ``import handler``: this domain's API
    module is also called ``handler``, so inserting the worker directory onto
    ``sys.path`` shadows it and breaks every API test that runs afterwards in the
    same process — the same top-level-name collision the conftest documents
    between domains, reproduced within one domain.
    """
    spec = importlib.util.spec_from_file_location("agents_cost_fact_archiver", _ARCHIVER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    try:
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def _stream_record(
    *,
    event_name: str = "REMOVE",
    entity_type: str = "CostFact",
    sequence: str = "seq-1",
    with_old_image: bool = True,
    amount: str | None = "0.065367000000",
    status: str = "PRICED",
    quantity: dict | None = None,
):
    old_image = {
        "entityType": {"S": entity_type},
        "tenant_id": {"S": "t-1"},
        "fact_id": {"S": "abc123"},
        "occurred_at": {"S": "2026-08-11T12:00:00Z"},
        "schema_version": {"S": "1.0"},
        "dimension": {"S": "model_tokens"},
        "source_service": {"S": "agents-runtime"},
        "provider": {"S": "bedrock"},
        "resource_id": {"S": "anthropic.claude-sonnet-4-5-20250929-v1:0"},
        "region": {"S": "us-east-1"},
        "caller_context": {
            "M": {
                "agent_id": {"S": "a-1"},
                "session_id": {"S": "s-1"},
                "turn_id": {"S": "3"},
            }
        },
        "quantity": {
            "M": {
                key: {"N": str(value)}
                for key, value in (
                    quantity or {"input_tokens": 18459, "output_tokens": 666}
                ).items()
            }
        },
        "cost": {
            "M": {
                "amount": {"NULL": True} if amount is None else {"N": amount},
                "currency": {"S": "USD"},
                "status": {"S": status},
            }
        },
        "rate_ref": {
            "M": {
                "rate_version": {"S": "2026-08-01#1"},
                "effective_from": {"S": "2026-08-01T00:00:00Z"},
            }
        },
    }
    dynamodb: dict = {"SequenceNumber": sequence}
    if with_old_image:
        dynamodb["OldImage"] = old_image
    return {"eventName": event_name, "dynamodb": dynamodb}


class RecordingStore:
    def __init__(self, fail: bool = False):
        self.merged: list[dict] = []
        self.fail = fail

    def merge(self, record):
        if self.fail:
            raise RuntimeError("iceberg commit conflict")
        self.merged.append(record)


class TestSelection:
    def test_only_removes_are_archived(self, archiver) -> None:
        """INSERT and MODIFY belong to the indexer, not the archiver."""
        for event_name in ("INSERT", "MODIFY"):
            assert (
                archiver.expired_cost_facts({"Records": [_stream_record(event_name=event_name)]})
                == []
            )

    def test_only_cost_facts_are_archived(self, archiver) -> None:
        """Other expiring item types in this table are not cost, and archiving
        them into a cost namespace would put rows there no cost query can read."""
        assert (
            archiver.expired_cost_facts({"Records": [_stream_record(entity_type="Session")]}) == []
        )

    def test_a_cost_fact_removal_is_selected(self, archiver) -> None:
        records = archiver.expired_cost_facts({"Records": [_stream_record()]})
        assert len(records) == 1
        assert records[0][0] == "seq-1"

    def test_a_missing_old_image_is_skipped_loudly(self, archiver) -> None:
        """Without OLD_IMAGE the row is already gone, so there is nothing to
        archive — but it means the stream view type is misconfigured, which must
        not pass quietly."""
        assert (
            archiver.expired_cost_facts({"Records": [_stream_record(with_old_image=False)]}) == []
        )

    def test_an_empty_event_is_handled(self, archiver) -> None:
        assert archiver.expired_cost_facts({}) == []

    def test_a_ttl_expiry_principal_is_archived(self, archiver) -> None:
        """A REMOVE by the TTL service (dynamodb.amazonaws.com) is archived."""
        record = _stream_record()
        record["userIdentity"] = {"type": "Service", "principalId": "dynamodb.amazonaws.com"}
        assert len(archiver.expired_cost_facts({"Records": [record]})) == 1

    def test_a_user_delete_is_not_archived(self, archiver) -> None:
        """A REMOVE caused by a user DeleteItem is not a tiering trigger."""
        record = _stream_record()
        record["userIdentity"] = {"type": "AssumedRole", "principalId": "AKIA:a-user"}
        assert archiver.expired_cost_facts({"Records": [record]}) == []


class TestFlattening:
    def _flat(self, archiver, **kwargs):
        return archiver.expired_cost_facts({"Records": [_stream_record(**kwargs)]})[0][1]

    def test_the_natural_key_survives(self, archiver) -> None:
        flat = self._flat(archiver)
        assert archiver.natural_key(flat) == {"tenant_id": "t-1", "fact_id": "abc123"}

    def test_caller_context_becomes_columns(self, archiver) -> None:
        """So the conformed views project per-agent spend without every consumer
        knowing the nesting."""
        flat = self._flat(archiver)
        assert flat["agent_id"] == "a-1"
        assert flat["session_id"] == "s-1"
        assert flat["turn_id"] == "3"

    def test_the_amount_keeps_full_precision(self, archiver) -> None:
        assert self._flat(archiver)["amount"] == Decimal("0.065367000000")

    def test_unknown_stays_distinguishable_from_zero_in_cold(self, archiver) -> None:
        """The hot tier is careful about this; losing it at the cold boundary
        would make an unpriceable fact read as free in every report."""
        flat = self._flat(archiver, amount=None, status="PRICING_UNAVAILABLE")
        assert flat["amount"] is None
        assert flat["cost_status"] == "PRICING_UNAVAILABLE"

    def test_the_rate_that_produced_the_amount_is_carried(self, archiver) -> None:
        flat = self._flat(archiver)
        assert flat["rate_version"] == "2026-08-01#1"

    def test_token_quantities_land_in_token_columns(self, archiver) -> None:
        flat = self._flat(archiver)
        assert flat["input_tokens"] == 18459
        assert flat["output_tokens"] == 666
        assert "vcpu_seconds" not in flat

    def test_compute_quantities_land_in_compute_columns(self, archiver) -> None:
        """A dimension that does not carry a quantity leaves that column absent
        rather than forcing a union type."""
        flat = self._flat(archiver, quantity={"vcpu_seconds": 5, "gb_seconds": 2})
        assert flat["vcpu_seconds"] == 5
        assert "input_tokens" not in flat

    def test_unit_counts_land_in_the_count_column(self, archiver) -> None:
        flat = self._flat(archiver, quantity={"count": 12})
        assert flat["unit_count"] == 12

    def test_every_flattened_key_has_a_declared_cold_column(self, archiver) -> None:
        """A key with no column would be silently dropped by the adapter, so the
        loss would show up only as a gap in a report."""
        for quantity in (
            {"input_tokens": 1, "output_tokens": 1},
            {"vcpu_seconds": 1, "gb_seconds": 1},
            {"count": 1},
        ):
            flat = self._flat(archiver, quantity=quantity)
            assert set(flat) <= set(archiver.COLD_COLUMN_TYPES), set(flat) - set(
                archiver.COLD_COLUMN_TYPES
            )

    def test_the_natural_key_columns_are_part_of_the_schema(self, archiver) -> None:
        assert set(archiver.COLD_KEY_COLUMNS) <= set(archiver.COLD_COLUMN_TYPES)


class TestBatchOutcome:
    def test_a_clean_batch_reports_no_failures(self, archiver, monkeypatch, lambda_context) -> None:
        store = RecordingStore()
        monkeypatch.setattr(archiver, "cold_store", lambda: store)
        result = archiver.handler({"Records": [_stream_record()]}, lambda_context)
        assert result == {"batchItemFailures": []}
        assert len(store.merged) == 1

    def test_a_failure_is_reported_for_redelivery(
        self, archiver, monkeypatch, lambda_context
    ) -> None:
        """Swallowing it would lose money once the hot row is gone."""
        monkeypatch.setattr(archiver, "cold_store", lambda: RecordingStore(fail=True))
        result = archiver.handler({"Records": [_stream_record()]}, lambda_context)
        assert result == {"batchItemFailures": [{"itemIdentifier": "seq-1"}]}

    def test_one_bad_record_does_not_fail_the_batch(
        self, archiver, monkeypatch, lambda_context
    ) -> None:
        class Selective:
            def __init__(self):
                self.merged = []

            def merge(self, record):
                if record["fact_id"] == "bad":
                    raise RuntimeError("boom")
                self.merged.append(record)

        store = Selective()
        monkeypatch.setattr(archiver, "cold_store", lambda: store)

        bad = _stream_record(sequence="seq-2")
        bad["dynamodb"]["OldImage"]["fact_id"] = {"S": "bad"}
        result = archiver.handler(
            {"Records": [_stream_record(sequence="seq-1"), bad, _stream_record(sequence="seq-3")]},
            lambda_context,
        )
        assert result == {"batchItemFailures": [{"itemIdentifier": "seq-2"}]}
        assert len(store.merged) == 2

    def test_nothing_to_do_is_not_an_error(self, archiver, monkeypatch, lambda_context) -> None:
        monkeypatch.setattr(archiver, "cold_store", lambda: RecordingStore())
        assert archiver.handler({"Records": []}, lambda_context) == {"batchItemFailures": []}


class TestBehindTheDispatcherQueue:
    """Q4 A: the archiver reads ``-cost-fact-archiver-in``, whose messages carry
    the stream record unchanged as their body, and reports by message id."""

    @staticmethod
    def _sqs(record, message_id="m-1"):
        import json

        return {"messageId": message_id, "body": json.dumps(record)}

    def test_an_sqs_wrapped_expiry_is_archived_by_message_id(self, archiver):
        record = _stream_record()
        record["userIdentity"] = {"principalId": "dynamodb.amazonaws.com", "type": "Service"}

        out = archiver.expired_cost_facts({"Records": [self._sqs(record, "m-7")]})

        assert [identifier for identifier, _ in out] == ["m-7"]

    def test_a_user_delete_inside_a_message_is_skipped(self, archiver):
        record = _stream_record()
        record["userIdentity"] = {"principalId": "AIDAEXAMPLE", "type": "IAMUser"}

        assert archiver.expired_cost_facts({"Records": [self._sqs(record)]}) == []

    def test_a_failed_merge_reports_the_message_id(self, archiver, monkeypatch, lambda_context):
        monkeypatch.setattr(archiver, "cold_store", lambda: RecordingStore(fail=True))

        resp = archiver.handler({"Records": [self._sqs(_stream_record(), "m-9")]}, lambda_context)

        assert resp == {"batchItemFailures": [{"itemIdentifier": "m-9"}]}
