"""``GET /media/tams/{assetId}/window`` for a source whose video and audio are separate
flows: the root flow carries no segments and collects the flows that do."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.media.api import test_tams_playback_route as playback
from tests.media.api import test_tams_window_route as window_route
from tests.media.api.test_tams_playback_route import (
    AUDIO,
    FLOW,
    FOREIGN,
    HOUR,
    SOURCE,
    T0,
    VIDEO,
    FakeStore,
)
from tests.media.api.test_tams_window_route import EXPIRES, _hour, _segment, get

env = playback.env
store_pages = window_route.store_pages

MULTI_FORMAT = "urn:x-nmos:format:multi"
VIDEO_FORMAT = "urn:x-nmos:format:video"
AUDIO_FORMAT = "urn:x-nmos:format:audio"
V720, V1080, EN, FR = "flow-v720", "flow-v1080", "flow-en", "flow-fr"
WHOLE_HOUR = f"[{T0}:0_{T0 + HOUR}:0)"


def _member(flow_id: str, fmt: str, source_id: str, **extra):
    return {
        "id": flow_id,
        "source_id": source_id,
        "format": fmt,
        "container": "video/mp2t",
        "timerange": WHOLE_HOUR,
        **extra,
    }


@pytest.fixture
def split(monkeypatch):
    """A store whose root flow collects two video sizes and two audio languages."""
    state = SimpleNamespace(
        collection=[V720, V1080, EN, FR, FOREIGN],
        members={
            V720: _member(
                V720, VIDEO_FORMAT, "src-video", essence_parameters={"frame_height": 720}
            ),
            V1080: _member(
                V1080, VIDEO_FORMAT, "src-video", essence_parameters={"frame_height": 1080}
            ),
            EN: _member(EN, AUDIO_FORMAT, "src-audio", tags={"language": "en"}),
            FR: _member(FR, AUDIO_FORMAT, "src-audio", tags={"language": "fr"}),
            # media-bearing, but on a source this asset's source does not collect
            FOREIGN: _member(FOREIGN, VIDEO_FORMAT, "src-elsewhere"),
        },
        segments={
            V1080: [_segment(0, 6, "v0"), _segment(6, 12, "v6")],
            EN: [_segment(0, 4, "a0"), _segment(4, 8, "a4"), _segment(8, 12, "a8")],
        },
    )

    def get_page(self, path, params=None):
        params = dict(params or {})
        self.calls.append((path, params))
        root = {
            "id": FLOW,
            "source_id": SOURCE,
            "format": MULTI_FORMAT,
            "flow_collection": [{"id": member, "role": "programme"} for member in state.collection],
        }
        if path == f"/sources/{SOURCE}":
            collection = [{"id": "src-audio"}, {"id": "src-video"}]
            return {"id": SOURCE, "source_collection": collection}, None
        if path == "/flows":
            return [root], None
        if path.endswith("/segments"):
            flow_id = path.split("/")[2]
            if params.get("limit") == "1":  # a first or last segment read: the root has none
                return list(state.segments.get(flow_id, []))[:1], None
            return list(state.segments.get(flow_id, [])), None
        flow_id = path.removeprefix("/flows/")
        if flow_id == FLOW:
            return root, None
        if flow_id in state.members:
            return state.members[flow_id], None
        from shared_utilities.http_exceptions import HttpClientError

        exc = HttpClientError("not found")
        exc.upstream_status_code = 404
        raise exc

    monkeypatch.setattr(FakeStore, "get_page", get_page)
    return state


def _segment_reads(stores) -> dict[str, dict]:
    """``{flow id: params}`` of the window's segment reads (not the first/last probes)."""
    return {
        path.split("/")[2]: params
        for path, params in stores[0].calls
        if path.endswith("/segments") and params.get("limit") != "1"
    }


