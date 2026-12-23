"""``get_playback`` for a live-source asset: readiness from the timeline, and for an MCP
client one bounded window of the source store's segments (``infra.media_window``)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import api.handler  # noqa: F401
import pytest
from domain.playback_embed import (
    LEAD_IN_MS,
    has_live_media,
    is_live_source,
    live_duration_seconds,
    rows_within,
    tams_embed,
    wall_origin_ms,
    window_start_ms,
)

from tests.assets.api.routes.test_playback_link import _mcp_event

NS = 1_000_000_000
T0 = 1_761_200_000 * NS
SEG = "https://store-bucket.s3.us-east-1.amazonaws.com/seg"
API = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")
    monkeypatch.setenv("UI_URL", "https://media.example.test/")


def hour_core(**over):
    """A complete hour cut from a watched source."""
    end = str(T0 + 3600 * NS)
    core = {
        "asset_id": "a1",
        "title": "Example News 10:00",
        "source_ref": "src-1",
        "connector_id": "conn-1",
        "source_asset_id": "a0",
        "derivation": {"start": str(T0), "end": end},
        "media_timeline": {"start": str(T0), "head": end, "end": end},
    }
    core.update(over)
    return core


def window(**over):
    """The media service's answer for a window starting just before the first minute."""
    data = {
        "assetId": "a1",
        "flowId": "flow-1",
        "startMs": 55_000,
        "endMs": 655_000,
        "segments": [
            {"url": f"{SEG}/a?X-Amz-Signature=s", "s": 54_000, "d": 6006},
            {"url": f"{SEG}/b?X-Amz-Signature=s", "s": 60_006, "d": 6006},
        ],
        "hasEarlier": True,
        "hasLater": True,
        "growing": False,
        "expiresAt": 1_800_000_000,
        "reason": None,
    }
    data.update(over)
    return data


# --- pure --------------------------------------------------------------------------


def test_a_live_source_names_its_source_and_its_connector():
    assert is_live_source(hour_core())
    assert not is_live_source({"asset_id": "a1"})
    assert not is_live_source({"source_ref": "s"}) and not is_live_source(None)


def test_a_moment_opens_a_little_before_its_start():
    assert window_start_ms(None) is None
    assert window_start_ms(60_000) == 60_000 - LEAD_IN_MS
    assert window_start_ms(1_000) == 0


def test_only_a_complete_live_asset_has_a_length():
    assert live_duration_seconds(hour_core()) == 3600.0
    source = {"media_timeline": {"start": str(T0), "end": str(T0 + 90 * NS)}}
    assert live_duration_seconds(source) == 90.0  # a source: its timeline
    on_air = hour_core(media_timeline={"start": str(T0), "head": str(T0 + NS), "end": None})
    assert live_duration_seconds(on_air) is None
    assert live_duration_seconds({}) is None


def test_live_media_begins_with_the_timeline():
    assert has_live_media(hour_core())
    assert not has_live_media({"media_timeline": {}}) and not has_live_media({})


def test_the_window_embed_keeps_only_what_the_viewer_reads():
    embed = tams_embed(window())
    assert embed["expiresAt"] == 1_800_000_000
    tams = embed["tams"]
    # the window is what the segments cover, not what was asked for
    assert (tams["startMs"], tams["endMs"]) == (54_000, 66_012)
    assert tams["hasEarlier"] and tams["hasLater"] and not tams["growing"]
    assert [sorted(seg) for seg in tams["segments"]] == [["d", "s", "url"]] * 2
    assert "flow-1" not in json.dumps(embed)


@pytest.mark.parametrize(
    "segments",
    [
        [],
        [{"url": "http://store/a", "s": 0, "d": 6000}],
        [{"url": "s3://bucket/a", "s": 0, "d": 6000}],
        [{"url": f"{SEG}/a", "s": -1, "d": 6000}],
        [{"url": f"{SEG}/a", "s": 0, "d": 0}],
        [{"url": f"{SEG}/a", "s": "0", "d": 6000}],
        [{"url": f"{SEG}/a", "s": True, "d": 6000}],
        ["nonsense"],
    ],
)
def test_a_window_with_nothing_playable_is_no_embed(segments):
    assert tams_embed(window(segments=segments)) is None


def test_a_window_that_is_not_an_answer_is_no_embed():
    assert tams_embed(None) is None and tams_embed([]) is None
    assert "expiresAt" not in tams_embed(window(expiresAt=None))


