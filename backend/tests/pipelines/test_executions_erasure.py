"""Tests for the executions erasure-readiness consumer."""

from __future__ import annotations

import json

from pipelines.workers.executions_erasure.handler import (
    _process_record,
    erase_asset_from_executions,
    parse_erasure_event,
)


class _FakeEraser:
    def __init__(self, mapping):
        # mapping: (tenant, asset) -> [execution_ids]
        self._mapping = mapping
        self.redacted: list[tuple[str, str, str]] = []

    def find_executions_for_asset(self, tenant_id, asset_id):
        return list(self._mapping.get((tenant_id, asset_id), []))

    def redact_execution(self, tenant_id, execution_id, asset_id):
        self.redacted.append((tenant_id, execution_id, asset_id))


class TestParse:
    def test_missing_identity_ignored(self):
        assert parse_erasure_event({"assetId": "a1"}) is None
        assert parse_erasure_event({"tenantId": "t1"}) is None

    def test_extracts_tenant_and_asset(self):
        assert parse_erasure_event({"tenantId": "t1", "assetId": "a1"}) == {
            "tenant_id": "t1",
            "asset_id": "a1",
        }


class TestErase:
    def test_redacts_all_involved_executions(self):
        eraser = _FakeEraser({("t1", "a1"): ["e1", "e2"]})
        count = erase_asset_from_executions("t1", "a1", eraser=eraser)
        assert count == 2
        assert eraser.redacted == [("t1", "e1", "a1"), ("t1", "e2", "a1")]

    def test_no_involved_executions_is_noop(self):
        eraser = _FakeEraser({})
        assert erase_asset_from_executions("t1", "a-none", eraser=eraser) == 0
        assert eraser.redacted == []

    def test_tenant_scopes_lookup(self):
        # Same asset id under a different tenant must not be found/redacted.
        eraser = _FakeEraser({("t1", "a1"): ["e1"], ("t2", "a1"): ["e-other"]})
        erase_asset_from_executions("t1", "a1", eraser=eraser)
        assert [r[1] for r in eraser.redacted] == ["e1"]  # never e-other

    def test_process_record_routes_erasure_event(self):
        eraser = _FakeEraser({("t1", "a1"): ["e1"]})
        record = {
            "body": json.dumps(
                {"detail-type": "AssetErased", "detail": {"tenantId": "t1", "assetId": "a1"}}
            )
        }
        assert _process_record(record, eraser) == 1

    def test_process_record_ignores_other_events(self):
        eraser = _FakeEraser({("t1", "a1"): ["e1"]})
        record = {
            "body": json.dumps(
                {"detail-type": "SomethingElse", "detail": {"tenantId": "t1", "assetId": "a1"}}
            )
        }
        assert _process_record(record, eraser) == 0
        assert eraser.redacted == []
