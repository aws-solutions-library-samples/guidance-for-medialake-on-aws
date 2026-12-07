"""stage-media-range: a range read through the connector's read route or cut from a file,
refused when malformed, placed exactly."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as node
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from mpeg_ts import PACKET_SIZE, SYNC_BYTE
from node_middleware import (
    NodeContractError,
    NodeInput,
    NodePermanentError,
    NodeTransientError,
    TransientFetchError,
)

NS = 1_000_000_000
SOURCE = "01a170d2c29c_969b46229897"
DERIVED = "01a170d2c02f_774549794d1d"
CONNECTOR = "f1c931fc-ba7d-43be-8202-22343df5ff26"
REF = "aedfa17e-7b5a-4795-9cd0-0e3066311312"
ORIGIN = 1_000 * NS
TS_OBJECT = (bytes([SYNC_BYTE]) + b"\x00" * (PACKET_SIZE - 1)) * 4


@dataclass
class Resp:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def status_code(self) -> int:
        return self.status

    def json(self) -> Any:
        return json.loads(self.body)


class FakeMedia:
    """The store's media host behind ``ctx.external_http`` (presigned URLs, no credential)."""

    def __init__(self) -> None:
        self.objects: dict[str, Resp] = {}
        self.calls: list[str] = []

    def with_options(self, **_kw) -> FakeMedia:
        return self

    def get(self, url, *, max_bytes=0, **kw):
        assert kw.get("auth") is None, "media is fetched without any credential"
        self.calls.append(url)
        return self.objects.get(url, Resp(404))


class FakePlatform:
    """``ctx.http``: the signed client for the assets service and the read route."""

    def __init__(self, media: FakeMedia) -> None:
        self.media = media
        self.assets: dict[str, dict] = {}
        self.tracks: list[dict] = []
        self.read_status = 200
        self.warnings: list[str] = []
        self.reads: list[dict] = []
        self.urls: list[str] = []

    def source_asset(self, *, with_location: bool = True, timeline_start: int | None = ORIGIN):
        # `fields=core` shape: a live source names its connector and sourceRef; a file
        # asset names neither. No representations are returned.
        self.assets[SOURCE] = {
            "assetId": SOURCE,
            "assetType": "video",
            **({"connectorId": CONNECTOR, "sourceRef": REF} if with_location else {}),
            **(
                {
                    "mediaTimeline": {
                        "start": str(timeline_start),
                        "head": str(timeline_start + 600 * NS),
                    }
                }
                if timeline_start is not None
                else {}
            ),
            "representations": [
                {
                    "components": [
                        {
                            "locations": [
                                {
                                    "provider": "source" if with_location else "s3",
                                    "uri": "source://x/y",
                                }
                            ]
                        }
                    ]
                }
            ],
        }

    def derived_asset(self, *, timeline_start: int):
        self.assets[DERIVED] = {
            "assetId": DERIVED,
            "assetType": "video",
            "connectorId": CONNECTOR,
            "sourceAssetId": SOURCE,
            "mediaTimeline": {"start": str(timeline_start), "head": str(timeline_start + 60 * NS)},
            "representations": [],
        }

    def add_segment(
        self, role: str, start: int, end: int, *, container="video/mp2t", body=TS_OBJECT
    ):
        track = next((t for t in self.tracks if t["role"] == role), None)
        if track is None:
            track = {
                "trackId": "main" if role == "muxed" else role,
                "role": role,
                "container": container,
                "segments": [],
            }
            self.tracks.append(track)
        seg_id = f"{role}-{len(track['segments'])}"
        url = f"https://media.example.test/{seg_id}?X-Amz-Signature=abc"
        track["segments"].append(
            {"id": seg_id, "start": str(start), "end": str(end), "offset": "0", "url": url}
        )
        self.media.objects[url] = Resp(200, body)

    def get(self, url: str):
        self.urls.append(url)
        match = re.search(r"/v1/assets/([^/?]+)", url)
        assert match, url
        # Never the tree: the fallback read is the one-item core read (R5).
        assert url.endswith("?fields=core"), url
        asset = self.assets.get(match.group(1))
        return (
            Resp(404, b"{}") if asset is None else Resp(200, json.dumps({"data": asset}).encode())
        )

    def post(self, url: str, json: dict | None = None):
        self.urls.append(url)
        # exactly one stage segment: /v1/v1/... is a gateway 404
        assert url == f"https://api.example.test/v1/connectors/{CONNECTOR}/sources/{REF}/read", url
        self.reads.append(json)
        if self.read_status != 200:
            return Resp(self.read_status, b"{}")
        import json as _json

        return Resp(
            200, _json.dumps({"data": {"tracks": self.tracks, "warnings": self.warnings}}).encode()
        )


