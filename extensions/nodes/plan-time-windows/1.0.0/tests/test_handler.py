"""The node's contract: where it reads the timeline from, and what it refuses.

`test_windows.py` covers the arithmetic. What matters here is that a MISSING or UNRESOLVED
input is refused rather than planned around — a single window covering nothing is the failure
that would look like success all the way to the consumer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "plan-time-windows"
    instance_id: str = "n_plan"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _run_with(config: dict[str, Any], data: dict[str, Any]):
    return _run(FakeCtx(config=config), NodeInput(data=data))


REGIONS = [{"start": i * 90.0, "end": i * 90.0 + 80.0} for i in range(20)]


class TestRegionsMode:
    def test_it_emits_items_the_map_node_reads_by_default(self) -> None:
        """`items` is map-items' default `items_path`, so the two compose with no config
        between them — which is the whole point of emitting a plain list."""
        out = _run_with({"windowSeconds": 360}, {"regions": REGIONS})

        assert out.data["window_count"] == len(out.data["items"])
        assert out.data["window_count"] > 1
        assert all({"index", "start", "end", "regions"} <= set(i) for i in out.data["items"])

    def test_it_reads_a_configured_path(self) -> None:
        out = _run_with(
            {"windowSeconds": 360, "regionsPath": "segment.speech"},
            {"segment": {"speech": REGIONS}},
        )

        assert out.data["window_count"] > 1

    def test_it_accepts_a_whole_value_reference(self) -> None:
        out = _run_with({"windowSeconds": 360, "regions": REGIONS}, {})

        assert out.data["window_count"] > 1

    def test_an_unresolved_reference_is_refused(self) -> None:
        """A literal '{{...}}' would plan one window covering nothing, and the consumer
        would then report an empty result rather than a wiring fault."""
        with pytest.raises(NodeContractError, match="did not resolve"):
            _run_with({"windowSeconds": 360, "regions": "{{nodes.segment.output.speech}}"}, {})

    def test_missing_regions_are_refused(self) -> None:
        with pytest.raises(NodeContractError, match="needs a region list"):
            _run_with({"windowSeconds": 360}, {"something_else": 1})

    def test_seamed_windows_are_reported_when_splitting(self) -> None:
        out = _run_with(
            {"windowSeconds": 360, "splitOversized": True},
            {"regions": [{"start": 0, "end": 1800}]},
        )

        assert out.data["window_count"] == 5
        assert out.data["seamed_windows"] == [0, 1, 2, 3, 4]

    def test_an_oversized_window_is_reported_rather_than_hidden(self) -> None:
        """Legitimate — a region longer than the budget cannot be grouped smaller — but it
        is what will hit the consumer's own limit, so it is named here."""
        out = _run_with({"windowSeconds": 360}, {"regions": [{"start": 0, "end": 1800}]})

        assert out.data["oversized_windows"] == [0]
        assert out.data["seamed_windows"] == []


class TestFixedMode:
    def test_it_plans_from_a_configured_duration(self) -> None:
        out = _run_with({"mode": "fixed", "windowSeconds": 720, "durationSeconds": 1800}, {})

        assert out.data["window_count"] == 3
        assert out.data["items"][-1]["end"] == 1800.0

    def test_it_plans_from_the_upstream_duration(self) -> None:
        out = _run_with({"mode": "fixed", "windowSeconds": 720}, {"duration_seconds": 1500.0})

        assert out.data["window_count"] == 3

    def test_a_missing_duration_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="needs a positive duration"):
            _run_with({"mode": "fixed", "windowSeconds": 720}, {})

    def test_fixed_mode_carries_no_regions(self) -> None:
        """It cuts arithmetically, so there are no units to carry — and claiming some would
        imply boundaries it did not respect."""
        out = _run_with({"mode": "fixed", "windowSeconds": 720, "durationSeconds": 1800}, {})

        assert all("regions" not in item for item in out.data["items"])


class TestWhatItRefuses:
    def test_an_unknown_mode_is_refused_not_defaulted(self) -> None:
        """The two modes differ in whether a boundary may land inside a unit, so guessing
        produces plausible wrong answers instead of an error."""
        with pytest.raises(NodeContractError, match="is not a planning mode"):
            _run_with({"mode": "dynamic", "windowSeconds": 360}, {"regions": REGIONS})

    def test_a_missing_window_budget_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="must be positive"):
            _run_with({}, {"regions": REGIONS})

    def test_a_non_numeric_budget_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="must be numbers"):
            _run_with({"windowSeconds": "six minutes"}, {"regions": REGIONS})


class TestItPassesIdentityThrough:
    def test_the_asset_and_audio_survive(self) -> None:
        """So a windowed stage keeps what it was given without the template re-threading
        it through every branch."""
        out = _run_with(
            {"windowSeconds": 360},
            {"regions": REGIONS, "asset_id": "a-1", "audio_s3_uri": "s3://b/k.wav"},
        )

        assert out.data["asset_id"] == "a-1"
        assert out.data["audio_uri"] == "s3://b/k.wav"