def _audio(**over):
    """The audio flow of a source whose video and audio are separate flows."""
    audio = {
        "flowId": "flow-en",
        "language": "en",
        "segments": [
            {"url": f"{SEG}/a0?X-Amz-Signature=s", "s": 52_000, "d": 4000},
            {"url": f"{SEG}/a1?X-Amz-Signature=s", "s": 56_000, "d": 4000},
        ],
    }
    audio.update(over)
    return audio


def test_a_muxed_window_carries_no_audio_list():
    assert "audio" not in tams_embed(window())["tams"]
    assert "audio" not in tams_embed(window(audio=None))["tams"]


def test_a_separate_audio_flow_travels_beside_the_video():
    tams = tams_embed(window(audio=_audio()))["tams"]
    assert tams["audio"]["language"] == "en"
    assert [seg["s"] for seg in tams["audio"]["segments"]] == [52_000, 56_000]
    assert [sorted(seg) for seg in tams["audio"]["segments"]] == [["d", "s", "url"]] * 2
    assert sorted(tams["audio"]) == ["language", "segments"]  # no flow id for the viewer
    # the window is still what the VIDEO covers: asset time is the video's
    assert (tams["startMs"], tams["endMs"]) == (54_000, 66_012)


def test_audio_that_begins_before_the_asset_does_is_kept():
    early = [{"url": f"{SEG}/a", "s": -2000, "d": 4000}, {"url": f"{SEG}/b", "s": 2000, "d": 4000}]
    tams = tams_embed(window(audio=_audio(segments=early)))["tams"]
    assert [seg["s"] for seg in tams["audio"]["segments"]] == [-2000, 2000]


@pytest.mark.parametrize(
    "audio",
    [
        {"segments": []},
        {"segments": [{"url": "http://store/a", "s": 0, "d": 4000}]},
        {"segments": [{"url": f"{SEG}/a", "s": 0, "d": 0}]},
        {"segments": "nonsense"},
        "nonsense",
    ],
)
def test_audio_with_nothing_playable_is_left_out_and_the_video_still_plays(audio):
    tams = tams_embed(window(audio=audio))["tams"]
    assert "audio" not in tams and len(tams["segments"]) == 2


@pytest.mark.parametrize("language", ['en",URI="https://evil.example/x', "en fr", "", None, 5])
def test_a_language_that_is_not_a_plain_tag_is_dropped(language):
    tams = tams_embed(window(audio=_audio(language=language)))["tams"]
    assert "language" not in tams["audio"] and len(tams["audio"]["segments"]) == 2


def _clocked(kind, **clock):
    timeline = {
        "start": str(T0),
        "head": str(T0 + NS),
        "end": None,
        "clock": {"kind": kind, **clock},
    }
    return {"media_timeline": timeline}


def test_wall_time_zero_is_utc_on_a_utc_clock():
    assert wall_origin_ms(_clocked("epoch_utc")) == T0 // 1_000_000


def test_a_tai_clock_runs_37_seconds_ahead_of_utc():
    # 2025-10-23T06:13:20Z on a TAI clock is 06:12:43Z
    assert wall_origin_ms(_clocked("epoch_tai")) == T0 // 1_000_000 - 37_000


def test_a_declared_offset_is_added():
    from decimal import Decimal

    assert (
        wall_origin_ms(_clocked("epoch_utc", offset_seconds=Decimal("2.5")))
        == T0 // 1_000_000 + 2500
    )
    assert wall_origin_ms(_clocked("epoch_utc", offset_seconds="nonsense")) == T0 // 1_000_000


def test_a_cut_counts_from_its_own_start():
    core = hour_core(derivation={"start": str(T0 + 600 * NS), "end": str(T0 + 4200 * NS)})
    core["media_timeline"]["clock"] = {"kind": "epoch_utc"}
    assert wall_origin_ms(core) == (T0 + 600 * NS) // 1_000_000


@pytest.mark.parametrize("core", [_clocked("unknown"), {"media_timeline": {"start": str(T0)}}, {}])
def test_no_wall_clock_is_no_wall_time(core):
    assert wall_origin_ms(core) is None


def test_transcript_rows_are_cut_to_the_window():
    rows = [
        {"s": 0, "e": 1000, "t": "before"},
        {"s": 900, "e": 2100, "t": "reaches in"},
        {"s": 5000, "e": 5000, "t": "a point inside"},
        {"s": 9000, "e": 9900, "t": "after"},
    ]
    assert [r["t"] for r in rows_within(rows, 2000, 9000)] == ["reaches in", "a point inside"]


# --- route -------------------------------------------------------------------------