class FakeSubject:
    def __init__(self, url: str) -> None:
        self._url = url

    def url(self, component_id=None) -> str:
        return self._url


class FakeS3:
    def __init__(self) -> None:
        self.published: list[dict] = []
        self.saved: dict[str, tuple[bytes, str]] = {}

    @property
    def client(self) -> FakeS3:
        return self

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://pipeline-data/executions/t/p/e/nodes/{instance_id}/artifacts/{name}"

    def upload_file(self, path, bucket, key, ExtraArgs=None):  # noqa: N803 — boto3's name
        name = key.rsplit("/artifacts/", 1)[1]
        self.saved[name] = (Path(path).read_bytes(), (ExtraArgs or {}).get("ContentType", ""))

    def publish_managed_file(self, *, instance_id, name, path, content_type, destination_uri):
        self.published.append(
            {
                "name": name,
                "bytes": Path(path).read_bytes(),
                "content_type": content_type,
                "to": destination_uri,
            }
        )
        return destination_uri


class FakeAssets:
    def __init__(self) -> None:
        self.resolved: list[tuple[str, list[str]]] = []
        self.registered: list[dict] = []

    def register_representation(self, asset_id, **kwargs):
        self.registered.append({"asset_id": asset_id, **kwargs})
        return {"representation_id": kwargs["representation_id"], "version": 1, "created": True}

    def resolve_subject(self, asset_id, *, accepts, components="primary"):
        self.resolved.append((asset_id, list(accepts)))
        return FakeSubject("https://signed.example.test/original.mp4?X-Amz-Signature=x")


@dataclass
class FakeCtx:
    external_http: FakeMedia
    http: FakePlatform
    assets: FakeAssets = field(default_factory=FakeAssets)
    s3: FakeS3 = field(default_factory=FakeS3)
    tenant_id: str = "t-1"
    instance_id: str = "n_stage"
    derived_bucket: str = "derived-bucket"
    subject_asset_ids: list[str] = field(default_factory=lambda: [SOURCE])
    logger: Any = field(default_factory=MagicMock)
    saved: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    config: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Artifacts stream from disk through ``ctx.s3``; one view of what was saved.
        self.saved = self.s3.saved

    def save_artifact(self, name: str, data: bytes, content_type: str) -> str:
        raise AssertionError("artifacts stream from disk; save_artifact reads them into memory")


def _ctx(**config) -> tuple[FakeCtx, FakePlatform]:
    media = FakeMedia()
    platform = FakePlatform(media)
    platform.source_asset()
    return FakeCtx(external_http=media, http=platform, config=config), platform


def _params(asset_id=SOURCE, start=ORIGIN + 60 * NS, end=ORIGIN + 120 * NS, **extra) -> dict:
    return {
        "asset_id": asset_id,
        "source_asset_id": SOURCE,
        "connector_id": CONNECTOR,
        "source_ref": REF,
        "window_id": "w" * 40,
        "range": {"start": str(start), "end": str(end)},
        "media_type": "video",
        "first_window": False,
        **extra,
    }


def _placed(asset_id=SOURCE, start=ORIGIN + 60 * NS, end=ORIGIN + 120 * NS, **extra) -> dict:
    """A 1.0.1 trigger: MediaWindowReady with timeline_start, live and derived declared."""
    placement = {
        "timeline_start": str(ORIGIN),
        "live": True,
        "derived": asset_id != SOURCE,
        **extra,
    }
    return _params(asset_id=asset_id, start=start, end=end, **placement)


