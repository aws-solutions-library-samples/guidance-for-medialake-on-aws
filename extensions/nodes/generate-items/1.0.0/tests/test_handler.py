"""Unit tests for the generate-items node (1.0.1).

Run with:
    PYTHONPATH=layers/node-middleware-python/python pytest \
        extensions/nodes/generate-items/1.0.0/tests/ -q
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler  # noqa: E402
from medialake_node_core.errors import NodeContractError  # noqa: E402
from node_middleware import NodeInput  # noqa: E402

_generate = handler.__wrapped__  # bypass the middleware envelope


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _run(config: dict[str, Any]):
    return _generate(FakeCtx(config=config), NodeInput(data={}))


class TestGeneration:
    def test_deterministic_for_same_seed_and_count(self):
        """Same seed+count → identical items → same input_manifest_hash →
        same map_run_id downstream (reproducibility contract)."""
        first = _run({"count": 5, "seed": 42})
        second = _run({"count": 5, "seed": 42})
        assert first.data["items"] == second.data["items"]
        assert first.data["item_count"] == 5

    def test_different_seed_changes_values(self):
        a = _run({"count": 3, "seed": 1})
        b = _run({"count": 3, "seed": 2})
        assert a.data["items"] != b.data["items"]
        # Identity fields still index-stable.
        assert [i["index"] for i in a.data["items"]] == [0, 1, 2]

    def test_zero_count_yields_empty_items(self):
        output = _run({"count": 0})
        assert output.data == {"items": [], "item_count": 0, "seed": 0}

    def test_padding_applied_when_item_bytes_set(self):
        output = _run({"count": 2, "item_bytes": 100})
        assert all(len(i["padding"]) == 100 for i in output.data["items"])

    def test_burst_mode_stamps_subsecond_timestamps(self):
        output = _run({"count": 3, "burst_mode": True})
        assert all("timestamp" in i for i in output.data["items"])


class TestBounds:
    def test_count_over_cap_is_contract_error(self):
        with pytest.raises(NodeContractError, match="count"):
            _run({"count": 100_001})

    def test_negative_count_is_contract_error(self):
        with pytest.raises(NodeContractError, match="count"):
            _run({"count": -1})

    def test_item_bytes_over_cap_is_contract_error(self):
        with pytest.raises(NodeContractError, match="item_bytes"):
            _run({"count": 1, "item_bytes": 10_241})

    def test_total_serialized_ceiling_is_enforced(self):
        # 100_000 × 10_240 bytes ≈ 1 GiB >> 64 MiB ceiling.
        with pytest.raises(NodeContractError, match="ceiling"):
            _run({"count": 100_000, "item_bytes": 10_240})
