"""await-lane-coverage: a bounded wait for a lane's head to reach the asset's end.

The Asset Service is a fake behind the real ``AssetAccessor``, serving the lane history
``GET /v1/assets/{id}/segments/versions`` (window appends with ``appends=true``, the edit
history without), paged; the clock is fake, so a wait of minutes runs instantly and its
length is asserted exactly.
"""

from __future__ import annotations

import logging
import pathlib
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import (
    AssetAccessor,
    NodeContext,
    NodeInput,
    NodePermanentError,
    NodeTransientError,
)

API = "https://api.example.test"
HOUR = "01a1431f51d3_d078d073925a"
#: 2026-11-18 20:00 to 21:00 UTC, as AssetMediaTimelineChanged carries them.
START_NS = "1795032000000000000"
END_NS = "1795035600000000000"
MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")


@dataclass
class Resp:
    status_code: int
    body: dict[str, Any]

    def json(self) -> dict[str, Any]:
        return self.body


def _append(to_ms: int, version: int) -> dict[str, Any]:
    return {
        "version": version,
        "kind": "append",
        "outcome": "production",
        "range": {"fromMs": to_ms - 60_000, "toMs": to_ms},
    }


class FakeLanes:
    """Lane history that grows by one window per check (``schedule``)."""

    def __init__(self, schedule: list[list[dict[str, Any]]], edits: list[dict] | None = None):
        self.schedule = schedule
        self.edits = edits or []
        self.check = 0
        self.urls: list[str] = []
        self.status = 200
        self.page_size = 2

    def get(self, url: str, **_kw: Any) -> Resp:
        self.urls.append(url)
        parsed = urlparse(url)
        assert parsed.path == f"/v1/assets/{HOUR}/segments/versions"
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        assert query["namespace"] == "audio.transcript"
        if self.status != 200:
            return Resp(self.status, {"error": {"message": "x"}})
        appends = query.get("appends") == "true"
        if appends and not query.get("cursor"):
            self.check += 1
        index = min(self.check, len(self.schedule)) - 1
        if index < 0 or self.schedule[index] is None:
            return Resp(404, {"error": {"message": "no lane"}})
        items = self.schedule[index] if appends else self.edits
        offset = int(query.get("cursor") or 0)
        page = items[offset : offset + self.page_size]
        cursor = str(offset + self.page_size) if offset + self.page_size < len(items) else None
        return Resp(200, {"data": {"items": page, "pagination": {"nextCursor": cursor}}})


@pytest.fixture
def clock(monkeypatch):
    state = {"now": 1000.0, "sleeps": []}

    def _sleep(seconds: float) -> None:
        state["sleeps"].append(seconds)
        state["now"] += seconds

    monkeypatch.setattr(h, "_sleep", _sleep)
    monkeypatch.setattr(h, "_monotonic", lambda: state["now"])
    return state


def _run(lanes: FakeLanes, **overrides: Any):
    config = {
        "assetId": HOUR,
        "namespace": "audio.transcript",
        "startNs": START_NS,
        "endNs": END_NS,
        "maxWaitSeconds": 600,
        "pollSeconds": 20,
        "onTimeout": "proceed",
        **overrides,
    }
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="await-lane-coverage",
        instance_id="n_ready",
        version="1.1.0",
        config=config,
        logger=logging.getLogger("await-lane-coverage-test"),
    )
    ctx.assets = AssetAccessor(
        content_bucket="content", tenant_id="t-1", http_client=lanes, asset_service_url=API
    )
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST)
    return out


