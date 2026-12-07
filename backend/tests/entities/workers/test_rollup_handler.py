"""Rollup worker — the event-to-ledger path, against the event the producer ships.

``test_rollup_logic`` covers the arithmetic. This covers the seam that silently
broke it: the segment plane's commit event carried ``created_by`` and no run id, so
``process_segment_commit`` logged "no run id; skipping rollup" for every pipeline
commit and no identity ever got a rollup. The detail shapes below are exactly what
``manage_segments._emit_committed`` now emits (asserted against the contract in
``tests/assets/api/routes/test_manage_segments.py``).

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "entities")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "entities")

from workers.rollup import handler as rollup  # noqa: E402


class FakeLedger:
    """Just enough of IdentityRepository for one commit's fold."""

    def __init__(self) -> None:
        self.contributions: list[dict[str, Any]] = []
        self.asset_rollups: list[dict[str, Any]] = []
        self.aggregates: dict[tuple[str, str, str], dict[str, Any]] = {}

    def list_asset_rollups(self, tenant_id: str, asset_id: str) -> list[dict[str, Any]]:
        return [row for row in self.asset_rollups if row["asset_id"] == asset_id]

    def list_contributions(self, tenant_id, entity_id, dimension_type, dimension_id):
        return [
            row
            for row in self.contributions
            if (row["entity_id"], row["dimension_type"], row["dimension_id"])
            == (entity_id, dimension_type, dimension_id)
        ]

    def replace_contribution(self, tenant_id, entity_id, **kw: Any) -> None:
        superseded = set(kw.pop("superseded_run_ids"))
        self.contributions = [
            row
            for row in self.contributions
            if not (
                row["entity_id"] == entity_id
                and row["dimension_type"] == kw["dimension_type"]
                and row["dimension_id"] == kw["dimension_id"]
                and (row["run_id"] in superseded or row["run_id"] == kw["run_id"])
            )
        ]
        self.contributions.append({"entity_id": entity_id, **kw})

    def get_aggregate(self, tenant_id, entity_id, dimension_type, dimension_id):
        return self.aggregates.get((entity_id, dimension_type, dimension_id))

    def write_aggregate(self, tenant_id, entity_id, *, dimension_type, dimension_id, **kw):
        rows = kw["contributions"]
        aggregate = {
            "screen_time_ms": sum(int(row["screen_time_ms"]) for row in rows),
            "contributions_hash": str(len(rows)),
        }
        self.aggregates[(entity_id, dimension_type, dimension_id)] = aggregate
        return aggregate

    def put_asset_rollup(self, tenant_id, *, asset_id, entity_id, **kw: Any) -> None:
        self.asset_rollups = [
            row
            for row in self.asset_rollups
            if (row["asset_id"], row["entity_id"]) != (asset_id, entity_id)
        ]
        self.asset_rollups.append({"asset_id": asset_id, "entity_id": entity_id, **kw})


@pytest.fixture
def ledger(monkeypatch) -> FakeLedger:
    fake = FakeLedger()
    monkeypatch.setattr(rollup, "_repository", fake)
    monkeypatch.setattr(
        rollup.segments_client,
        "fetch_segment_rows",
        lambda tenant_id, asset_id, namespace: [
            {"startMs": 0, "endMs": 4000, "payload": {"personId": "ent-1"}},
            {"startMs": 9000, "endMs": 10000, "payload": {"personId": "ent-1"}},
            {"startMs": 0, "endMs": 5000, "payload": {"clusterId": "cl-9"}},
        ],
    )
    return fake


def _commit_detail(**actor: str) -> dict[str, Any]:
    return {
        "tenant_id": "t1",
        "scope": "asset",
        "grain": "segment",
        "resource_id": "appearances.people",
        "asset_id": "a1",
        "namespace": "appearances.people",
        "meta_version": 3,
        "alias": "production",
        "segment_count": 3,
        "compliance_status": "compliant",
        "gate_reason": "gate_pass",
        "at": "2026-09-24T00:00:00+00:00",
        **actor,
    }


def test_a_workflow_commit_folds_into_the_ledger_under_its_run_id(ledger):
    rollup.process_event(
        "ev-1",
        "t1",
        "AssetMetadataUpdated",
        _commit_detail(created_by_run_id="nr-1", created_by_type="workflow"),
    )

    assert {row["run_id"] for row in ledger.contributions} == {"nr-1"}
    assert {row["dimension_type"] for row in ledger.contributions} == {"asset", "tenant"}
    assert ledger.aggregates[("ent-1", "asset", "a1")]["screen_time_ms"] == 5000
    assert [row["entity_id"] for row in ledger.asset_rollups] == ["ent-1"]


def test_a_rerun_replaces_rather_than_doubles(ledger):
    for run_id in ("nr-1", "nr-2"):
        rollup.process_event(
            f"ev-{run_id}",
            "t1",
            "AssetMetadataUpdated",
            _commit_detail(created_by_run_id=run_id, created_by_type="workflow"),
        )

    assert ledger.aggregates[("ent-1", "tenant", "t1")]["screen_time_ms"] == 5000
    assert {row["run_id"] for row in ledger.contributions} == {"nr-2"}


def test_a_human_commit_has_no_ledger_key_and_is_not_aggregated(ledger):
    """No run id, no key to replace on a rerun — refusing is the safe answer."""
    rollup.process_event(
        "ev-1",
        "t1",
        "AssetMetadataUpdated",
        _commit_detail(created_by="u1", created_by_type="user"),
    )

    assert ledger.contributions == []
    assert ledger.asset_rollups == []