def _asset_reads(platform: FakePlatform) -> list[str]:
    return [u for u in platform.urls if "/v1/assets/" in u]


def _input(params: dict | None) -> NodeInput:
    return NodeInput(data={"params": params} if params is not None else {})


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    # As the deploy worker injects them: the platform base carries the gateway's /v1
    # stage (shared_utilities.service_urls), the legacy per-service one does not.
    monkeypatch.setenv("ASSET_SERVICE_URL", "https://api.example.test")
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1/")
    import medialake_node_core.service_urls as su

    su._resolved_base_url = ""


@pytest.fixture
def ffmpeg_calls(monkeypatch):
    """ffmpeg replaced by a recorder that writes its output file."""
    calls: list[list[str]] = []

    def _run(args: list[str]) -> None:
        calls.append(args)
        Path(args[-1]).write_bytes(b"remuxed")

    monkeypatch.setattr(node, "run_ffmpeg", _run)
    return calls


_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def _run(ctx: FakeCtx, params: dict | None):
    return node.handler.__wrapped__(ctx, _input(params)).data


# ---------------------------------------------------------------------------
# The range from the trigger
# ---------------------------------------------------------------------------


def test_a_run_without_a_range_is_a_contract_error():
    ctx, _ = _ctx()
    with pytest.raises(NodeContractError, match="needs a range"):
        _run(ctx, {"asset_id": SOURCE})
    ctx, _ = _ctx(rangeSeconds={"start": 5})
    with pytest.raises(NodeContractError, match="rangeSeconds"):
        _run(ctx, {"asset_id": SOURCE})
    with pytest.raises(NodeContractError, match="range.end"):
        _run(ctx, _params(start=ORIGIN + 120 * NS, end=ORIGIN + 60 * NS))
    with pytest.raises(NodeContractError, match="nanoseconds"):
        _run(ctx, _params(start="60:0"))


def test_an_unknown_stage_is_refused():
    ctx, _ = _ctx(stage="pictures")
    with pytest.raises(NodeContractError, match="stage"):
        _run(ctx, _params())


# ---------------------------------------------------------------------------
# A live source through the read route
# ---------------------------------------------------------------------------


def test_a_muxed_source_range_is_read_remuxed_and_placed(ffmpeg_calls):
    ctx, platform = _ctx()
    for k in range(10):
        platform.add_segment("muxed", ORIGIN + (60 + 6 * k) * NS, ORIGIN + (66 + 6 * k) * NS)

    out = _run(ctx, _params())

    assert platform.reads == [
        {"window": {"kind": "range", "start": str(ORIGIN + 60 * NS), "end": str(ORIGIN + 120 * NS)}}
    ]
    assert len(platform.media.calls) == 10
    assert out["media"] == "source" and out["asset_id"] == SOURCE and out["source_asset_id"] is None
    assert out["origin"] == str(ORIGIN)
    assert out["range"] == {
        "start": str(ORIGIN + 60 * NS),
        "end": str(ORIGIN + 120 * NS),
        "duration_seconds": 60.0,
    }
    assert out["slice"] == {"start_seconds": 60.0, "end_seconds": 120.0}
    assert out["audio"]["offset_seconds"] == 60.0 and out["audio"]["duration_seconds"] == 60.0
    assert out["audio"]["segment_count"] == 10 and out["audio"]["uri"].endswith("/audio.m4a")
    assert out["video"]["has_audio"] is True and out["video"]["uri"].endswith("/clip.mp4")
    assert out["holes"] == []
    assert out["tracks"] == [
        {
            "track_id": "main",
            "role": "muxed",
            "container": "video/mp2t",
            "segment_count": 10,
            "byte_count": 10 * len(TS_OBJECT),
        }
    ]
    assert set(ctx.saved) == {"audio.m4a", "clip.mp4"}
    # What the handler emits is exactly what the manifest declares (gate G15 reads the
    # declaration; this is what holds the two together).
    assert_output_matches_manifest(out, _MANIFEST, handle="staged", label="muxed source range")
    # Two remuxes from one concat list: the stem (mono 16 kHz) and the stream-copied clip.
    assert [c[-1].rsplit("/", 1)[-1] for c in ffmpeg_calls] == ["audio.m4a", "clip.mp4"]
    assert (
        "-c:v" in ffmpeg_calls[1] and ffmpeg_calls[1][ffmpeg_calls[1].index("-c:v") + 1] == "copy"
    )


