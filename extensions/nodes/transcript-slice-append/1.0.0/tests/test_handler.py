"""Slice ownership, merge, and read-merge-publish against a fake Asset Service lane."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeInput, NodePermanentError

_run = h.handler.__wrapped__
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def _cue(start: float, end: float, text: str) -> dict[str, Any]:
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1},
            "duration": {"value": end - start, "rate": 1},
        },
        "payload": {"label": text},
    }


def test_only_cues_that_start_in_the_slice_are_kept_in_asset_time():
    # A stem that starts 2 s before its slice [15 s, 30 s) at 13 s on the asset.
    cues = [
        _cue(0.5, 1.8, "lead"),
        _cue(2.4, 6.0, "first"),
        _cue(16.5, 18.0, "last"),
        _cue(17.2, 18.9, "tail"),
    ]
    items = h.slice_items(cues, offset_ms=13000, slice_start_ms=15000, slice_end_ms=30000)
    assert [i["payload"]["label"] for i in items] == ["first", "last"]
    assert items[0]["timeRange"]["start_time"] == {"value": 15400, "rate": 1000}
    assert items[0]["timeRange"]["duration"] == {"value": 3600, "rate": 1000}
    assert [i["id"] for i in items] == ["tx-15000-0", "tx-15000-1"]


def test_a_cue_across_the_slice_edges_keeps_the_words_that_start_inside():
    # One long cue over unpaused speech covering the whole 19 s stem (asset 13-32 s):
    # 19 four-letter words, one per second, by character position.
    text = " ".join(f"w{n:03d}" for n in range(19))
    [item] = h.slice_items(
        [_cue(0.0, 19.0, text)], offset_ms=13000, slice_start_ms=15000, slice_end_ms=30000
    )
    words = item["payload"]["label"].split()
    assert words[0] == "w002" and words[-1] == "w016"  # 15 s .. 29 s
    start = item["timeRange"]["start_time"]["value"]
    end = start + item["timeRange"]["duration"]["value"]
    assert start == 15000 and end == 30000


def test_neighbouring_chunks_publish_each_word_once():
    # Words named by the asset second they are spoken at, one per second.
    def stem(first_second: int, count: int) -> dict[str, Any]:
        return _cue(0.0, float(count), " ".join(f"w{first_second + n:03d}" for n in range(count)))

    a = h.slice_items([stem(0, 17)], offset_ms=0, slice_start_ms=0, slice_end_ms=15000)
    b = h.slice_items([stem(13, 19)], offset_ms=13000, slice_start_ms=15000, slice_end_ms=30000)
    words_a = a[0]["payload"]["label"].split()
    words_b = b[0]["payload"]["label"].split()
    assert words_a[-1] == "w014" and words_b[0] == "w015"
    assert not set(words_a) & set(words_b)


def test_merge_replaces_only_its_own_slice():
    existing = [
        {
            "id": "a",
            "startMs": 1000,
            "timeRange": h._time_range_ms(1000, 2000),
            "payload": {"label": "x"},
        },
        {"id": "old", "startMs": 16000, "timeRange": h._time_range_ms(16000, 17000), "payload": {}},
        {"id": "c", "startMs": 31000, "timeRange": h._time_range_ms(31000, 32000), "payload": {}},
    ]
    new = [
        {"id": "tx-15000-0", "timeRange": h._time_range_ms(15400, 19000), "payload": {"label": "n"}}
    ]
    merged = h.merge(existing, new, slice_start_ms=15000, slice_end_ms=30000)
    assert [m.get("id") for m in merged] == ["a", "tx-15000-0", "c"]


@dataclass
class _Resp:
    status_code: int
    body: Any = None

    def json(self):
        return self.body

    @property
    def text(self):
        return json.dumps(self.body)


@dataclass
class FakeLane:
    """One lane: production rows + version; POST publishes, honouring ``base``."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    version: int | None = None
    #: Called before each POST is applied, to simulate another chunk publishing.
    interloper: Any = None
    posts: list[dict[str, Any]] = field(default_factory=list)
    lagging_reads: int = 0

    def get(self, url: str):
        if self.version is None and not self.rows:
            return _Resp(404, {"error": {"code": "NOT_FOUND"}})  # no lane yet
        items = [
            {
                "id": r["id"],
                "startMs": h._bounds_ms(r)[0],
                "timeRange": r["timeRange"],
                "payload": r["payload"],
            }
            for r in self.rows
        ]
        if self.lagging_reads:
            # The alias already names the new version, but the rows query has not caught
            # up with it (eventually consistent): the read sees none of its rows.
            self.lagging_reads -= 1
            visible = []
        else:
            visible = items
        groups = [{"namespace": "audio.transcript", "productionCount": len(items)}]
        return _Resp(
            200,
            {"data": {"groups": groups, "segments": {"version": self.version, "items": visible}}},
        )

    def post(self, url: str, json: dict[str, Any]):  # noqa: A002
        self.posts.append(json)
        if self.interloper:
            interloper, self.interloper = self.interloper, None
            interloper(self)
        base = json.get("base")
        if base and base["version"] != self.version:
            return _Resp(409, {"error": {"code": "SEGMENT_STALE_BASE"}})
        self.rows = [dict(i, id=i.get("id") or f"gen-{n}") for n, i in enumerate(json["items"])]
        self.version = (self.version or 0) + 1
        return _Resp(201, {"data": {"version": self.version}})


