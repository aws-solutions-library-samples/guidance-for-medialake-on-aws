"""The deployment index backfill plans only rows that need it."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[3] / "scripts" / "backfill-agent-deployment-index.py"
_spec = importlib.util.spec_from_file_location("backfill_dep_index", _PATH)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def test_plan_covers_unindexed_deployments_only():
    rows = [
        {
            "PK": "TENANT#t-1#REG#agents",
            "SK": "agent_a#DEP#dep_1",
            "record_type": "fabric_deployment",
        },
        {
            "PK": "TENANT#platform#REG#agents",
            "SK": "agent_p#DEP#dep_2",
            "record_type": "fabric_deployment",
        },
        {
            "PK": "TENANT#t-1#REG#agents",
            "SK": "agent_a#DEP#dep_3",
            "record_type": "fabric_deployment",
            "GSI1PK": "TENANT#platform#DEPLOYMENTS",
        },
        {"PK": "TENANT#t-1#REG#agents", "SK": "agent_a#META", "record_type": "fabric_agent"},
    ]
    assert list(mod.plan(rows)) == [
        ({"PK": "TENANT#t-1#REG#agents", "SK": "agent_a#DEP#dep_1"}, "t-1", "t-1#agent_a#dep_1"),
        (
            {"PK": "TENANT#platform#REG#agents", "SK": "agent_p#DEP#dep_2"},
            "platform",
            "platform#agent_p#dep_2",
        ),
    ]