class TestLiveSourceRoute:
    @pytest.fixture(autouse=True)
    def _media(self, monkeypatch):
        from infra import media_window

        from shared_utilities import service_urls

        monkeypatch.setenv("PLATFORM_API_BASE_URL", API)
        service_urls.reset_cache()
        self.calls: list[tuple[str, dict]] = []
        self.answer: tuple[int, dict] | Exception = (200, {"data": window()})

        def transport(url, headers, timeout):
            self.calls.append((url, dict(headers)))
            if isinstance(self.answer, Exception):
                raise self.answer
            status, payload = self.answer
            return status, json.dumps(payload).encode()

        monkeypatch.setattr(media_window, "transport", transport)
        yield
        service_urls.reset_cache()

    @staticmethod
    def _call(lambda_context, body=None, family="claude", headers=None):
        from api.handler import handler

        event = _mcp_event("a1", body, family)
        event["headers"].update({"Authorization": "Bearer caller-token", **(headers or {})})
        return json.loads(handler(event, lambda_context)["body"])["data"]

    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_an_mcp_client_gets_a_segment_window(self, repo, lanes, lambda_context):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []  # a cut has no representation
        lanes.list_lane_states.return_value = []
        data = self._call(lambda_context, {"startMs": 60_000, "endMs": 75_000})
        assert data["status"] == "ready" and data["durationMs"] == 3_600_000
        assert "source store" in data["note"]
        tams = data["embed"]["tams"]
        assert [seg["s"] for seg in tams["segments"]] == [54_000, 60_006]
        assert "videoUrl" not in data["embed"]
        # asked as the caller, a little before the moment
        ((url, headers),) = self.calls
        assert url == f"{API}/media/tams/a1/window?startMs=55000"
        assert headers["Authorization"] == "Bearer caller-token"
        assert "X-ML-Run-Id" not in headers
        # no clock declared: the viewer keeps the asset's own time
        assert "wallOriginMs" not in tams

    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_a_window_on_a_wall_clock_says_when_time_zero_was(self, repo, lanes, lambda_context):
        timeline = {
            "start": str(T0),
            "head": str(T0 + 3600 * NS),
            "end": str(T0 + 3600 * NS),
            "clock": {"kind": "epoch_tai"},
        }
        repo.find_meta_core.return_value = hour_core(media_timeline=timeline)
        repo.list_representations.return_value = []
        lanes.list_lane_states.return_value = []
        tams = self._call(lambda_context)["embed"]["tams"]
        assert tams["wallOriginMs"] == T0 // 1_000_000 - 37_000

    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_a_separate_audio_flow_reaches_the_viewer(self, repo, lanes, lambda_context):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []
        lanes.list_lane_states.return_value = []
        self.answer = (200, {"data": window(audio=_audio())})
        data = self._call(lambda_context, {"startMs": 60_000})
        tams = data["embed"]["tams"]
        assert [seg["s"] for seg in tams["segments"]] == [54_000, 60_006]
        assert [seg["s"] for seg in tams["audio"]["segments"]] == [52_000, 56_000]
        assert tams["audio"]["language"] == "en"

    # --- a managed proxy on a live-source asset: the resolve's rule ----------------

    _PROXY = {"representation_id": "rep-proxy", "purposes": ["proxy/viewing"], "status": "active"}
    _RENDITION = {
        "representation_id": "rep-rend-1",
        "purposes": ["source/original", "proxy/viewing"],
        "source_rendition": {"external_id": "flow-1"},
    }
    _FILE = {"videoUrl": "https://m.example/media/proxy/x.mp4?Signature=s", "expiresAt": 1}

    @patch("api.routes.playback_link._embed")
    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_a_complete_asset_with_a_managed_proxy_plays_the_file(
        self, repo, lanes, embed, lambda_context
    ):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = [self._RENDITION, self._PROXY]
        lanes.list_lane_states.return_value = []
        embed.return_value = dict(self._FILE)
        data = self._call(lambda_context, {"startMs": 60_000})
        assert data["embed"]["videoUrl"] == self._FILE["videoUrl"] and "tams" not in data["embed"]
        assert "source store" not in data["note"]
        assert self.calls == []  # the store's segments were not asked for
        # the file embed is built from the managed file, never from a source rendition
        assert embed.call_args.args[2] == [self._PROXY]

    @patch("api.routes.playback_link._embed")
    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_a_growing_asset_plays_the_store_even_with_a_managed_proxy(
        self, repo, lanes, embed, lambda_context
    ):
        on_air = {"start": str(T0), "head": str(T0 + 600 * NS), "end": None}
        repo.find_meta_core.return_value = hour_core(media_timeline=on_air)
        repo.list_representations.return_value = [self._PROXY]
        lanes.list_lane_states.return_value = []
        data = self._call(lambda_context)
        assert "tams" in data["embed"] and "source store" in data["note"]
        embed.assert_not_called()

    @patch("api.routes.playback_link._embed")
    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_a_source_rendition_is_not_a_managed_proxy(self, repo, lanes, embed, lambda_context):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = [self._RENDITION]
        lanes.list_lane_states.return_value = []
        data = self._call(lambda_context)
        assert "tams" in data["embed"]
        embed.assert_not_called()  # nothing read or signed for a file that is not there

    @patch("api.routes.playback_link._embed", return_value=None)
    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_a_managed_proxy_that_cannot_be_signed_falls_back_to_the_store(
        self, repo, lanes, _embed, lambda_context
    ):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = [self._PROXY]
        lanes.list_lane_states.return_value = []
        data = self._call(lambda_context)
        assert "tams" in data["embed"] and "source store" in data["note"]

    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_a_gateway_call_is_forwarded_with_its_run(self, repo, lanes, lambda_context):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []
        lanes.list_lane_states.return_value = []
        self._call(lambda_context, None, headers={"x-ml-run-id": "run-123"})
        ((url, headers),) = self.calls
        assert url == f"{API}/media/tams/a1/window"  # no moment: the asset's default part
        assert headers["X-ML-Run-Id"] == "run-123"

    @patch("api.routes.playback_link._lanes")
    @patch("api.routes.playback_link._repository")
    def test_the_transcript_is_read_for_the_window_only(self, repo, lanes, lambda_context):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []
        lanes.list_lane_states.return_value = [
            {"namespace": "audio.speaker-turns", "latest": 1, "production_count": 1}
        ]
        lanes.get_state.return_value = SimpleNamespace(
            origin_ns=None, head_ms=3_600_000, chunk_ms=60_000, purged_at=None
        )
        lanes.read_range.return_value = SimpleNamespace(
            rows=[
                {"start_ms": 40_000, "end_ms": 50_000, "payload": {"label": "before"}},
                {"start_ms": 58_000, "end_ms": 61_000, "payload": {"label": "inside"}},
            ]
        )
        data = self._call(lambda_context, {"startMs": 60_000})
        assert [r["t"] for r in data["embed"]["transcript"]] == ["inside"]
        assert lanes.read_range.call_args_list[0].args[3:5] == (54_000, 66_012)

    @pytest.mark.parametrize(
        "answer",
        [
            (403, {"error": {"code": "FORBIDDEN"}}),
            (200, {"data": window(segments=[], reason="no_media")}),
            (200, {"unexpected": True}),
            TimeoutError("slow"),
        ],
    )
    @patch("api.routes.playback_link._repository")
    def test_no_window_means_the_link_alone(self, repo, answer, lambda_context):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []
        self.answer = answer
        data = self._call(lambda_context)
        assert "embed" not in data and data["status"] == "ready"
        assert data["playerUrl"] == "https://media.example.test/assets/a1"

    @patch("api.routes.playback_link._repository")
    def test_only_an_mcp_client_is_handed_a_window(self, repo, lambda_context):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []
        for family in (None, ""):
            data = self._call(lambda_context, family=family)
            assert "embed" not in data and data["status"] == "ready"
        assert self.calls == []

    @patch("api.routes.playback_link._repository")
    def test_a_request_without_a_token_asks_nothing(self, repo, lambda_context):
        from api.handler import handler

        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []
        event = _mcp_event("a1", None, "claude")
        data = json.loads(handler(event, lambda_context)["body"])["data"]
        assert "embed" not in data and self.calls == []

    @patch("api.routes.playback_link._repository")
    def test_a_source_that_has_not_begun_is_not_ready(self, repo, lambda_context):
        repo.find_meta_core.return_value = hour_core(media_timeline=None)
        repo.list_representations.return_value = []
        data = self._call(lambda_context)
        assert data["status"] == "unavailable" and "embed" not in data
        assert self.calls == []

    @patch("api.routes.playback_link._repository")
    def test_a_moment_past_a_complete_hour_is_refused(self, repo, lambda_context):
        from api.handler import handler

        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []
        event = _mcp_event("a1", {"startMs": 4_000_000}, "claude")
        response = handler(event, lambda_context)
        assert response["statusCode"] == 400
        assert "INVALID_TIME_RANGE" in json.loads(response["body"])["error"]["message"]

    @patch("api.routes.playback_link._repository")
    def test_the_window_urls_never_reach_the_log(self, repo, lambda_context, caplog):
        repo.find_meta_core.return_value = hour_core()
        repo.list_representations.return_value = []
        with caplog.at_level("DEBUG"):
            self._call(lambda_context)
        assert "X-Amz-Signature" not in caplog.text and SEG not in caplog.text