def test_a_window_on_a_derived_asset_reads_its_source_and_places_on_the_derived_timeline(
    ffmpeg_calls,
):
    ctx, platform = _ctx(stage="audio")
    derived_start = ORIGIN + 3600 * NS
    platform.derived_asset(timeline_start=derived_start)
    start, end = derived_start + 60 * NS, derived_start + 120 * NS
    for k in range(10):
        platform.add_segment("muxed", start + 6 * k * NS, start + (6 + 6 * k) * NS)
    ctx.subject_asset_ids = [DERIVED]

    out = _run(ctx, _params(asset_id=DERIVED, start=start, end=end))

    assert out["asset_id"] == DERIVED and out["source_asset_id"] == SOURCE
    assert out["origin"] == str(derived_start)
    assert out["slice"] == {"start_seconds": 60.0, "end_seconds": 120.0}
    assert out["audio"]["offset_seconds"] == 60.0
    assert out["video"] is None
    assert len(platform.reads) == 1  # read from the source's connector
    assert [c[-1].rsplit("/", 1)[-1] for c in ffmpeg_calls] == ["audio.m4a"]


def test_a_split_source_stages_only_what_the_stage_asks_for(ffmpeg_calls):
    ctx, platform = _ctx(stage="audio")
    for k in range(10):
        platform.add_segment("video", ORIGIN + (60 + 6 * k) * NS, ORIGIN + (66 + 6 * k) * NS)
        platform.add_segment("audio", ORIGIN + (60 + 6 * k) * NS, ORIGIN + (66 + 6 * k) * NS)

    out = _run(ctx, _params())

    assert len(platform.media.calls) == 10  # the video track is not downloaded for the stem
    assert out["audio"]["segment_count"] == 10 and out["video"] is None
    assert [t["role"] for t in out["tracks"]] == ["audio"]


def test_a_split_source_clip_shifts_the_audio_by_where_it_starts(ffmpeg_calls):
    ctx, platform = _ctx(stage="video")
    for k in range(10):
        platform.add_segment("video", ORIGIN + (60 + 6 * k) * NS, ORIGIN + (66 + 6 * k) * NS)
    for k in range(9):
        platform.add_segment("audio", ORIGIN + (66 + 6 * k) * NS, ORIGIN + (72 + 6 * k) * NS)

    out = _run(ctx, _params())

    (clip,) = ffmpeg_calls
    assert clip[clip.index("-itsoffset") + 1] == "6.000000000"
    assert out["video"]["has_audio"] is True and out["audio"] is None


def test_holes_are_reported_and_declared_in_the_concat_list(ffmpeg_calls, tmp_path):
    ctx, platform = _ctx(stage="audio")
    platform.add_segment("muxed", ORIGIN + 66 * NS, ORIGIN + 72 * NS)
    platform.add_segment("muxed", ORIGIN + 84 * NS, ORIGIN + 90 * NS)

    out = _run(ctx, _params(end=ORIGIN + 96 * NS))

    assert out["holes"] == [
        {"start": str(ORIGIN + 60 * NS), "end": str(ORIGIN + 66 * NS)},
        {"start": str(ORIGIN + 72 * NS), "end": str(ORIGIN + 84 * NS)},
        {"start": str(ORIGIN + 90 * NS), "end": str(ORIGIN + 96 * NS)},
    ]
    assert out["audio"]["offset_seconds"] == 66.0 and out["audio"]["duration_seconds"] == 24.0
    track = node.StagedTrack(
        track_id="main",
        role="muxed",
        container="video/mp2t",
        segments=(node.Segment("a", 0, 6 * NS, "u"), node.Segment("b", 18 * NS, 24 * NS, "u")),
        files=(tmp_path / "a.seg", tmp_path / "b.seg"),
        byte_count=0,
    )
    listing = node.concat_list(track)
    assert "duration 18.000000000" in listing and listing.rstrip().endswith("duration 6.000000000")


