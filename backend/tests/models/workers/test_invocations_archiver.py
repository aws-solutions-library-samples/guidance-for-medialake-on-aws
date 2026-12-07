"""Unit tests for the model invocations cold archiver — SQS → batched Iceberg MERGE.

Pins the properties that make the drain lossless and the rows correct: one commit
per batch, an unparseable message isolated instead of blocking the queue, a failed
commit redelivering the whole batch (safe because the MERGE is idempotent), and the
projection rules that keep "not measured" distinguishable from "zero".

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

_ENV = {
    "COLD_NAMESPACE": "m2_dev_models_invocations",
    "COLD_TABLE": "invocations",
    "COLD_WORKGROUP": "m2-dev-models-cold",
    "COLD_CATALOG": "s3tablescatalog/m2-dev-cold",
    "COLD_PARTITION_GRANULARITY": "day",
}

T0 = "2026-08-29T04:00:00.000+00:00"
T1 = "2026-08-29T04:00:12.500+00:00"


def _fact(invocation_id: str = "i-1", **overrides: object) -> dict:
    """An InvocationFact.as_row() payload, as the projector would enqueue it."""
    fact: dict = {
        "tenant_id": "t-1",
        "domain": "models",
        "invocation_id": invocation_id,
        "scope_id": "claude-sonnet-4-5",
        "status": "SUCCEEDED",
        "started_at": T0,
        "completed_at": T1,
        "duration_ms": 12500,
        "source_service": "models-api",
        "schema_version": "1.0",
    }
    fact.update(overrides)
    return fact


def _sqs(*facts: dict) -> dict:
    return {
        "Records": [{"messageId": f"m-{i}", "body": json.dumps(f)} for i, f in enumerate(facts)]
    }


@pytest.fixture
def archiver(monkeypatch: pytest.MonkeyPatch):
    """The handler module with a fake cold store and the env it reads."""
    for key, value in _ENV.items():
        monkeypatch.setenv(key, value)
    from models.workers.invocations_archiver import handler as mod

    mod._cold_store = None  # reset the warm-invocation cache between tests
    store = MagicMock()
    monkeypatch.setattr(mod, "cold_store", lambda: store)
    return mod, store


class TestOneCommitPerBatch:
    def test_a_batch_is_one_merge(self, archiver) -> None:
        mod, store = archiver
        result = mod.handler(_sqs(_fact("i-1"), _fact("i-2"), _fact("i-3")), MagicMock())
        assert store.merge_batch.call_count == 1
        assert len(store.merge_batch.call_args[0][0]) == 3
        assert result["batchItemFailures"] == []

    def test_an_empty_event_does_nothing(self, archiver) -> None:
        mod, store = archiver
        assert mod.handler({"Records": []}, MagicMock()) == {"batchItemFailures": []}
        store.merge_batch.assert_not_called()


class TestLosslessness:
    def test_a_failed_commit_redelivers_the_whole_batch(self, archiver) -> None:
        """The MERGE is idempotent, so redelivery is a no-op rather than a
        duplicate — which is what makes failing the batch the safe choice."""
        mod, store = archiver
        store.merge_batch.side_effect = RuntimeError("athena said no")
        result = mod.handler(_sqs(_fact("i-1"), _fact("i-2")), MagicMock())
        assert {f["itemIdentifier"] for f in result["batchItemFailures"]} == {"m-0", "m-1"}

    def test_an_unparseable_message_is_isolated_not_blocking(self, archiver) -> None:
        """Failing the batch for one bad message would redeliver it forever and
        stop the queue draining behind it."""
        mod, store = archiver
        event = _sqs(_fact("i-1"))
        event["Records"].append({"messageId": "m-bad", "body": "{not json"})
        result = mod.handler(event, MagicMock())
        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["m-bad"]
        # The good row still committed.
        assert store.merge_batch.call_count == 1
        assert len(store.merge_batch.call_args[0][0]) == 1

    def test_a_message_without_started_at_is_isolated(self, archiver) -> None:
        mod, store = archiver
        bad = _fact("i-2")
        del bad["started_at"]
        result = mod.handler(_sqs(_fact("i-1"), bad), MagicMock())
        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["m-1"]

    def test_an_isolated_message_is_not_reported_twice_on_a_failed_commit(self, archiver) -> None:
        """Re-reporting it would hide the parse error behind a write error."""
        mod, store = archiver
        store.merge_batch.side_effect = RuntimeError("boom")
        event = _sqs(_fact("i-1"))
        event["Records"].append({"messageId": "m-bad", "body": "{not json"})
        ids = [f["itemIdentifier"] for f in mod.handler(event, MagicMock())["batchItemFailures"]]
        assert ids.count("m-bad") == 1
        assert set(ids) == {"m-0", "m-bad"}


class TestPartitionDerivation:
    def test_the_partition_comes_from_started_at(self, archiver) -> None:
        mod, store = archiver
        mod.handler(_sqs(_fact("i-1")), MagicMock())
        assert store.merge_batch.call_args[0][0][0]["started_date"] == "2026-08-29"

    def test_granularity_is_read_from_the_environment(
        self, archiver, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod, store = archiver
        monkeypatch.setenv("COLD_PARTITION_GRANULARITY", "hour")
        mod.handler(_sqs(_fact("i-1")), MagicMock())
        assert store.merge_batch.call_args[0][0][0]["started_date"] == "2026-08-29T04"

    def test_month_granularity(self, archiver, monkeypatch: pytest.MonkeyPatch) -> None:
        mod, store = archiver
        monkeypatch.setenv("COLD_PARTITION_GRANULARITY", "month")
        mod.handler(_sqs(_fact("i-1")), MagicMock())
        assert store.merge_batch.call_args[0][0][0]["started_date"] == "2026-08"


class TestProjection:
    def _row(self, archiver, fact: dict) -> dict:
        mod, store = archiver
        mod.handler(_sqs(fact), MagicMock())
        return store.merge_batch.call_args[0][0][0]

    def test_the_natural_key_is_present_and_non_empty(self, archiver) -> None:
        row = self._row(archiver, _fact("i-1"))
        for key in ("tenant_id", "domain", "invocation_id"):
            assert row[key]

    def test_unmeasured_fields_are_omitted_not_blanked(self, archiver) -> None:
        """The cold store skips absent columns, which yields NULL on insert and
        PRESERVES the existing value on update — so a later partial delivery
        cannot blank a field an earlier one populated."""
        fact = _fact("i-1")
        del fact["completed_at"]
        del fact["duration_ms"]
        row = self._row(archiver, fact)
        assert "completed_at" not in row
        assert "duration_ms" not in row

    def test_nested_objects_become_canonical_json(self, archiver) -> None:
        row = self._row(archiver, _fact("i-1", usage={"output_tokens": 2, "input_tokens": 1}))
        # sort_keys: unstable ordering would make every redelivery look changed.
        assert row["usage"] == '{"input_tokens":1,"output_tokens":2}'

    def test_an_empty_nested_object_is_omitted(self, archiver) -> None:
        row = self._row(archiver, _fact("i-1", usage={}))
        assert "usage" not in row

    def test_a_measured_zero_survives(self, archiver) -> None:
        row = self._row(archiver, _fact("i-1", usage={"input_tokens": 0}))
        assert row["usage"] == '{"input_tokens":0}'

    def test_log_ref_is_flattened_to_scalars(self, archiver) -> None:
        """Flattened so a query can filter on size or content type without
        parsing JSON, and so the pointer is legible in an ad-hoc query."""
        row = self._row(
            archiver,
            _fact(
                "i-1",
                log_ref={
                    "bucket": "b",
                    "key": "k/1.json",
                    "sizeBytes": 2048,
                    "contentType": "application/json",
                },
            ),
        )
        assert row["log_ref_bucket"] == "b"
        assert row["log_ref_key"] == "k/1.json"
        assert row["log_ref_size_bytes"] == 2048
        assert row["log_ref_content_type"] == "application/json"

    def test_no_log_ref_columns_without_a_log_ref(self, archiver) -> None:
        row = self._row(archiver, _fact("i-1"))
        assert not any(c.startswith("log_ref_") for c in row)

    def test_every_projected_column_is_declared(self, archiver) -> None:
        """A column the table does not declare would fail the MERGE at write
        time, against a record with nowhere else to go."""
        from models.workers.invocations_archiver.cold_mappings import (
            INVOCATIONS_COLUMN_TYPES,
        )

        row = self._row(
            archiver,
            _fact(
                "i-1",
                usage={"input_tokens": 1},
                cost={"amount": "0.001"},
                caller_context={"agent_id": "a-1"},
                attributes={"mode": "async"},
                correlation_id="c-1",
                log_ref={"bucket": "b", "key": "k", "sizeBytes": 1, "contentType": "t"},
            ),
        )
        assert set(row) <= set(INVOCATIONS_COLUMN_TYPES)


class TestContractAlignment:
    def test_the_cold_schema_covers_the_contract_projection(self) -> None:
        """The contract's as_row() feeds BOTH the index and this table, so a field
        it emits with no column here is data silently dropped at the boundary."""
        from models.workers.invocations_archiver.cold_mappings import (
            INVOCATIONS_COLUMN_TYPES,
        )
        from shared_utilities.invocation import (
            InvocationDomain,
            InvocationFact,
            InvocationStatus,
            LogRef,
        )

        fact = InvocationFact.started(
            tenant_id="t-1",
            domain=InvocationDomain.MODELS,
            scope_id="m-1",
            source_service="models-api",
            invocation_id="i-1",
            started_at=T0,
            correlation_id="c-1",
            usage={"input_tokens": 1},
            caller_context={"agent_id": "a-1"},
            attributes={"mode": "async"},
            log_ref=LogRef(bucket="b", key="k", size_bytes=1),
        ).completed(status=InvocationStatus.SUCCEEDED, completed_at=T1)

        emitted = set(fact.as_row())
        # log_ref is flattened into four scalar columns; cost is only present on a
        # priced fact. Everything else must map one-to-one.
        emitted.discard("log_ref")
        declared = set(INVOCATIONS_COLUMN_TYPES)
        assert emitted <= declared, f"contract emits undeclared columns: {emitted - declared}"

    def test_the_key_columns_match_the_contract_natural_key(self) -> None:
        from models.workers.invocations_archiver.cold_mappings import (
            INVOCATIONS_KEY_COLUMNS,
        )
        from shared_utilities.invocation import (
            InvocationDomain,
            InvocationFact,
        )

        fact = InvocationFact.started(
            tenant_id="t-1",
            domain=InvocationDomain.MODELS,
            scope_id="m-1",
            source_service="svc",
            invocation_id="i-1",
            started_at=T0,
        )
        assert set(fact.natural_key()) == set(INVOCATIONS_KEY_COLUMNS)


class TestColdStoreWiring:
    def test_the_store_is_built_from_the_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for key, value in _ENV.items():
            monkeypatch.setenv(key, value)
        from models.workers.invocations_archiver import handler as mod

        mod._cold_store = None
        with patch.object(mod, "AthenaIcebergColdStore") as ctor:
            mod.cold_store()
        kwargs = ctor.call_args.kwargs
        assert kwargs["database"] == _ENV["COLD_NAMESPACE"]
        assert kwargs["workgroup"] == _ENV["COLD_WORKGROUP"]
        # S3 Tables is addressed as s3tablescatalog/{bucket}; the bare catalog
        # name resolves to no bucket and fails as "database not found".
        assert kwargs["catalog"] == _ENV["COLD_CATALOG"]

    def test_the_store_is_cached_across_invocations(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for key, value in _ENV.items():
            monkeypatch.setenv(key, value)
        from models.workers.invocations_archiver import handler as mod

        mod._cold_store = None
        with patch.object(mod, "AthenaIcebergColdStore") as ctor:
            mod.cold_store()
            mod.cold_store()
        assert ctor.call_count == 1
