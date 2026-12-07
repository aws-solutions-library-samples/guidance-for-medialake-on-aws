"""Tests for the agents invocations indexer.

The document shape and batch walk are tested once in ``test_invocation_index``. What is
worth pinning here is the wiring: this indexer writes to the AGENTS stream, and it derives
its facts from the same mapping the archiver uses — so the index and the cold export
cannot disagree about what a record means.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


def _ddb(value: object) -> dict:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return {"N": str(value)}
    return {"S": str(value)}


def _record(sk: str = "META", event: str = "INSERT", seq: str = "1") -> dict:
    """A Fabric run row on the agents stream: one run is one invocation (A)."""
    item = {
        "record_type": "fabric_run",
        "tenant_id": "t-1",
        "run_id": "inv-1",
        "agent_id": "agent-1",
        "kind": "chat",
        "status": "completed",
        "started_at": "2026-08-29T04:00:00.000+00:00",
        "ended_at": "2026-08-29T04:00:01.000+00:00",
    }
    return {
        "eventName": event,
        "dynamodb": {
            "Keys": {"SK": {"S": sk}},
            "NewImage": {k: _ddb(v) for k, v in item.items()},
            "SequenceNumber": seq,
        },
    }


@pytest.fixture
def indexer(monkeypatch: pytest.MonkeyPatch):
    from invocations_indexer import handler as mod

    client = MagicMock()
    monkeypatch.setattr(mod, "_os_client", lambda: client)
    captured: dict = {}

    def _bulk(_client, actions, **_kw):
        captured["actions"] = list(actions)
        return (len(captured["actions"]), [])

    monkeypatch.setitem(__import__("sys").modules, "opensearchpy.helpers", MagicMock(bulk=_bulk))
    return mod, captured


class TestItWritesToTheAgentsStream:
    def test_the_default_index_is_the_agents_write_alias(self, indexer) -> None:
        """Not the models one. OpenSearch indexes are per domain, and sharing would make
        one domain's write volume determine the other's rollover point."""
        mod, captured = indexer
        mod.handler({"Records": [_record()]}, MagicMock())
        assert captured["actions"][0]["_index"] == "ml-agent-invocations-write"

    def test_the_index_can_be_overridden_by_environment(
        self, indexer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod, captured = indexer
        monkeypatch.setenv("INVOCATIONS_INDEX", "explicit-index")
        mod.handler({"Records": [_record()]}, MagicMock())
        assert captured["actions"][0]["_index"] == "explicit-index"

    def test_the_document_id_is_stable_across_start_and_completion(self, indexer) -> None:
        """Otherwise the list shows two rows per invocation, one perpetually in
        progress."""
        mod, captured = indexer
        mod.handler({"Records": [_record()]}, MagicMock())
        assert captured["actions"][0]["_id"] == "t-1#inv-1"

    def test_the_document_carries_the_agents_scope(self, indexer) -> None:
        mod, captured = indexer
        mod.handler({"Records": [_record()]}, MagicMock())
        assert captured["actions"][0]["_source"]["scope_id"] == "agent-1"
        assert captured["actions"][0]["_source"]["domain"] == "agents"


class TestItSharesTheProjectorsMapping:
    def test_it_reuses_to_fact(self) -> None:
        """Two mappings of the same record would let the index and the cold export
        disagree about an invocation's status — the UI reads one, the archive the other."""
        from invocations_indexer import handler as indexer_mod
        from invocations_projector import handler as projector_mod

        assert indexer_mod.to_fact is projector_mod.to_fact

    def test_it_uses_the_same_row_filter(self) -> None:
        from invocations_indexer import handler as indexer_mod
        from invocations_projector import handler as projector_mod

        assert indexer_mod.RUN_SK == projector_mod.RUN_SK
        assert indexer_mod.is_run_row is projector_mod.is_run_row


class TestFailureHandling:
    def test_a_rejected_document_fails_the_batch(self, indexer, monkeypatch) -> None:
        """A rejection is a mapping or cluster problem, not a bad message. dynamic:strict
        means an unmapped field is a rejection rather than a silent schema change — worth a
        retry plus an alarm rather than a dropped record."""
        mod, _ = indexer
        monkeypatch.setitem(
            __import__("sys").modules,
            "opensearchpy.helpers",
            MagicMock(bulk=lambda *_a, **_k: (0, [{"index": {"error": "mapper_parsing"}}])),
        )
        with pytest.raises(RuntimeError, match="rejected"):
            mod.handler({"Records": [_record()]}, MagicMock())

    def test_an_unprojectable_record_is_isolated(self, indexer) -> None:
        mod, _ = indexer
        bad = {
            "eventName": "INSERT",
            "dynamodb": {
                "Keys": {"SK": {"S": "META"}},
                # A run row with no start time cannot become a fact.
                "NewImage": {
                    "record_type": {"S": "fabric_run"},
                    "tenant_id": {"S": "t-1"},
                    "run_id": {"S": "r-x"},
                    "agent_id": {"S": "agent-1"},
                },
                "SequenceNumber": "99",
            },
        }
        result = mod.handler({"Records": [bad]}, MagicMock())
        assert result["batchItemFailures"] == [{"itemIdentifier": "99"}]

    def test_an_empty_batch_does_not_call_opensearch(self, indexer) -> None:
        mod, captured = indexer
        result = mod.handler({"Records": [_record(sk="AGENT#a-1")]}, MagicMock())
        assert result["batchItemFailures"] == []
        assert "actions" not in captured


class TestTheMappingsModule:
    def test_the_stream_is_agents_own(self) -> None:
        from invocations_indexer import invocations_mappings as m

        assert m.INVOCATIONS_PATTERN == "ml-agent-invocations-*"
        assert m.INVOCATIONS_WRITE_ALIAS == "ml-agent-invocations-write"

    def test_the_mapping_is_strict(self) -> None:
        from invocations_indexer import invocations_mappings as m

        assert m.INVOCATIONS_MAPPING["mappings"]["dynamic"] == "strict"

    def test_the_ism_windows_are_validated(self) -> None:
        from invocations_indexer import invocations_mappings as m

        with pytest.raises(ValueError, match="must exceed"):
            m.invocations_ism_policy_body(hot_days=30, total_days=10)

    def test_every_contract_field_is_mapped(self) -> None:
        """A field the contract emits with no mapping is a WRITE FAILURE under
        dynamic:strict, so this catches drift at test time rather than at index time."""
        from invocations_indexer import invocations_mappings as m
        from invocations_projector.handler import to_fact

        fact = to_fact(
            {
                "tenant_id": "t-1",
                "invocation_id": "inv-1",
                "agent_id": "a-1",
                "status": "completed",
                "outcome": "success",
                "started_at": "2026-08-29T04:00:00.000+00:00",
                "completed_at": "2026-08-29T04:00:01.000+00:00",
                "input_tokens": 1,
                "correlation_id": "c-1",
            }
        )
        mapped = set(m.INVOCATIONS_MAPPING["mappings"]["properties"])
        assert set(fact.as_row()) <= mapped, set(fact.as_row()) - mapped
