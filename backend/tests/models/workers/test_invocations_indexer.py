"""Unit tests for the invocations indexer — Streams → OpenSearch fast tier.

The properties that matter: the document id makes a completion overwrite its start
(so an at-least-once redelivery is a no-op rather than a duplicate), the projector's
mapping is reused rather than re-derived (two interpretations of one source would
drift), and a rejected document is retried with an alarm rather than dropped —
because `dynamic: strict` means a rejection is a schema problem worth seeing.

"""

from __future__ import annotations

import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest


def _ddb(value: object) -> dict:
    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, (int, float)):
        return {"N": str(value)}
    if isinstance(value, dict):
        return {"M": {k: _ddb(v) for k, v in value.items()}}
    if value is None:
        return {"NULL": True}
    return {"S": str(value)}


def _image(**overrides: object) -> dict:
    item: dict = {
        "tenantId": "t-1",
        "invocationId": "i-1",
        "logicalModelId": "claude-sonnet-4-5",
        "provider": "bedrock",
        "status": "success",
        "latencyMs": 1500,
        "executedAt": "2026-08-29T04:00:12.500+00:00",
        "usage": {"input_tokens": 100},
        "sourceService": "models-api",
    }
    item.update(overrides)
    return {k: _ddb(v) for k, v in item.items()}


def _record(sk: str = "INV#2026-08-29T04:00:12.500+00:00#i-1", event: str = "INSERT", **kw) -> dict:
    return {
        "eventName": event,
        "dynamodb": {
            "Keys": {"PK": {"S": "TENANT#t-1"}, "SK": {"S": sk}},
            "NewImage": kw.get("image", _image()),
            "SequenceNumber": kw.get("seq", "100"),
        },
    }


@pytest.fixture
def indexer(monkeypatch: pytest.MonkeyPatch):
    """The indexer with a stubbed OpenSearch client and bulk helper."""
    # The opensearch client and helpers ship in a Lambda layer that is not on the
    # test path, so both are stubbed at import.
    client_mod = ModuleType("opensearch_client")
    client_mod.get_client = lambda: MagicMock()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "opensearch_client", client_mod)

    calls: dict = {"actions": None, "errors": []}

    helpers = ModuleType("opensearchpy.helpers")

    def _bulk(_client, actions, raise_on_error=True, stats_only=False):  # noqa: ARG001
        materialised = list(actions)
        calls["actions"] = materialised
        return len(materialised), calls["errors"]

    helpers.bulk = _bulk  # type: ignore[attr-defined]
    opensearchpy = ModuleType("opensearchpy")
    opensearchpy.helpers = helpers  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "opensearchpy", opensearchpy)
    monkeypatch.setitem(sys.modules, "opensearchpy.helpers", helpers)

    from models.workers.invocations_indexer import handler as mod

    return mod, calls


class TestWhatGetsIndexed:
    def test_an_invocation_row_is_indexed(self, indexer) -> None:
        mod, calls = indexer
        mod.handler({"Records": [_record()]}, MagicMock())
        assert len(calls["actions"]) == 1

    def test_a_job_row_is_ignored(self, indexer) -> None:
        mod, calls = indexer
        mod.handler({"Records": [_record(sk="JOB#j-1")]}, MagicMock())
        assert calls["actions"] is None

    def test_a_remove_is_ignored(self, indexer) -> None:
        """The Iceberg export is written continuously, so TTL expiry has nothing to
        react to — and deleting the document on expiry would remove exactly the
        record the archive fallback exists to keep reachable."""
        mod, calls = indexer
        mod.handler({"Records": [_record(event="REMOVE")]}, MagicMock())
        assert calls["actions"] is None

    def test_a_modify_is_indexed(self, indexer) -> None:
        mod, calls = indexer
        mod.handler({"Records": [_record(event="MODIFY")]}, MagicMock())
        assert len(calls["actions"]) == 1


class TestIdempotency:
    def test_the_document_id_is_tenant_scoped(self, indexer) -> None:
        """Two tenants reusing an invocation id must not overwrite each other."""
        mod, calls = indexer
        mod.handler({"Records": [_record()]}, MagicMock())
        assert calls["actions"][0]["_id"] == "t-1#i-1"

    def test_a_redelivery_overwrites_rather_than_duplicating(self, indexer) -> None:
        """Same id, index op — so the completion replaces the start and an
        at-least-once redelivery is a no-op."""
        mod, calls = indexer
        mod.handler({"Records": [_record(), _record()]}, MagicMock())
        ids = {a["_id"] for a in calls["actions"]}
        assert ids == {"t-1#i-1"}
        assert all(a["_op_type"] == "index" for a in calls["actions"])

    def test_it_writes_through_the_write_alias(self, indexer) -> None:
        mod, calls = indexer
        mod.handler({"Records": [_record()]}, MagicMock())
        assert calls["actions"][0]["_index"] == "ml-model-invocations-write"


