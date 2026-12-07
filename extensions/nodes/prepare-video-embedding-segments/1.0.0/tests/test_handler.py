"""Unit tests for prepare-video-embedding-segments (1.0.0).

Run with:
    PYTHONPATH=layers/node-middleware-python/python pytest \
        extensions/nodes/prepare-video-embedding-segments/1.0.0/tests/ -q
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler, plan_segments, validate_coverage  # noqa: E402
from medialake_node_core.errors import NodeContractError  # noqa: E402
from node_middleware import NodeInput  # noqa: E402

_prepare = handler.__wrapped__  # bypass the middleware envelope

HOUR = 3600


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    logger: Any = field(default_factory=MagicMock)
    assets: Any = field(default_factory=MagicMock)
    execution_id: str = "exec-1"
    retry_attempt: int = 0


class TestPlanSegments:
    def test_spec_example_eight_hours_at_three_hour_cap(self):
        """8h source, 3h cap → [0,3h) [3h,6h) [6h,8h) — global offsets."""
        segments = plan_segments(8 * HOUR, 3 * HOUR)
        assert [(s["start_seconds"], s["end_seconds"]) for s in segments] == [
            (0, 3 * HOUR),
            (3 * HOUR, 6 * HOUR),
            (6 * HOUR, 8 * HOUR),
        ]
        assert [s["index"] for s in segments] == [0, 1, 2]

    def test_short_source_is_one_range(self):
        segments = plan_segments(90, 3 * HOUR)
        assert [(s["start_seconds"], s["end_seconds"]) for s in segments] == [(0, 90)]

    def test_exact_multiple_has_no_empty_tail(self):
        segments = plan_segments(6 * HOUR, 3 * HOUR)
        assert len(segments) == 2
        assert segments[-1]["end_seconds"] == 6 * HOUR

    def test_invalid_inputs_fail_closed(self):
        with pytest.raises(NodeContractError, match="duration"):
            plan_segments(0, 3 * HOUR)
        with pytest.raises(NodeContractError, match="max_segment_seconds"):
            plan_segments(HOUR, 0)


class TestValidateCoverage:
    def _segments(self):
        return [
            {
                "start_seconds": 0,
                "end_seconds": 3 * HOUR,
                "model_id": "m",
                "model_version": "1",
            },
            {
                "start_seconds": 3 * HOUR,
                "end_seconds": 8 * HOUR,
                "model_id": "m",
                "model_version": "1",
            },
        ]

    def _validate(self, segments, duration=8 * HOUR):
        return validate_coverage(
            segments, duration_seconds=duration, model_id="m", model_version="1"
        )

    def test_valid_coverage_has_no_defects(self):
        assert self._validate(self._segments()) == []

    def test_gap_is_rejected(self):
        segments = self._segments()
        segments[1]["start_seconds"] = 4 * HOUR
        assert any("gap" in d for d in self._validate(segments))

    def test_overlap_is_rejected(self):
        segments = self._segments()
        segments[1]["start_seconds"] = 2 * HOUR
        assert any("overlap" in d for d in self._validate(segments))

    def test_duplicate_canonical_window_is_rejected(self):
        segments = [*self._segments(), dict(self._segments()[0])]
        assert any("duplicate" in d for d in self._validate(segments))

    def test_model_and_version_mismatch_are_rejected(self):
        segments = self._segments()
        segments[0]["model_id"] = "other"
        segments[1]["model_version"] = "2"
        defects = self._validate(segments)
        assert any("model mismatch" in d for d in defects)
        assert any("version mismatch" in d for d in defects)

    def test_short_and_over_coverage_are_rejected(self):
        under = self._segments()
        under[1]["end_seconds"] = 7 * HOUR
        assert any("ends at" in d for d in self._validate(under))
        over = self._segments()
        over[1]["end_seconds"] = 9 * HOUR
        assert any("past the" in d for d in self._validate(over))

    def test_invalid_ranges_and_empty_set_are_rejected(self):
        assert self._validate([]) == ["no segments cover the 28800s source"]
        inverted = [{"start_seconds": 10, "end_seconds": 5}]
        assert any("invalid range" in d for d in self._validate(inverted))


class TestHandler:
    def _config(self, **overrides):
        config = {
            "model_id": "titan-embed",
            "model_version": "2.0",
            "max_segment_seconds": 3 * HOUR,
            "sampling": {"window_ms": 6000},
        }
        config.update(overrides)
        return config

    def _ctx(self, **config_overrides) -> FakeCtx:
        ctx = FakeCtx(config=self._config(**config_overrides))
        ctx.assets.create_embedding_set.return_value = {
            "embedding_set_id": "es_test",
            "status": "pending",
        }
        return ctx

    def test_emits_descriptors_with_provenance(self):
        output = _prepare(
            self._ctx(),
            NodeInput(data={"duration_seconds": 8 * HOUR, "asset_id": "a1"}),
        )
        assert output.data["segment_count"] == 3
        assert all(s["model_id"] == "titan-embed" for s in output.data["items"])
        assert all(s["model_version"] == "2.0" for s in output.data["items"])
        assert output.data["sampling"] == {"window_ms": 6000}
        # The plan feeds map-items directly (items_path: items).
        assert output.data["items"][2]["end_seconds"] == 8 * HOUR

    def test_registers_the_pending_embedding_set_with_expected_chunks(self):
        """Lineage exists from plan time — expected chunks == segments
        (the flow pairs with map-items at chunk_size 1)."""
        ctx = self._ctx()
        output = _prepare(
            ctx,
            NodeInput(
                data={
                    "duration_seconds": 8 * HOUR,
                    "asset_id": "a1",
                    "representation_id": "rep-1",
                }
            ),
        )
        ctx.assets.create_embedding_set.assert_called_once_with(
            "a1",
            model_id="titan-embed",
            model_version="2.0",
            representation_id="rep-1",
            sampling={"window_ms": 6000},
            expected_chunk_count=3,
            execution_id="exec-1",
        )
        # Downstream finalize references these via {{nodes.*.output.*}}.
        assert output.data["embedding_set_id"] == "es_test"
        assert output.data["asset_id"] == "a1"

    def test_missing_asset_identity_is_a_contract_error_when_registering(self):
        with pytest.raises(NodeContractError, match="asset identity"):
            _prepare(self._ctx(), NodeInput(data={"duration_seconds": 60}))

    def test_registration_can_be_disabled_for_plan_only_use(self):
        ctx = self._ctx(register_embedding_set=False)
        output = _prepare(ctx, NodeInput(data={"duration_seconds": 60}))
        ctx.assets.create_embedding_set.assert_not_called()
        assert output.data["embedding_set_id"] == ""

    def test_duration_resolves_via_configured_dot_path(self):
        output = _prepare(
            self._ctx(duration_path="media.duration"),
            NodeInput(data={"media": {"duration": 2 * HOUR}, "asset_id": "a1"}),
        )
        assert output.data["segment_count"] == 1

    def test_missing_duration_is_a_contract_error(self):
        with pytest.raises(NodeContractError, match="duration"):
            _prepare(self._ctx(), NodeInput(data={}))

    def test_missing_model_identity_is_a_contract_error(self):
        with pytest.raises(NodeContractError, match="model_id"):
            _prepare(
                FakeCtx(config={"model_version": "1"}),
                NodeInput(data={"duration_seconds": 60}),
            )