def test_a_range_with_no_segment_yet_is_transient():
    ctx, platform = _ctx()
    platform.add_segment("muxed", ORIGIN, ORIGIN + 6 * NS)
    with pytest.raises(NodeTransientError, match="no segment"):
        _run(ctx, _params())


def test_an_object_that_is_not_mpeg_ts_is_refused():
    ctx, platform = _ctx(stage="audio")
    platform.add_segment("muxed", ORIGIN + 60 * NS, ORIGIN + 66 * NS, body=b"<html>no</html>")
    with pytest.raises(NodePermanentError, match="not MPEG-TS"):
        _run(ctx, _params())


def test_an_expired_presigned_url_is_a_transient_fetch_error():
    ctx, platform = _ctx(stage="audio")
    platform.add_segment("muxed", ORIGIN + 60 * NS, ORIGIN + 66 * NS)
    url = next(iter(platform.media.objects))
    platform.media.objects[url] = Resp(403)
    with pytest.raises(TransientFetchError):
        _run(ctx, _params())


def test_read_route_refusals_are_named():
    ctx, platform = _ctx()
    platform.read_status = 403
    with pytest.raises(NodePermanentError, match="read-range"):
        _run(ctx, _params())
    platform.read_status = 404
    with pytest.raises(NodePermanentError, match="does not watch"):
        _run(ctx, _params())
    platform.read_status = 502
    with pytest.raises(NodeTransientError):
        _run(ctx, _params())


def test_a_truncated_read_asks_for_a_shorter_window():
    ctx, platform = _ctx()
    platform.add_segment("muxed", ORIGIN + 60 * NS, ORIGIN + 66 * NS)
    platform.warnings = ["RANGE_TRUNCATED"]
    with pytest.raises(NodePermanentError, match="shorter window"):
        _run(ctx, _params())


def test_a_missing_asset_is_permanent():
    ctx, platform = _ctx()
    platform.assets.clear()
    with pytest.raises(NodePermanentError, match="does not exist"):
        _run(ctx, _params())


# ---------------------------------------------------------------------------
# A file asset
# ---------------------------------------------------------------------------


def test_a_file_range_is_cut_from_the_resolved_file(ffmpeg_calls):
    ctx, platform = _ctx()
    platform.source_asset(with_location=False, timeline_start=None)

    out = _run(ctx, _params(start=90 * NS, end=150 * NS))

    assert out["media"] == "file" and out["origin"] == "0"
    assert out["slice"] == {"start_seconds": 90.0, "end_seconds": 150.0}
    assert ctx.assets.resolved == [
        (SOURCE, ["source/original", "proxy/viewing", "master/mezzanine"])
    ]
    stem, clip = ffmpeg_calls
    assert stem[stem.index("-ss") + 1] == "90.000000" and stem[stem.index("-t") + 1] == "60.000000"
    assert "libx264" in clip  # frame-accurate: re-encoded, not stream-copied
    assert out["audio"]["offset_seconds"] == 90.0 and out["video"]["segment_count"] == 1
    assert platform.reads == []


def test_a_configured_range_in_seconds_is_placed_against_the_origin(ffmpeg_calls):
    ctx, platform = _ctx(stage="audio", rangeSeconds={"start": 30, "end": 45})
    for k in range(3):
        platform.add_segment("muxed", ORIGIN + (30 + 6 * k) * NS, ORIGIN + (36 + 6 * k) * NS)

    out = _run(ctx, None)

    assert out["window_id"] is None
    assert out["range"] == {
        "start": str(ORIGIN + 30 * NS),
        "end": str(ORIGIN + 45 * NS),
        "duration_seconds": 15.0,
    }
    assert out["slice"] == {"start_seconds": 30.0, "end_seconds": 45.0}