class TestTheDocument:
    def _doc(self, indexer, **image_overrides: object) -> dict:
        mod, calls = indexer
        mod.handler({"Records": [_record(image=_image(**image_overrides))]}, MagicMock())
        return calls["actions"][0]["_source"]

    def test_it_carries_the_conformed_fields(self, indexer) -> None:
        doc = self._doc(indexer)
        assert doc["tenant_id"] == "t-1"
        assert doc["domain"] == "models"
        assert doc["scope_id"] == "claude-sonnet-4-5"
        assert doc["status"] == "SUCCEEDED"

    def test_timestamps_stay_iso_strings_for_the_date_mapping(self, indexer) -> None:
        doc = self._doc(indexer)
        assert doc["started_at"] == "2026-08-29T04:00:11.000+00:00"
        assert doc["duration_ms"] == 1500

    def test_nested_objects_stay_nested_not_json_text(self, indexer) -> None:
        """This tier aggregates them, and an aggregation needs mapped fields — the
        cold tier's JSON-text form would make that impossible."""
        doc = self._doc(indexer)
        assert doc["usage"] == {"input_tokens": 100}
        assert isinstance(doc["usage"], dict)

    def test_log_ref_keys_are_snake_cased_for_the_mapping(self, indexer) -> None:
        """The contract emits the API spelling (sizeBytes) because that shape is
        also returned to clients; the index uses snake_case like every other field,
        and reconciling the two in one place beats camelCase outliers in the
        mapping."""
        doc = self._doc(
            indexer,
            resultRef={
                "bucket": "b",
                "key": "k",
                "sizeBytes": 2048,
                "contentType": "application/json",
            },
        )
        assert doc["log_ref"] == {
            "bucket": "b",
            "key": "k",
            "size_bytes": 2048,
            "content_type": "application/json",
        }

    def test_every_document_field_is_mapped(self, indexer) -> None:
        """`dynamic: strict` makes an unmapped field a REJECTED WRITE, so a field
        the projector emits without a mapping entry breaks the stream."""
        import importlib.util
        from pathlib import Path

        path = (
            Path(__file__).resolve().parents[3]
            / "src"
            / "models"
            / "workers"
            / "invocations_indexer"
            / "invocations_mappings.py"
        )
        spec = importlib.util.spec_from_file_location("m_under_test", path)
        assert spec and spec.loader
        maps = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(maps)

        doc = self._doc(
            indexer,
            correlationId="c-1",
            callerContext={"agent_id": "a-1"},
            status="error",
            errorCode="THROTTLED",
            resultRef={"bucket": "b", "key": "k", "sizeBytes": 1, "contentType": "t"},
        )
        mapped = set(maps.INVOCATIONS_MAPPING["mappings"]["properties"])
        assert set(doc) <= mapped, f"unmapped fields would be rejected: {set(doc) - mapped}"


class TestFailureHandling:
    def test_an_unprojectable_row_is_isolated(self, indexer) -> None:
        mod, calls = indexer
        bad = _record(seq="999", image={"tenantId": {"S": "t-1"}})
        result = mod.handler({"Records": [_record(), bad]}, MagicMock())
        assert [f["itemIdentifier"] for f in result["batchItemFailures"]] == ["999"]
        assert len(calls["actions"]) == 1

    def test_a_rejected_document_raises_rather_than_being_dropped(self, indexer) -> None:
        """`dynamic: strict` means a rejection is a schema or cluster problem, which
        is worth a retry and an alarm — not a silently missing record."""
        mod, calls = indexer
        calls["errors"] = [{"index": {"error": "mapper_parsing_exception"}}]
        with pytest.raises(RuntimeError, match="rejected"):
            mod.handler({"Records": [_record()]}, MagicMock())

    def test_an_empty_batch_does_nothing(self, indexer) -> None:
        mod, calls = indexer
        assert mod.handler({"Records": []}, MagicMock()) == {"batchItemFailures": []}
        assert calls["actions"] is None