class _Ctx:
    def __init__(self, lane: FakeLane, **config: Any):
        self.http, self.config = (
            lane,
            {
                "assetId": "ast-1",
                "timeOffsetMs": "13000",
                "sliceStartMs": "15000",
                "sliceEndMs": "30000",
                **config,
            },
        )
        self.logger, self.node_run_id = MagicMock(), "run-1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSET_SERVICE_URL", "https://api/x")
    monkeypatch.setattr(h.time, "sleep", lambda _s: None)


def _chunk(*cues):
    return NodeInput(data={"segments": list(cues), "asset_id": "ast-1"})


def test_the_first_chunk_creates_the_lane():
    lane = FakeLane()
    out = _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "hello")))
    assert out.data["status"] == "published" and out.data["version"] == 1
    assert "base" not in lane.posts[0]  # nothing to base on yet
    assert [r["id"] for r in lane.rows] == ["tx-15000-0"]
    assert lane.posts[0]["producedBy"]["runId"] == "run-1"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="written", label="published")


def test_a_later_chunk_keeps_the_other_slices_and_bases_on_the_version():
    lane = FakeLane(
        rows=[
            {"id": "tx-0-0", "timeRange": h._time_range_ms(1000, 2000), "payload": {"label": "a"}}
        ],
        version=4,
    )
    _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "b")))
    assert lane.posts[0]["base"] == {"alias": "production", "version": 4}
    assert [r["id"] for r in lane.rows] == ["tx-0-0", "tx-15000-0"]


def test_a_concurrent_chunk_is_retried_and_both_survive():
    lane = FakeLane(rows=[], version=1)

    def other_chunk_publishes(fake):
        fake.rows = fake.rows + [
            {"id": "tx-30000-0", "timeRange": h._time_range_ms(31000, 32000), "payload": {}}
        ]
        fake.version += 1

    lane.interloper = other_chunk_publishes
    out = _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "b")))
    assert out.data["attempts"] == 2
    assert sorted(r["id"] for r in lane.rows) == ["tx-15000-0", "tx-30000-0"]


def test_two_chunks_creating_the_lane_at_once_are_caught_by_the_read_back():
    lane = FakeLane()
    real_post = lane.post
    calls = {"n": 0}

    def post(url, json):  # noqa: A002
        response = real_post(url, json)
        calls["n"] += 1
        if calls["n"] == 1:
            # Another chunk's unguarded first write lands right after ours, from an
            # empty read, and drops our rows.
            lane.rows = [
                {"id": "tx-30000-0", "timeRange": h._time_range_ms(31000, 32000), "payload": {}}
            ]
            lane.version += 1
        return response

    lane.post = post
    out = _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "b")))
    assert out.data["attempts"] == 2
    assert sorted(r["id"] for r in lane.rows) == ["tx-15000-0", "tx-30000-0"]