def test_audio_format_wav_stages_a_16k_pcm_stem(ffmpeg_calls):
    ctx, platform = _ctx(stage="audio", audioFormat="wav", rangeSeconds={"start": 30, "end": 45})
    for k in range(3):
        platform.add_segment("muxed", ORIGIN + (30 + 6 * k) * NS, ORIGIN + (36 + 6 * k) * NS)

    out = _run(ctx, None)

    assert out["audio"]["uri"].endswith("/audio.wav")
    args = ffmpeg_calls[-1]
    assert args[-1].endswith("audio.wav")
    assert args[args.index("-c:a") + 1] == "pcm_s16le"
    assert args[args.index("-ar") + 1] == "16000" and args[args.index("-ac") + 1] == "1"
    # The output format is the last -f; the first is the concat demuxer's input.
    assert args[len(args) - 1 - args[::-1].index("-f") + 1] == "wav"


def test_align_audio_to_range_cuts_the_stem_to_the_range(ffmpeg_calls):
    ctx, platform = _ctx(
        stage="audio",
        audioFormat="wav",
        alignAudioToRange=True,
        rangeSeconds={"start": 32, "end": 44},
    )
    for k in range(3):
        platform.add_segment("muxed", ORIGIN + (30 + 6 * k) * NS, ORIGIN + (36 + 6 * k) * NS)

    out = _run(ctx, None)

    assert out["audio"]["offset_seconds"] == 32.0 and out["audio"]["duration_seconds"] == 12.0
    chain = ffmpeg_calls[-1][ffmpeg_calls[-1].index("-af") + 1]
    assert chain.startswith("aresample=async=1:first_pts=0,atrim=start=2.000000")
    assert chain.endswith("apad,atrim=duration=12.000000")


def test_align_pads_a_hole_before_the_first_segment():
    args = node.aligned_args(node.WAV_STEM_ARGS, trim_s=0.0, pad_ms=1500.0, duration_s=60.0)
    chain = args[args.index("-af") + 1]
    assert "adelay=1500.000:all=1" in chain and "atrim=start" not in chain


def test_the_default_audio_format_is_2_0_0s_aac_stem(ffmpeg_calls):
    ctx, platform = _ctx(stage="audio", rangeSeconds={"start": 30, "end": 45})
    platform.add_segment("muxed", ORIGIN + 30 * NS, ORIGIN + 45 * NS)
    out = _run(ctx, None)
    assert out["audio"]["uri"].endswith("/audio.m4a")
    assert ffmpeg_calls[-1][ffmpeg_calls[-1].index("-c:a") + 1] == "aac"


def test_an_unknown_audio_format_is_refused():
    ctx, _ = _ctx(stage="audio", audioFormat="flac", rangeSeconds={"start": 0, "end": 5})
    with pytest.raises(NodeContractError, match="audioFormat"):
        _run(ctx, None)


# ---------------------------------------------------------------------------
# A whole derived asset (2.0.0: staged, never registered)
# ---------------------------------------------------------------------------


def test_a_derived_asset_without_a_range_stages_its_derivation(ffmpeg_calls):
    ctx, platform = _ctx(stage="both")
    derived_start = ORIGIN + 3600 * NS
    platform.derived_asset(timeline_start=derived_start)
    platform.assets[DERIVED]["derivation"] = {
        "ruleId": "interval-3600-0",
        "method": "interval",
        "range": {"start": str(derived_start), "end": str(derived_start + 3600 * NS)},
    }
    for k in range(600):
        platform.add_segment("muxed", derived_start + 6 * k * NS, derived_start + (6 + 6 * k) * NS)
    ctx.subject_asset_ids = [DERIVED]

    out = _run(ctx, {"asset_id": DERIVED})

    assert out["range"] == {
        "start": str(derived_start),
        "end": str(derived_start + 3600 * NS),
        "duration_seconds": 3600.0,
    }
    assert out["slice"] == {"start_seconds": 0.0, "end_seconds": 3600.0}
    assert "registered" not in out and "_local" not in out
    assert ctx.assets.registered == [] and ctx.s3.published == []


