"""POST /assets/resolve — the ``refs`` form, and ``domain.ref_resolution`` behind it.

Pins the two things that make the overlay trustworthy:

1. **Completeness of the overlap read.** A row that starts BEFORE the extent but runs
   into it is returned — the case a start-only query would miss. On lanes the reader
   (``LaneRepository.read_range``) owns that reach-back (``max_span_ms``); the resolver
   asks for the extent itself and projects relative times.
2. **Namespace-agnostic selection.** The same extent yields rows from every production
   lane, or only from the lanes named, and ``versions`` reads pinned versions after a
   republish.

Plus the per-item contract: a malformed ref, a missing asset and an entity ref each get
their own 207 item and never fail the batch.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from domain.ref_resolution import extent_window_ms, resolve_ref

from shared_utilities.refs import parse_ref

# ---------------------------------------------------------------------------
# In-memory repository with the real key arithmetic
# ---------------------------------------------------------------------------


def _row(seg_id: str, start_ms: int, end_ms: int, **payload):
    return {
        "segment_id": seg_id,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "time_range": {
            "start_time": {"value": start_ms, "rate": 1000},
            "duration": {"value": end_ms - start_ms, "rate": 1000},
        },
        "payload": payload,
    }


class FakeRepo:
    """Asset cores plus lanes, with the lane reader's range semantics (overlap test on
    absolute ms; ``version`` reads the rows as of that version)."""

    def __init__(self):
        self.cores: dict[str, dict] = {}
        # asset -> ns -> {"versions": {v: rows}, "production": v|None, "pending": [v]}
        self.lanes: dict[str, dict[str, dict]] = {}
        self.windows: list[tuple[int, int]] = []

    def add_asset(self, asset_id, **core):
        self.cores[asset_id] = {"asset_id": asset_id, "title": asset_id, **core}

    def add_lane(self, asset_id, ns, version, rows, *, production=True):
        lane = self.lanes.setdefault(asset_id, {}).setdefault(
            ns, {"versions": {}, "production": None, "pending": []}
        )
        lane["versions"][version] = sorted(
            ({**r, "ver": version} for r in rows), key=lambda r: r["start_ms"]
        )
        if production:
            lane["production"] = version
        else:
            lane["pending"].append(version)

    # -- AssetRepository slice --
    def find_meta_core(self, tenant_id, asset_id):
        return self.cores.get(asset_id)

    def get_asset_tree(self, tenant_id, asset_id):
        return [self.cores[asset_id]] if asset_id in self.cores else []

    # -- LaneRepository slice --
    def list_lane_states(self, tenant_id, asset_id):
        return [
            {
                "namespace": ns,
                "latest": max(lane["versions"]),
                "origin_ns": None,
                "production_count": 1 if lane["production"] is not None else 0,
            }
            for ns, lane in self.lanes.get(asset_id, {}).items()
        ]

    def list_pending(self, tenant_id, asset_id, namespace, *, limit=50):
        pending = sorted(self.lanes[asset_id][namespace]["pending"], reverse=True)
        return [{"version": v} for v in pending[:limit]], None

    def _overlapping(self, rows, lo, hi):
        self.windows.append((lo, hi))
        return SimpleNamespace(rows=[r for r in rows if r["start_ms"] < hi and r["end_ms"] > lo])

    def read_range(self, tenant_id, asset_id, namespace, lo, hi, *, version=None):
        lane = self.lanes[asset_id][namespace]
        return self._overlapping(lane["versions"][version or lane["production"]], lo, hi)

    def read_range_with_pending(self, tenant_id, asset_id, namespace, lo, hi, *, pending):
        return self._overlapping(self.lanes[asset_id][namespace]["versions"][pending], lo, hi)


def _seg(asset_id, start_s, dur_s=None):
    if dur_s is None:
        extent = {"kind": "time_point", "time": {"value": start_s, "rate": 1}}
    else:
        extent = {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": start_s, "rate": 1},
                "duration": {"value": dur_s, "rate": 1},
            },
        }
    return parse_ref({"kind": "asset_segment", "assetId": asset_id, "extent": extent})


@pytest.fixture
def repo():
    r = FakeRepo()
    r.add_asset("a1", asset_type="video")
    # Transcript: 1 s lines. Stories: one long story 50 s-120 s.
    r.add_lane(
        "a1",
        "audio.transcript",
        4,
        [_row(f"t{i}", i * 1000, (i + 1) * 1000, label=f"line {i}") for i in range(0, 200)],
    )
    r.add_lane("a1", "editorial.stories", 7, [_row("story-1", 50_000, 120_000, headline="Big")])
    r.add_lane("a1", "audio.speaker-turns", 2, [_row("turn-1", 79_000, 86_000, speaker="s0")])
    return r


# ---------------------------------------------------------------------------
# Completeness of the bounded read
# ---------------------------------------------------------------------------


def test_a_row_starting_before_the_extent_but_overlapping_it_is_returned(repo):
    """The whole reason max_duration_ms exists: a 50-120 s story overlaps 80-105 s."""
    res = resolve_ref(
        repo, _seg("a1", 80, 25), tenant_id="t", lanes=repo, include={"segmentMetadata"}
    )
    assert res.decision == "resolved"
    lanes = {lane.namespace: lane for lane in res.segment_metadata}
    assert [r["id"] for r in lanes["editorial.stories"].rows] == ["story-1"]
    assert lanes["editorial.stories"].rows[0]["coverage"] == "partial"
    # The window the lane reader was asked for is the extent itself; reaching back for
    # rows that start earlier is the reader's job (max_span_ms), not the resolver's.
    assert (80_000, 105_000) in repo.windows


def test_transcript_lines_fully_inside_are_within_edges_are_partial(repo):
    res = resolve_ref(
        repo, _seg("a1", 80.5, 3), tenant_id="t", lanes=repo, include={"segmentMetadata"}
    )
    lanes = {lane.namespace: lane for lane in res.segment_metadata}
    rows = lanes["audio.transcript"].rows
    assert [r["id"] for r in rows] == ["t80", "t81", "t82", "t83"]
    assert [r["coverage"] for r in rows] == ["partial", "within", "within", "partial"]


def test_time_point_resolves_by_containment(repo):
    res = resolve_ref(repo, _seg("a1", 82), tenant_id="t", lanes=repo, include={"segmentMetadata"})
    lanes = {lane.namespace: [r["id"] for r in lane.rows] for lane in res.segment_metadata}
    assert lanes == {
        "audio.transcript": ["t82"],
        "editorial.stories": ["story-1"],
        "audio.speaker-turns": ["turn-1"],
    }


def test_nothing_overlapping_yields_empty_lanes_not_errors(repo):
    # Past the 200 s transcript and the 50-120 s story: every lane answers, none has rows.
    res = resolve_ref(
        repo, _seg("a1", 250, 2), tenant_id="t", lanes=repo, include={"segmentMetadata"}
    )
    assert len(res.segment_metadata) == 3
    assert all(lane.rows == [] for lane in res.segment_metadata)


def test_a_time_point_on_a_lane_with_long_rows_still_finds_them(repo):
    repo.add_lane("a1", "legacy.lane", 1, [_row("l1", 0, 90_000)])
    res = resolve_ref(
        repo,
        _seg("a1", 80, 5),
        tenant_id="t",
        lanes=repo,
        include={"segmentMetadata"},
        namespaces={"legacy.lane"},
    )
    assert [r["id"] for r in res.segment_metadata[0].rows] == ["l1"]


# ---------------------------------------------------------------------------
# Namespace-agnostic selection, aliases and pinned versions
# ---------------------------------------------------------------------------


def test_namespaces_filter_limits_the_overlay(repo):
    res = resolve_ref(
        repo,
        _seg("a1", 82),
        lanes=repo,
        tenant_id="t",
        include={"segmentMetadata"},
        namespaces={"audio.transcript"},
    )
    assert [lane.namespace for lane in res.segment_metadata] == ["audio.transcript"]


def test_pinned_versions_read_the_rows_a_run_saw_after_a_republish(repo):
    # Republish the story lane with the story moved; v7 still holds the old row.
    repo.add_lane("a1", "editorial.stories", 8, [_row("story-1b", 0, 10_000, headline="Moved")])
    live = resolve_ref(
        repo,
        _seg("a1", 82),
        lanes=repo,
        tenant_id="t",
        include={"segmentMetadata"},
        namespaces={"editorial.stories"},
    )
    assert live.segment_metadata[0].version == 8
    assert live.segment_metadata[0].rows == []
    pinned = resolve_ref(
        repo,
        _seg("a1", 82),
        lanes=repo,
        tenant_id="t",
        include={"segmentMetadata"},
        versions={"editorial.stories": 7},
    )
    assert pinned.segment_metadata[0].version == 7
    assert [r["id"] for r in pinned.segment_metadata[0].rows] == ["story-1"]


def test_candidate_alias_reads_candidate_versions(repo):
    repo.add_lane("a1", "editorial.stories", 9, [_row("draft", 80_000, 81_000)], production=False)
    res = resolve_ref(
        repo,
        _seg("a1", 80, 1),
        lanes=repo,
        tenant_id="t",
        include={"segmentMetadata"},
        alias="candidate",
        namespaces={"editorial.stories"},
    )
    assert res.segment_metadata[0].version == 9


def test_lane_and_row_caps(repo):
    res = resolve_ref(
        repo,
        _seg("a1", 0, 200),
        lanes=repo,
        tenant_id="t",
        include={"segmentMetadata"},
        max_lanes=1,
        max_rows=10,
    )
    assert len(res.segment_metadata) == 1  # sorted namespaces, so audio.speaker-turns first
    res = resolve_ref(
        repo,
        _seg("a1", 0, 200),
        lanes=repo,
        tenant_id="t",
        include={"segmentMetadata"},
        namespaces={"audio.transcript"},
        max_rows=10,
    )
    assert res.segment_metadata[0].truncated is True
    assert len(res.segment_metadata[0].rows) == 10


def test_display_and_asset_metadata(repo):
    repo.cores["a1"]["metadata"] = {"technical.video": {"width": 1920}, "descriptive": {"x": 1}}
    res = resolve_ref(
        repo,
        parse_ref({"kind": "asset", "assetId": "a1"}),
        lanes=repo,
        tenant_id="t",
        include={"display", "assetMetadata"},
        namespaces={"technical.video"},
    )
    assert res.asset["id"] == "a1" and res.asset["type"] == "video"
    assert res.asset_metadata == [{"namespace": "technical.video", "fields": {"width": 1920}}]
    assert res.segment_metadata is None  # an asset has no extent to overlay


def test_decisions_for_missing_asset_and_entity(repo):
    assert (
        resolve_ref(repo, _seg("nope", 1), tenant_id="t", lanes=repo, include={"display"}).decision
        == "no_match"
    )
    ent = parse_ref({"kind": "entity", "entityId": "e"})
    assert (
        resolve_ref(repo, ent, tenant_id="t", lanes=repo, include={"display"}).decision
        == "unsupported"
    )


def test_extent_window_for_non_time_extents():
    page = parse_ref(
        {
            "kind": "asset_segment",
            "assetId": "a",
            "extent": {"kind": "page_range", "pageStart": 1, "pageEnd": 2},
        }
    )
    assert extent_window_ms(page.extent) is None
    region_frame = parse_ref(
        {
            "kind": "asset_segment",
            "assetId": "a",
            "extent": {
                "kind": "region",
                "box": {"x": 0, "y": 0, "width": 1, "height": 1},
                "frameTime": {"value": 8, "rate": 1},
            },
        }
    )
    assert extent_window_ms(region_frame.extent) == (8000, None)


# ---------------------------------------------------------------------------
# Route: the refs body form
# ---------------------------------------------------------------------------


def _event(body: dict) -> dict:
    return {
        "httpMethod": "POST",
        "path": "/assets/resolve",
        "resource": "/assets/resolve",
        "pathParameters": None,
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-refs-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _invoke(event, lambda_context):
    import api.handler as h

    result = h.handler(event, lambda_context)
    return result["statusCode"], json.loads(result["body"])


@patch("api.routes.resolve_batch.get_current_context")
def test_refs_form_returns_207_with_per_item_decisions(mock_ctx, repo, lambda_context, monkeypatch):
    import api.routes.resolve_batch as rb

    monkeypatch.setattr(rb, "_repository", repo)
    monkeypatch.setattr(rb, "_lanes", repo)
    mock_ctx.return_value = MagicMock(tenant_id="t", user_id="u1", correlation_id="req-refs-1")

    good = {
        "kind": "asset_segment",
        "assetId": "a1",
        "extent": {"kind": "time_point", "time": {"value": 82, "rate": 1}},
    }
    status, body = _invoke(
        _event(
            {
                "refs": [
                    good,
                    {"kind": "asset", "assetId": "missing"},
                    {
                        "kind": "asset_segment",
                        "assetId": "a1",
                        "namespace": "x.y",
                        "extent": good["extent"],
                    },
                    {"kind": "entity", "entityId": "e"},
                ],
                "include": ["display", "segmentMetadata"],
                "namespaces": ["editorial.stories"],
            }
        ),
        lambda_context,
    )
    assert status == 207
    results = body["data"]["results"]
    assert [r["decision"] for r in results] == ["resolved", "no_match", "invalid", "unsupported"]
    first = results[0]
    assert first["refKey"] == "ASEG#a1#P#0000000082000000"
    assert first["asset"]["id"] == "a1"
    lanes = first["segmentMetadata"]
    assert [lane["namespace"] for lane in lanes] == ["editorial.stories"]
    assert lanes[0]["rows"][0]["payload"] == {"headline": "Big"}  # schema keys preserved
    assert "provenance is not identity" in results[2]["error"]["reason"]


@patch("api.routes.resolve_batch.get_current_context")
def test_refs_form_rejects_both_or_neither_list(mock_ctx, repo, lambda_context, monkeypatch):
    import api.routes.resolve_batch as rb

    monkeypatch.setattr(rb, "_repository", repo)
    monkeypatch.setattr(rb, "_lanes", repo)
    mock_ctx.return_value = MagicMock(tenant_id="t", user_id="u1", correlation_id="r")
    status, _ = _invoke(
        _event({"refs": [], "requests": [], "accepts": ["proxy/viewing"]}), lambda_context
    )
    assert status == 400
    status, _ = _invoke(_event({"include": ["display"]}), lambda_context)
    assert status == 400


@patch("api.routes.resolve_batch.get_current_context")
def test_refs_form_caps_the_batch(mock_ctx, repo, lambda_context, monkeypatch):
    import api.routes.resolve_batch as rb

    monkeypatch.setattr(rb, "_repository", repo)
    monkeypatch.setattr(rb, "_lanes", repo)
    monkeypatch.setattr(rb, "MAX_RESOLVE_REFS", 2)
    mock_ctx.return_value = MagicMock(tenant_id="t", user_id="u1", correlation_id="r")
    status, body = _invoke(
        _event({"refs": [{"kind": "asset", "assetId": "a1"}] * 3}), lambda_context
    )
    assert status == 400


def _hydrate(repo, mock_ctx, monkeypatch, lambda_context, refs, *, can_read=True):
    import api.routes.resolve_batch as rb

    monkeypatch.setattr(rb, "_repository", repo)
    monkeypatch.setattr(rb, "_lanes", repo)
    mock_ctx.return_value = MagicMock(
        tenant_id="t",
        user_id="u1",
        correlation_id="r",
        has_permission=lambda p: can_read and p == "assets:read",
    )
    return _invoke(_event({"refs": refs, "include": ["display"]}), lambda_context)


@patch("api.routes.resolve_batch.get_current_context")
def test_hydration_mixed_batch_reports_result_and_trashed(
    mock_ctx, repo, lambda_context, monkeypatch
):
    repo.add_asset("live", asset_type="video", status="active")
    repo.add_asset("gone", asset_type="image", status="trashed")
    repo.add_asset("dying", asset_type="image", status="purging")
    refs = [
        {"kind": "asset", "assetId": "live"},
        {"kind": "asset", "assetId": "gone"},
        {"kind": "asset", "assetId": "dying"},
        {"kind": "asset", "assetId": "missing"},
        {
            "kind": "asset_segment",
            "assetId": "live",
            "extent": {"kind": "time_point", "time": {"value": 1, "rate": 1}},
        },
        {"kind": "entity", "entityId": "e"},
    ]

    status, body = _hydrate(repo, mock_ctx, monkeypatch, lambda_context, refs)

    assert status == 207
    results = body["data"]["results"]
    assert [r.get("result") for r in results] == [
        "found",
        "found",
        "not_found",
        "not_found",
        "found",
        None,
    ]
    live = results[0]["asset"]
    assert (live["id"], live["kind"], live["type"], live["status"], live["trashed"]) == (
        "live",
        "asset",
        "video",
        "active",
        False,
    )
    assert results[1]["asset"]["trashed"] is True
    assert results[4]["asset"]["kind"] == "asset_segment"
    assert results[5]["decision"] == "unsupported"


@patch("api.routes.resolve_batch.get_current_context")
def test_hydration_without_read_permission_is_no_access_and_leaks_nothing(
    mock_ctx, repo, lambda_context, monkeypatch
):
    repo.add_asset("live", asset_type="video", status="active")

    status, body = _hydrate(
        repo,
        mock_ctx,
        monkeypatch,
        lambda_context,
        [{"kind": "asset", "assetId": "live"}, {"kind": "asset", "assetId": "missing"}],
        can_read=False,
    )

    assert status == 207
    results = body["data"]["results"]
    assert [r["result"] for r in results] == ["no_access", "no_access"]
    assert all("asset" not in r for r in results)
    assert all(r["decision"] == "denied" for r in results)


@patch("api.routes.resolve_batch.get_current_context")
def test_hydration_accepts_one_hundred_refs_and_rejects_one_hundred_and_one(
    mock_ctx, repo, lambda_context, monkeypatch
):
    repo.add_asset("a1", asset_type="video", status="active")
    ref = {"kind": "asset", "assetId": "a1"}

    status, body = _hydrate(repo, mock_ctx, monkeypatch, lambda_context, [ref] * 100)
    assert status == 207
    assert len(body["data"]["results"]) == 100

    status, _ = _hydrate(repo, mock_ctx, monkeypatch, lambda_context, [ref] * 101)
    assert status == 400


def test_time_range_end_rounds_up_for_overlap_completeness():
    """Rows are projected at millisecond grain; an extent ending part-way through a
    millisecond must still query rows that start in that millisecond."""
    extent = parse_ref(
        {
            "kind": "asset_segment",
            "assetId": "a1",
            "extent": {
                "kind": "time_range",
                "timeRange": {
                    "start_time": {"value": 5000, "rate": 1000},
                    "duration": {"value": 700.4, "rate": 1000},
                },
            },
        }
    ).extent
    assert extent_window_ms(extent) == (5000, 5701)