def test_a_lane_creator_overwritten_after_its_read_back_is_caught_by_the_settle_check(
    monkeypatch,
):
    """Found live: chunk 0 created the lane and confirmed it; chunk 1, which had also read
    'no lane', published its own first version a second later and dropped chunk 0's row."""
    lane = FakeLane()
    reads = {"n": 0}
    real_get = lane.get

    def get(url):
        reads["n"] += 1
        if reads["n"] == 3:  # after our publish and first read-back: the other creator lands
            lane.rows = [
                {"id": "tx-30000-0", "timeRange": h._time_range_ms(31000, 32000), "payload": {}}
            ]
            lane.version += 1
        return real_get(url)

    lane.get = get
    slept: list[float] = []
    monkeypatch.setattr(h.time, "sleep", slept.append)
    out = _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "b")))
    assert h.DEFAULT_SETTLE_SECONDS in slept
    assert out.data["attempts"] == 2
    assert sorted(r["id"] for r in lane.rows) == ["tx-15000-0", "tx-30000-0"]
    assert lane.posts[1]["base"] == {"alias": "production", "version": 2}  # guarded this time


def test_a_rerun_replaces_its_own_slice():
    lane = FakeLane(
        rows=[
            {
                "id": "tx-15000-0",
                "timeRange": h._time_range_ms(15500, 16000),
                "payload": {"label": "old"},
            }
        ],
        version=2,
    )
    _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "new")))
    assert [r["payload"]["label"] for r in lane.rows] == ["new"]


def test_no_speech_on_an_empty_lane_publishes_nothing():
    lane = FakeLane()
    out = _run(_Ctx(lane), _chunk())
    assert out.data["status"] == "empty" and lane.posts == []
    assert_output_matches_manifest(out.data, _MANIFEST, handle="written", label="empty")


def test_a_large_lane_is_published_as_an_assembly(monkeypatch):
    monkeypatch.setattr(h, "MAX_ITEMS_PER_CALL", 2)
    lane = FakeLane(
        rows=[
            {"id": f"r{i}", "timeRange": h._time_range_ms(i * 100, i * 100 + 50), "payload": {}}
            for i in range(3)
        ],
        version=3,
    )
    published: list[list[str]] = []
    staged: list[dict[str, Any]] = []

    def post(url, json):  # noqa: A002
        lane.posts.append(json)
        if url.endswith("/commit"):
            lane.rows = [dict(i) for i in staged]
            lane.version += 1
            published.append([i["id"] for i in staged])
            return _Resp(200, {"data": {"version": lane.version}})
        assert json["commit"] is False and "base" not in json
        staged.extend(json["items"])
        return _Resp(201, {"data": {"version": 9}})

    lane.post = post
    out = _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "b")))
    assert out.data["status"] == "published"
    assert published == [["r0", "r1", "r2", "tx-15000-0"]]
    assert lane.posts[-1]["version"] == 9


@pytest.mark.parametrize("bad", ["{{nodes.t.output.params.item.offset_ms}}", "-1", "1.5", ""])
def test_an_unusable_time_fails_before_writing(bad):
    lane = FakeLane()
    with pytest.raises(NodePermanentError):
        _run(_Ctx(lane, timeOffsetMs=bad), _chunk(_cue(3.0, 5.0, "b")))
    assert lane.posts == []


def test_a_rejected_write_is_permanent():
    lane = FakeLane()
    lane.post = lambda url, json: _Resp(422, {"error": {"code": "VALIDATION"}})  # noqa: A002
    with pytest.raises(NodePermanentError, match="rejected"):
        _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "b")))


def test_a_read_that_lags_the_version_is_retried_rather_than_merged():
    """Found live: a read saw version 3 but none of its rows; merging that published
    one slice over three and two slices vanished."""
    lane = FakeLane(
        rows=[
            {"id": "tx-30000-0", "timeRange": h._time_range_ms(31000, 32000), "payload": {}},
            {"id": "tx-60000-0", "timeRange": h._time_range_ms(61000, 62000), "payload": {}},
        ],
        version=3,
        lagging_reads=2,
    )
    _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "b")))
    assert sorted(r["id"] for r in lane.rows) == ["tx-15000-0", "tx-30000-0", "tx-60000-0"]
    assert lane.posts[0]["base"] == {"alias": "production", "version": 3}


def test_a_read_that_never_catches_up_fails_instead_of_merging(monkeypatch):
    lane = FakeLane(
        rows=[{"id": "tx-30000-0", "timeRange": h._time_range_ms(31000, 32000), "payload": {}}],
        version=3,
        lagging_reads=100,
    )
    with pytest.raises(RuntimeError, match="incomplete"):
        _run(_Ctx(lane), _chunk(_cue(3.0, 5.0, "b")))
    assert lane.posts == []