class TestSplitSource:
    def test_the_video_and_one_audio_flow_are_answered_together(self, env, split):
        api, stores, _ = env
        _hour(api)
        status, headers, body = get()
        assert status == 200, body
        data = body["data"]
        # the preferred size, though the smaller one is listed first
        assert data["flowId"] == V1080 and data["reason"] is None
        assert [(s["s"], s["d"]) for s in data["segments"]] == [(0, 6000), (6000, 6000)]
        audio = data["audio"]
        assert audio["flowId"] == EN and audio["language"] == "en"  # the first listed
        assert [(s["s"], s["d"]) for s in audio["segments"]] == [
            (0, 4000),
            (4000, 4000),
            (8000, 4000),
        ]
        assert data["expiresAt"] == EXPIRES
        assert headers["cache-control"] == "private, no-store"
        # each of the two flows was asked for the window only, presigned; no other flow was
        reads = _segment_reads(stores)
        assert set(reads) == {V1080, EN}
        for params in reads.values():
            assert params["timerange"] == f"[{T0}:0_{T0 + 600}:0)"
            assert params["presigned"] == "true"

    def test_a_source_without_an_audio_flow_plays_its_video(self, env, split):
        api, _, _ = env
        _hour(api)
        split.collection = [V1080]
        status, _, body = get()
        assert status == 200, body
        assert body["data"]["flowId"] == V1080 and body["data"]["audio"] is None
        assert len(body["data"]["segments"]) == 2

    def test_an_audio_flow_with_no_segments_in_the_window_is_left_out(self, env, split):
        api, _, _ = env
        _hour(api)
        split.segments[EN] = []
        status, _, body = get()
        assert status == 200, body
        assert len(body["data"]["segments"]) == 2 and body["data"]["audio"] is None

    def test_both_lists_stop_at_a_gap_and_more_is_promised(self, env, split):
        api, _, _ = env
        _hour(api)
        at = 3000  # the last ten minutes of the hour: nothing is later unless cut
        split.segments[V1080] = [
            _segment(at, at + 6, "v0"),
            _segment(at + 6, at + 12, "v6"),
            _segment(at + 300, at + 306, "v300"),
        ]
        split.segments[EN] = [
            _segment(at, at + 4, "a0"),
            _segment(at + 4, at + 8, "a4"),
            _segment(at + 8, at + 12, "a8"),
            _segment(at + 300, at + 304, "a300"),
        ]
        status, _, body = get({"startMs": str(at * 1000)})
        assert status == 200, body
        data = body["data"]
        assert [s["s"] for s in data["segments"]] == [at * 1000, (at + 6) * 1000]
        assert [s["s"] for s in data["audio"]["segments"]] == [
            at * 1000,
            (at + 4) * 1000,
            (at + 8) * 1000,
        ]
        assert data["hasLater"] is True

    def test_a_collected_flow_of_another_source_is_never_played(self, env, split):
        api, stores, _ = env
        _hour(api)
        split.collection = [FOREIGN]
        split.segments[FOREIGN] = [_segment(0, 6, "x0")]
        status, _, body = get()
        assert status == 200, body
        assert body["data"]["segments"] == [] and body["data"]["reason"] == "no_media"
        assert body["data"]["audio"] is None
        assert _segment_reads(stores) == {}

    def test_a_member_with_no_media_in_the_window_is_not_played(self, env, split):
        api, stores, _ = env
        _hour(api)
        elsewhere = f"[{T0 - 2 * HOUR}:0_{T0 - HOUR}:0)"
        split.members[V1080] = {**split.members[V1080], "timerange": elsewhere}
        split.members[V720] = {**split.members[V720], "timerange": elsewhere}
        status, _, body = get()
        assert status == 200, body
        assert body["data"]["reason"] == "no_media" and _segment_reads(stores) == {}

    def test_a_video_flow_that_is_not_mpeg_ts_is_passed_over(self, env, split):
        api, _, _ = env
        _hour(api)
        split.members[V1080] = {**split.members[V1080], "container": "video/mp4"}
        split.segments[V720] = [_segment(0, 6, "s0")]
        status, _, body = get()
        assert status == 200, body
        assert body["data"]["flowId"] == V720


class TestMuxedSourceIsUnchanged:
    def test_a_muxed_source_reads_none_of_the_flows_it_collects(self, env, store_pages):
        api, stores, _ = env
        _hour(api)
        store_pages.append(([_segment(0, 6)], None))
        status, _, body = get()
        assert status == 200, body
        assert body["data"]["flowId"] == FLOW and body["data"]["audio"] is None
        read = {path for path, _ in stores[0].calls}
        assert f"/flows/{AUDIO}" not in read and f"/flows/{VIDEO}" not in read
        assert read == {"/flows", f"/flows/{FLOW}/segments"}