def _windows(last_end_ms: int) -> list[dict[str, Any]]:
    """Every window of the hour up to ``last_end_ms``, newest first."""
    return [_append(t, t // 60_000) for t in range(last_end_ms, 0, -60_000)]


def test_target_ms_from_nanosecond_strings():
    assert h.target_ms(START_NS, END_NS) == 3_600_000
    assert h.target_ms(1_000_000_000, 1_500_000_000) == 500


@pytest.mark.parametrize(("start", "end"), [("", END_NS), (START_NS, "x"), (END_NS, START_NS)])
def test_bad_bounds_are_refused(start, end):
    with pytest.raises(NodePermanentError):
        h.target_ms(start, end)


def test_ready_on_the_first_check(clock):
    out = _run(FakeLanes([_windows(3_600_000)]))
    assert out.data == {
        "ready": True,
        "waited_seconds": 0.0,
        "head_ms": 3_600_000,
        "target_ms": 3_600_000,
        "checks": 1,
    }
    assert clock["sleeps"] == []


def test_ready_after_three_checks_proceeds_the_moment_it_is_covered(clock):
    lanes = FakeLanes([_windows(3_480_000), _windows(3_540_000), _windows(3_600_000)])
    out = _run(lanes)
    assert out.data["ready"] is True
    assert out.data["checks"] == 3
    assert out.data["waited_seconds"] == 40.0
    assert clock["sleeps"] == [20, 20]


def test_within_the_tolerance_is_ready(clock):
    out = _run(FakeLanes([_windows(3_600_000 - 60_000) + [_append(3_599_200, 99)]]))
    assert out.data["ready"] is True and out.data["head_ms"] == 3_599_200


def test_the_head_is_the_largest_committed_range_across_every_page(clock):
    # Out-of-order commits: the newest version is not the latest window.
    items = [_append(3_540_000, 60), _append(3_600_000, 59), _append(3_480_000, 58)]
    lanes = FakeLanes([items])
    lanes.page_size = 1
    assert _run(lanes).data["head_ms"] == 3_600_000


def test_an_edit_or_promotion_counts_and_a_pending_version_does_not(clock):
    edits = [
        {"version": 70, "kind": "edit", "outcome": "pending", "range": {"fromMs": 0, "toMs": 3_600_000}},
        {"version": 71, "kind": "promote", "outcome": "production", "range": {"fromMs": 0, "toMs": 3_550_000}},
    ]  # fmt: skip
    out = _run(FakeLanes([_windows(3_480_000)], edits=edits), maxWaitSeconds=0)
    assert out.data["head_ms"] == 3_550_000
    assert out.data["ready"] is False


def test_not_ready_at_the_limit_proceeds(clock, caplog):
    lanes = FakeLanes([_windows(3_540_000)])  # the last window was silent
    with caplog.at_level(logging.WARNING):
        out = _run(lanes, maxWaitSeconds=60)
    assert out.status == "completed"
    assert out.data["ready"] is False
    assert out.data["head_ms"] == 3_540_000
    assert out.data["waited_seconds"] == 60.0
    assert out.data["checks"] == 4
    assert sum(clock["sleeps"]) == 60
    assert "proceeding" in caplog.text


def test_the_last_sleep_is_cut_to_the_limit(clock):
    _run(FakeLanes([_windows(60_000)]), maxWaitSeconds=50, pollSeconds=20)
    assert clock["sleeps"] == [20, 20, 10]


def test_not_ready_at_the_limit_with_fail_raises(clock):
    with pytest.raises(NodePermanentError, match="3540000 ms of 3600000 ms"):
        _run(FakeLanes([_windows(3_540_000)]), maxWaitSeconds=40, onTimeout="fail")


def test_zero_wait_checks_once(clock):
    out = _run(FakeLanes([_windows(60_000)]), maxWaitSeconds=0)
    assert out.data["checks"] == 1 and clock["sleeps"] == []


def test_no_lane_yet_is_not_ready(clock):
    lanes = FakeLanes([None, _windows(3_600_000)])
    out = _run(lanes)
    assert out.data["ready"] is True and out.data["checks"] == 2
    first = _run(FakeLanes([None]), maxWaitSeconds=0)
    assert first.data["head_ms"] is None and first.data["ready"] is False


def test_a_lane_with_no_committed_write_is_not_ready(clock):
    out = _run(FakeLanes([[]]), maxWaitSeconds=0)
    assert out.data["head_ms"] is None and out.data["ready"] is False


@pytest.mark.parametrize("status", [500, 503, 403])
def test_a_failed_read_is_transient(clock, status):
    lanes = FakeLanes([_windows(60_000)])
    lanes.status = status
    with pytest.raises(NodeTransientError):
        _run(lanes)


@pytest.mark.parametrize(
    "overrides",
    [
        {"assetId": "{{nodes.hour_complete.output.params.asset_id}}"},
        {"startNs": "{{nodes.hour_complete.output.params.start}}"},
        {"maxWaitSeconds": 841},
        {"maxWaitSeconds": -1},
        {"pollSeconds": 0},
        {"toleranceMs": True},
        {"onTimeout": "wait"},
    ],
)
def test_configuration_errors_are_permanent(clock, overrides):
    with pytest.raises(NodePermanentError):
        _run(FakeLanes([_windows(60_000)]), **overrides)


def test_the_manifest_matches_the_design():
    assert MANIFEST["compute"]["profile"] == "BACKGROUND"
    assert MANIFEST["compute"]["memory_mb"] == 256
    assert MANIFEST["compute"]["timeout_seconds"] == 900
    assert MANIFEST["max_retries"] == 2
    assert MANIFEST["category"] == "flow"
    assert "consumes" not in MANIFEST
    params = {p["name"]: p for p in MANIFEST["parameters"]}
    assert params["maxWaitSeconds"]["max"] == h.MAX_WAIT_SECONDS == 840
    assert params["maxWaitSeconds"]["default"] == 600
    assert params["pollSeconds"]["default"] == 20
    assert params["toleranceMs"]["default"] == 1000
    assert params["onTimeout"]["default"] == "proceed"


# ---------------------------------------------------------------- targetMs (1.1.0)


def test_an_explicit_target_replaces_the_timeline_bounds(clock):
    lanes = FakeLanes([_windows(60_000)])
    out = _run(lanes, targetMs=60_000, startNs="", endNs="")
    assert out.data["ready"] is True
    assert out.data["target_ms"] == 60_000
    assert out.data["checks"] == 1


def test_a_target_of_zero_is_ready_at_once_without_a_lane_read(clock):
    lanes = FakeLanes([None])
    out = _run(lanes, targetMs=0, startNs="", endNs="")
    assert out.data == {
        "ready": True,
        "waited_seconds": 0.0,
        "head_ms": None,
        "target_ms": 0,
        "checks": 0,
    }
    assert lanes.urls == [] and clock["sleeps"] == []


def test_an_explicit_target_not_reached_waits_like_the_bounds(clock):
    lanes = FakeLanes([_windows(60_000)])
    out = _run(lanes, targetMs=3_600_000, maxWaitSeconds=40)
    assert out.data["ready"] is False and out.data["checks"] == 3


@pytest.mark.parametrize("value", ["{{nodes.classify.output.target_ms}}", -1, "soon", True])
def test_a_bad_target_is_permanent(clock, value):
    with pytest.raises(NodePermanentError):
        _run(FakeLanes([_windows(60_000)]), targetMs=value)


@pytest.mark.parametrize("value", [None, ""])
def test_a_blank_target_uses_the_timeline_bounds(clock, value):
    out = _run(FakeLanes([_windows(3_600_000)]), targetMs=value)
    assert out.data["target_ms"] == 3_600_000
