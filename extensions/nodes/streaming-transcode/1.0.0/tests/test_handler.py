"""The node's contract: ffmpeg arguments, clip publishing, verification and re-encode."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import encode
import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeInput, NodePermanentError

_run = h.handler.__wrapped__
_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def test_one_encode_writes_clips_and_a_fragmented_full_file(tmp_path):
    cmd = encode.build_command(
        "ffmpeg", "http://127.0.0.1:1/source", tmp_path, encode.EncodeSettings(clip_seconds=45)
    )
    joined = " ".join(cmd)
    assert cmd[cmd.index("-seekable") + 1] == "0"  # forward-only: see build_command
    assert "-f tee" in joined
    assert "f=segment:avoid_negative_ts=disabled:segment_time=45" in joined
    assert "segment_time_delta=0.5" in joined
    assert "movflags=+faststart" in joined
    assert "segment_list_type=csv" in joined
    assert (
        "avoid_negative_ts=disabled:movflags=+frag_keyframe+delay_moov+default_base_moof" in joined
    )
    assert "expr:gte(t+0.001,n_forced*6)" in joined
    assert cmd[cmd.index("-forced-idr") + 1] == "1"
    assert cmd[cmd.index("-flags:v") + 1] == "+global_header"
    # The transcript stems' audio: raw ADTS, flushed per packet, optional for silent video.
    assert f"[f=adts:select=a:onfail=ignore:flush_packets=1]{tmp_path / 'audio.aac'}" in joined


def test_defaults_match_the_mediaconvert_proxy(tmp_path):
    """proxy-1080p-padded: H.264 High, capped at 8 Mbps, 1080 lines, AAC stereo 128k/48k,
    deinterlaced, constant frame rate."""
    cmd = encode.build_command("ffmpeg", "http://x", tmp_path, encode.EncodeSettings())
    arg = lambda flag: cmd[cmd.index(flag) + 1]  # noqa: E731
    assert (arg("-c:v"), arg("-profile:v"), arg("-pix_fmt")) == ("libx264", "high", "yuv420p")
    assert (arg("-crf"), arg("-maxrate"), arg("-bufsize")) == ("20", "8000k", "16000k")
    assert (arg("-c:a"), arg("-b:a"), arg("-ar"), arg("-ac")) == ("aac", "128k", "48000", "2")
    assert arg("-fps_mode") == "cfr"
    vf = arg("-vf")
    assert vf.startswith("bwdif=mode=send_frame:parity=auto:deint=interlaced,")
    assert vf.endswith("scale=-2:1080:flags=lanczos")
    assert "tpad" not in vf


def test_short_video_is_padded_with_black_before_scaling():
    vf = encode.video_filter(encode.EncodeSettings(max_height=720), pad_seconds=6.0)
    assert vf.split(",") == [
        "bwdif=mode=send_frame:parity=auto:deint=interlaced",
        "tpad=stop_mode=add:stop_duration=6.000:color=black",
        "scale=-2:720:flags=lanczos",
    ]


def test_closed_clips_read_the_csv(tmp_path):
    (tmp_path / "clips.csv").write_text(
        "clip_00000.mp4,0.000000,30.066667\nclip_00001.mp4,30.066667,60.066667\n"
    )
    clips = encode.closed_clips(tmp_path)
    assert [(c.index, c.start_seconds, c.end_seconds) for c in clips] == [
        (0, 0.0, 30.066667),
        (1, 30.066667, 60.066667),
    ]


def test_settings_are_clamped():
    s = h._settings({"clip_seconds": 1, "crf": 99, "max_height": "720", "preset": "fast"})
    assert (s.clip_seconds, s.crf, s.max_height, s.preset) == (6, 35, 720, "fast")
    d = h._settings({})
    assert (d.clip_seconds, d.crf, d.max_bitrate_kbps, d.audio_sample_rate, d.pad_video) == (
        30,
        20,
        8000,
        48000,
        True,
    )
    assert h._settings({"audio_sample_rate": 45000}).audio_sample_rate == 48000  # not AAC
    assert h._settings({"audio_sample_rate": 44100}).audio_sample_rate == 44100
    assert h._settings({"pad_video": "false"}).pad_video is False
    assert h._settings({"pad_video": False}).pad_video is False


class _ReadableSpool:
    def __init__(self, data: bytes):
        self.data = data

    def read(self, offset, size):
        return self.data[offset : offset + size]


def test_padding_is_the_audio_the_video_lacks(monkeypatch):
    from mp4info import TrackDurations

    monkeypatch.setattr(h, "read_durations", lambda _read: TrackDurations(20.0, 26.0))
    assert h._pad_seconds(_ReadableSpool(b""), encode.EncodeSettings(), MagicMock()) == 6.0
    off = encode.EncodeSettings(pad_video=False)
    assert h._pad_seconds(_ReadableSpool(b""), off, MagicMock()) == 0.0
    # AAC priming / rounding is not missing video.
    monkeypatch.setattr(h, "read_durations", lambda _read: TrackDurations(30.0, 30.02))
    assert h._pad_seconds(_ReadableSpool(b""), encode.EncodeSettings(), MagicMock()) == 0.0


def test_an_unreadable_index_pads_nothing(monkeypatch):
    def boom(_read):
        raise ValueError("bad box")

    monkeypatch.setattr(h, "read_durations", boom)
    assert h._pad_seconds(_ReadableSpool(b""), encode.EncodeSettings(), MagicMock()) == 0.0


@dataclass
class _Primary:
    uri: str = "s3://media/in/clip.mp4"
    storage_status: str = "receiving"
    upload_id: str | None = "up-1"


@dataclass
class _Subject:
    asset_id: str = "ast-1"
    primary_: _Primary = field(default_factory=_Primary)

    def primary(self):
        return self.primary_


class _S3Helpers:
    def __init__(self):
        self.published: list[dict[str, Any]] = []
        self.client = MagicMock()

    def node_artifact_uri(self, instance_id, name):
        return f"s3://data/executions/t/p/e/nodes/{instance_id}/{name}"

    def publish_managed_file(self, **kwargs):
        self.published.append(kwargs)
        return kwargs["destination_uri"]


@dataclass
class _Ctx:
    subject: Any = field(default_factory=_Subject)
    config: dict[str, Any] = field(default_factory=dict)
    s3: _S3Helpers = field(default_factory=_S3Helpers)
    derived_bucket: str = "derived"
    tenant_id: str = "default"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    instance_id: str = "n_stream"
    logger: Any = field(default_factory=MagicMock)


class _FakeSpool:
    def __init__(self, result):
        self._result = result

    def verify(self):
        return self._result


class _FakeClips:
    def __init__(self, n):
        self.published = [
            {
                "index": i,
                "start_seconds": i * 30.0,
                "end_seconds": (i + 1) * 30.0,
                "start_ms": i * 30000,
                "end_ms": (i + 1) * 30000,
                "uri": f"s3://c/{i}",
                "attempt": 1,
            }
            for i in range(n)
        ]


@pytest.fixture
def passes(monkeypatch):
    calls: list[dict[str, Any]] = []
    results: list[tuple[bool, str]] = []

    def fake_pass(ctx, **kwargs):
        calls.append(kwargs)
        (kwargs["workdir"] / "full.fmp4").write_bytes(b"frag")
        return _FakeSpool(results.pop(0)), _FakeClips(3), None, 0.0, 0.0

    def fake_remux(_ffmpeg, src: Path, out: Path):
        out.write_bytes(src.read_bytes() + b"-remuxed")

    monkeypatch.setattr(h, "_encode_pass", fake_pass)
    monkeypatch.setattr(h, "remux_to_mp4", fake_remux)
    monkeypatch.setattr(
        h, "_probe", lambda _p: {"duration_seconds": 90.0, "width": 1920, "height": 1080}
    )
    monkeypatch.setattr(h, "_ffmpeg", lambda: "ffmpeg")
    return calls, results


def test_an_upload_in_progress_is_streamed_verified_and_published(passes):
    calls, results = passes
    results.append((True, "parts match the completed object"))
    ctx = _Ctx(config={"clip_seconds": 30})

    out = _run(ctx, NodeInput(data={}))

    [call] = calls
    assert (
        call["upload_id"] == "up-1" and call["bucket"] == "media" and call["key"] == "in/clip.mp4"
    )
    data = out.data
    assert data["asset_id"] == "ast-1"
    assert data["streaming"]["mode"] == "upload" and data["streaming"]["verified"] is True
    assert data["streaming"]["attempts"] == 1
    assert len(data["clips"]) == 3
    proxy = data["proxy"]
    assert proxy["uri"].startswith("s3://derived/tenant/default/assets/ast-1/representations/rep-")
    assert proxy["uri"].endswith("/v1/proxy.mp4")
    assert proxy["components"][0]["format"] == "mp4"
    [location] = proxy["components"][0]["locations"]
    assert location == {"rootId": "managed:derived", "key": proxy["key"]}
    assert proxy["technical"]["duration_seconds"] == 90.0
    assert proxy["technical"]["height"] == 1080
    [published] = ctx.s3.published
    assert published["content_type"] == "video/mp4" and published["name"] == "proxy.mp4"
    assert_output_matches_manifest(data, _MANIFEST, handle="proxy", label="upload mode")


def test_a_mismatch_reencodes_from_the_completed_object(passes):
    calls, results = passes
    results += [(False, "object ETag x != parts fed y"), (True, "read from the completed object")]

    out = _run(_Ctx(), NodeInput(data={}))

    assert [c["upload_id"] for c in calls] == ["up-1", None]
    assert [c["attempt"] for c in calls] == [1, 2]
    assert out.data["streaming"]["attempts"] == 2
    assert "ETag" in out.data["streaming"]["reencode_reason"]


def test_a_complete_object_is_encoded_in_object_mode(passes):
    calls, results = passes
    results.append((True, "read from the completed object"))
    ctx = _Ctx(subject=_Subject(primary_=_Primary(storage_status="available", upload_id=None)))

    out = _run(ctx, NodeInput(data={}))

    assert calls[0]["upload_id"] is None
    assert out.data["streaming"]["mode"] == "object"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="proxy", label="object mode")


def test_unverifiable_after_reencode_fails(passes):
    _calls, results = passes
    results += [(False, "a"), (False, "b")]
    with pytest.raises(NodePermanentError, match="could not be verified"):
        _run(_Ctx(), NodeInput(data={}))


def test_no_subject_is_refused():
    with pytest.raises(NodePermanentError, match="subject"):
        _run(_Ctx(subject=None), NodeInput(data={}))


def test_clips_are_stored_and_announced_as_fan_out_items(tmp_path, monkeypatch):
    (tmp_path / "clips.csv").write_text("clip_00000.mp4,30.000000,60.000000\n")
    (tmp_path / "clip_00000.mp4").write_bytes(b"mp4")
    monkeypatch.setenv("EVENT_BUS_NAME", "bus")
    ctx = _Ctx()
    pub = h._ClipPublisher(ctx, "ast-1", "up-1", attempt=1, segment_seconds=6, topic="clips-x")
    pub._events = MagicMock()
    pub._events.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{"EventId": "e"}]}

    pub.publish_new(tmp_path)
    pub.publish_new(tmp_path)  # idempotent: each clip once

    [record] = pub.published
    assert record["uri"].endswith("/n_stream/clips/1/clip_00000.mp4")
    assert (record["start_ms"], record["end_ms"], record["segment_seconds"]) == (30000, 60000, 6)
    assert record["announced"] is True
    ctx.s3.client.upload_file.assert_called_once()
    [entry] = pub._events.put_events.call_args.kwargs["Entries"]
    assert (entry["Source"], entry["DetailType"]) == ("media-lake.fanout", "FanOutItem")
    detail = json.loads(entry["Detail"])
    assert detail["topic"] == "clips-x" and detail["asset_id"] == "ast-1"
    assert detail["item"]["uri"] == record["uri"] and detail["item"]["start_ms"] == 30000
    assert "announced" not in detail["item"]
    # One run per (execution, attempt, clip): a re-encode embeds again, a retry does not.
    assert detail["fan_out_item_id"] == "fo_e-1:n_stream:1:0"
    assert detail["execution_id"] == "e-1" and detail["pipeline_id"] == "p-1"
    assert not (tmp_path / "clip_00000.mp4").exists()  # local copy freed


def test_a_refused_clip_event_is_retried_then_reported(tmp_path, monkeypatch):
    (tmp_path / "clips.csv").write_text("clip_00000.mp4,0.000000,30.000000\n")
    (tmp_path / "clip_00000.mp4").write_bytes(b"mp4")
    monkeypatch.setenv("EVENT_BUS_NAME", "bus")
    monkeypatch.setattr(h.time, "sleep", lambda _s: None)
    ctx = _Ctx()
    pub = h._ClipPublisher(ctx, "ast-1", None, attempt=1)
    pub._events = MagicMock()
    # put_events does not raise for a refused entry; it reports it.
    pub._events.put_events.return_value = {
        "FailedEntryCount": 1,
        "Entries": [{"ErrorCode": "InternalFailure", "ErrorMessage": "x"}],
    }

    pub.publish_new(tmp_path)

    assert pub._events.put_events.call_count == h._PUBLISH_ATTEMPTS
    assert pub.published[0]["announced"] is False
    ctx.logger.error.assert_called_once()


def test_clips_go_to_eventsv2_when_the_bus_arn_names_one(tmp_path, monkeypatch):
    """Fan-out consumers subscribe on EventsV2; a classic publish would never reach them."""
    (tmp_path / "clips.csv").write_text("clip_00000.mp4,0.000000,30.000000\n")
    (tmp_path / "clip_00000.mp4").write_bytes(b"mp4")
    arn = "arn:aws:events:us-east-1:123456789012:event-busv2/ml-dev-bus/abc"
    monkeypatch.setenv("EVENT_BUS_NAME", "bus")
    monkeypatch.setenv("EVENT_BUS_ARN", arn)
    pub = h._ClipPublisher(_Ctx(), "ast-1", "up-1", attempt=1)
    pub._events = MagicMock()
    pub._events_v2 = MagicMock()
    pub._events_v2.put_events.return_value = {"Entries": [{"ErrorCode": "DEDUPLICATED"}]}

    pub.publish_new(tmp_path)

    pub._events.put_events.assert_not_called()
    assert pub.published[0]["announced"] is True
    call = pub._events_v2.put_events.call_args.kwargs
    assert call["EventBusArn"] == arn
    [entry] = call["Entries"]
    assert "EventBusName" not in entry
    detail = json.loads(entry["Detail"])
    assert (
        entry["SystemMetadata"]["EventGroupId"]
        == f"default:fan_out_group:{detail['fan_out_group_id']}"
    )


def test_the_fan_out_contract_matches_shared_utilities():
    import sys
    from pathlib import Path

    layer = Path(__file__).resolve().parents[5] / "layers" / "shared-utilities" / "python"
    sys.path.insert(0, str(layer / "shared_utilities"))
    try:
        import fan_out_events as contract  # the module alone; the package init is heavy
    finally:
        sys.path.remove(str(layer / "shared_utilities"))
    assert h.FANOUT_SOURCE == contract.FANOUT_SOURCE
    assert h.FANOUT_DETAIL_TYPE == contract.FANOUT_DETAIL_TYPE
    detail = h._ClipPublisher(_Ctx(), "a", None, 1).fan_out_detail(
        {"index": 0, "uri": "s3://b/k", "start_ms": 0}
    )
    assert not set(detail) & contract.RESERVED_DETAIL_KEYS
    assert contract.fan_out_params(detail)["item"]["uri"] == "s3://b/k"


def test_clip_length_is_a_whole_number_of_segments():
    assert encode.aligned_clip_seconds(30, 6) == 30
    assert encode.aligned_clip_seconds(30, 7) == 28
    assert encode.aligned_clip_seconds(32, 7) == 35
    assert encode.aligned_clip_seconds(2, 6) == 6  # at least one segment
    s = h._settings({"clip_seconds": 25, "segment_seconds": 4})
    assert (s.clip_seconds, s.segment_seconds) == (24, 4)
    assert h._settings({"clip_seconds": 600, "segment_seconds": 7}).clip_seconds == 595
    assert h._settings({"segment_seconds": 99}).segment_seconds == 10


def test_keyframes_sit_on_the_segment_grid(tmp_path):
    cmd = encode.build_command(
        "ffmpeg", "http://x", tmp_path, encode.EncodeSettings(clip_seconds=30, segment_seconds=5)
    )
    assert cmd[cmd.index("-force_key_frames") + 1] == "expr:gte(t+0.001,n_forced*5)"