def test_register_as_is_gone(ffmpeg_calls):
    """2.0.0 registers nothing, whatever an old configuration still says."""
    ctx, platform = _ctx(stage="audio", registerAs="source/original")
    platform.add_segment("muxed", ORIGIN + 60 * NS, ORIGIN + 66 * NS)
    out = _run(ctx, _params(end=ORIGIN + 66 * NS))
    assert "registered" not in out and ctx.assets.registered == []
    import json
    from pathlib import Path

    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    assert "registerAs" not in {p["name"] for p in manifest["parameters"]}


# ---------------------------------------------------------------------------
# 1.0.1: the trigger carries the placement, so the asset is never read (R9)
# ---------------------------------------------------------------------------


def test_a_window_trigger_with_its_placement_reads_no_asset(ffmpeg_calls):
    ctx, platform = _ctx()
    platform.assets.clear()  # any asset read would 404 and fail the run
    for k in range(10):
        platform.add_segment("muxed", ORIGIN + (60 + 6 * k) * NS, ORIGIN + (66 + 6 * k) * NS)

    out = _run(ctx, _placed())

    assert _asset_reads(platform) == []
    assert out["media"] == "source" and out["origin"] == str(ORIGIN)
    assert out["slice"] == {"start_seconds": 60.0, "end_seconds": 120.0}
    assert out["source_asset_id"] is None
    assert len(platform.reads) == 1


def test_a_derived_window_is_placed_on_the_cuts_start_from_the_event(ffmpeg_calls):
    """The event's timeline_start is the cut's start, so a derived asset whose timeline
    the connector has not written yet is still placed correctly."""
    ctx, platform = _ctx(stage="audio")
    platform.assets.clear()
    derived_start = ORIGIN + 3600 * NS
    start, end = derived_start + 60 * NS, derived_start + 120 * NS
    for k in range(10):
        platform.add_segment("muxed", start + 6 * k * NS, start + (6 + 6 * k) * NS)
    ctx.subject_asset_ids = [DERIVED]

    out = _run(
        ctx, _placed(asset_id=DERIVED, start=start, end=end, timeline_start=str(derived_start))
    )

    assert _asset_reads(platform) == []
    assert out["asset_id"] == DERIVED and out["source_asset_id"] == SOURCE
    assert out["origin"] == str(derived_start)
    assert out["slice"] == {"start_seconds": 60.0, "end_seconds": 120.0}
    assert len(platform.reads) == 1  # read from the source's connector


def test_a_file_window_with_its_placement_cuts_the_file_without_an_asset_read(ffmpeg_calls):
    ctx, platform = _ctx()
    platform.assets.clear()
    out = _run(ctx, _placed(start=90 * NS, end=150 * NS, timeline_start="0", live=False))
    assert _asset_reads(platform) == []
    assert out["media"] == "file" and out["origin"] == "0"
    assert ctx.assets.resolved[0][0] == SOURCE and platform.reads == []


def test_a_trigger_without_the_placement_falls_back_to_one_core_read(ffmpeg_calls):
    """A 1.0.0 template declares neither timeline_start nor live: one fields=core read
    of the subject (and of the source, for a derived asset) — never the tree."""
    ctx, platform = _ctx()
    for k in range(10):
        platform.add_segment("muxed", ORIGIN + (60 + 6 * k) * NS, ORIGIN + (66 + 6 * k) * NS)
    _run(ctx, _params())
    assert _asset_reads(platform) == [f"https://api.example.test/v1/assets/{SOURCE}?fields=core"]


def test_stale_work_from_a_killed_invocation_is_removed(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    stale = tmp_path / f"{node.WORK_PREFIX}abc"
    stale.mkdir()
    (stale / "seg-0001.ts").write_bytes(b"x" * 10)
    other = tmp_path / "someone-else"
    other.mkdir()
    node._clear_stale_work()
    assert not stale.exists()
    assert other.exists()
