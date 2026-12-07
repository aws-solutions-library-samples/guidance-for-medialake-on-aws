"""Unit tests for the audio-proxy node handler.

ffmpeg is injected via fakes (``_load_ffmpeg_exe`` / ``_run_ffmpeg`` are
monkeypatched) so the tests run without the native binary. S3 is a fake client
capturing generate_presigned_url / upload_file calls — and deliberately
*without* ``download_file``, so any regression back to staging the source on
local disk fails loudly here.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
import re
import subprocess
import urllib.error
import urllib.request

import pytest
from node_middleware import NodeContext, NodeInput

import handler as h

_PRESIGNED = (
    "https://src.s3.us-east-1.amazonaws.com/orig.wav"
    "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=deadbeef"
    "&X-Amz-Security-Token=tok"
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

_FFMPEG_STDERR = (
    "Input #0, wav, from 'source.wav':\n"
    "  Duration: 00:03:25.43, bitrate: 1411 kb/s\n"
    "  Stream #0:0: Audio: pcm_s16le ([1][0][0][0] / 0x0001), 44100 Hz, stereo\n"
    "Output #0, mp3, to 'proxy.mp3':\n"
)

#: Probe banner for a source with NO audio stream (silent clip / screen recording).
_FFMPEG_STDERR_VIDEO_ONLY = (
    "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'source.mp4':\n"
    "  Duration: 00:00:10.00, start: 0.000000, bitrate: 789 kb/s\n"
    "  Stream #0:0[0x1](und): Video: h264 (High), yuv420p, 640x360, 25 fps\n"
    "At least one output file must be specified\n"
)


class _FakeS3Client:
    """Fake S3 client exposing only the calls the streaming node may make.

    Serves one object's bytes with Range support so :class:`h.S3RangeProxy`
    can be exercised over a real loopback socket.
    """

    def __init__(self, body: bytes = b"SOURCEBYTES") -> None:
        self.body = body
        self.get_calls: list[dict] = []

    def head_object(self, Bucket: str, Key: str):  # noqa: N803 — boto3 naming
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None):  # noqa: N803
        import io

        self.get_calls.append({"bucket": Bucket, "key": Key, "range": Range})
        if Range is None:
            return {"Body": io.BytesIO(self.body), "ContentLength": len(self.body)}
        # "bytes=start-end" (end may be empty)
        spec = Range.split("=", 1)[1]
        start_s, _, end_s = spec.partition("-")
        start = int(start_s)
        end = int(end_s) if end_s else len(self.body) - 1
        end = min(end, len(self.body) - 1)
        chunk = self.body[start : end + 1]
        return {
            "Body": io.BytesIO(chunk),
            "ContentLength": len(chunk),
            "ContentRange": f"bytes {start}-{end}/{len(self.body)}",
        }

    # Deliberately NO download_file and NO upload_file: the source must never
    # be staged on /tmp, and the proxy must publish through
    # ctx.s3.publish_managed_file — either regression fails loudly here.


class _FakeS3:
    """Records publish_managed_file calls (the sanctioned publish path)."""

    def __init__(self) -> None:
        self.client = _FakeS3Client()
        self.published: list[dict] = []

    def publish_managed_file(
        self,
        *,
        instance_id: str,
        name: str,
        path: str,
        content_type: str,
        destination_uri: str,
    ) -> str:
        with open(path, "rb") as f:
            body = f.read()
        self.published.append(
            {
                "instance_id": instance_id,
                "name": name,
                "path": path,
                "body": body,
                "content_type": content_type,
                "destination_uri": destination_uri,
            }
        )
        return destination_uri


class _FakeSubject:
    """A ResolvedSubject stand-in: what the middleware hands a declaring node."""

    def __init__(self, asset_id: str, uri: str) -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self):
        return SimpleNamespace(component_id="comp-1", role="primary", uri=self._uri)


class _FakeAssets:
    """Stands in for ctx.assets when a node resolves an explicit config asset_id."""

    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)

    def __init__(self, uri: str = "s3://src/resolved.wav") -> None:
        self._uri = uri
        self.calls: list[tuple[str, list[str]]] = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


#: The asset every handler-level test runs on.
ASSET_ID = "a-1"


def _ctx(
    config: dict, *, subject_uri: str = "s3://src/o.wav", asset_id: str = ASSET_ID
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="audio-proxy",
        instance_id="n_aud0001",
        version="1.1.0",
        config=config,
        s3=_FakeS3(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    # The middleware resolves the subject from the manifest's consumes.accepts
    # before the handler runs, so a handler-level test starts from a resolved
    # subject rather than from a location on a payload.
    # The subject is the asset the test is ABOUT. Default it from config.asset_id so a
    # test that names an asset there automatically gets a matching subject — otherwise
    # the handler sees subject.asset_id != asset_id and falls through to the
    # explicit-asset_id resolve path, reading different bytes than the test set up.
    _subject_asset = config.get("asset_id") or asset_id
    ctx.subject = _FakeSubject(_subject_asset, subject_uri) if subject_uri else None
    ctx.assets = _FakeAssets()
    return ctx


@pytest.fixture(autouse=True)
def _fake_ffmpeg(monkeypatch):
    """Fake the ffmpeg binary + subprocess run: writes the output file itself."""
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")

    captured: dict = {}

    def _fake_run(args: list[str]) -> subprocess.CompletedProcess:
        # A probe invocation ends at the input (`-i <src>`, no output): like
        # real ffmpeg, print the stream banner and exit non-zero without
        # touching any file.
        if args[-2] == "-i":
            return subprocess.CompletedProcess(
                args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR
            )
        captured["args"] = args
        # ffmpeg's output path is the final argument.
        with open(args[-1], "wb") as f:
            f.write(b"MP3PROXYBYTES")
        return subprocess.CompletedProcess(
            args=args, returncode=0, stdout="", stderr=_FFMPEG_STDERR
        )

    monkeypatch.setattr(h, "_run_ffmpeg", _fake_run)
    return captured


# ---------------------------------------------------------------------------
# Duration parsing
# ---------------------------------------------------------------------------


class TestParseDuration:
    def test_parses_hms(self):
        assert h.parse_duration_seconds(_FFMPEG_STDERR) == 205.43

    def test_no_duration_returns_none(self):
        assert h.parse_duration_seconds("no banner here") is None

    def test_empty(self):
        assert h.parse_duration_seconds("") is None


# ---------------------------------------------------------------------------
# Presigned-URL redaction (SigV4 material must never reach a log)
# ---------------------------------------------------------------------------


class TestRedactSignedUrls:
    def test_strips_query_string(self):
        out = h.redact_signed_urls(f"Error opening input: {_PRESIGNED}")
        assert "X-Amz-Signature" not in out
        assert "X-Amz-Security-Token" not in out
        assert "https://src.s3.us-east-1.amazonaws.com/orig.wav?<redacted>" in out

    def test_leaves_plain_text_alone(self):
        assert h.redact_signed_urls("boom: unsupported codec") == ("boom: unsupported codec")

    def test_handles_multiple_urls_and_empty(self):
        assert h.redact_signed_urls("") == ""
        out = h.redact_signed_urls(f"{_PRESIGNED} and {_PRESIGNED}")
        assert "deadbeef" not in out
        assert out.count("<redacted>") == 2


# ---------------------------------------------------------------------------
# Source resolution (parity with image-proxy)
# ---------------------------------------------------------------------------


class TestResolveSourceUri:
    def test_config_source_uri_wins(self):
        # An explicit source_uri is the author pointing at specific bytes —
        # typically an intermediate an upstream node just wrote — so it outranks
        # even a resolved subject.
        ctx = _ctx({})
        uri = h.resolve_source_uri({"source_uri": "s3://b/k.wav"}, {}, ASSET_ID, "t-1", ctx=ctx)
        assert uri == "s3://b/k.wav"

    def test_uses_the_middleware_resolved_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.flac")
        uri = h.resolve_source_uri({}, {}, ASSET_ID, "t-1", ctx=ctx)
        assert uri == "s3://b/subject.flac"
        assert ctx.assets.calls == [], "the subject was already resolved; do not resolve again"

    def test_resolves_an_explicit_asset_id_that_is_not_the_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.flac")
        uri = h.resolve_source_uri({}, {}, "a-other", "t-1", ctx=ctx)
        assert uri == "s3://src/resolved.wav"
        assert ctx.assets.calls == [("a-other", ["source/original"])]

    def test_a_payload_location_is_IGNORED(self):
        """The behaviour this refactor exists to remove.

        A URI on an event is a cached authorization and storage decision: it goes
        stale, it encodes a storage class that may since have become Glacier, and
        it is only present when the trigger happened to be an ingest. Two
        pipelines differing only in their trigger behaved differently because of
        exactly this fallback.
        """
        ctx = _ctx({}, subject_uri="s3://b/subject.flac")
        payload = {
            "detail": {"uri": "s3://stale/from-event.wav"},
            "s3_uri": "s3://stale/also-ignored.wav",
            "bucket": "stale",
            "key": "nope.wav",
        }
        uri = h.resolve_source_uri({}, payload, ASSET_ID, "t-1", ctx=ctx)
        assert uri == "s3://b/subject.flac"

    def test_missing_raises_and_explains_why_it_will_not_guess(self, monkeypatch):
        monkeypatch.delenv("CONTENT_BUCKET", raising=False)
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(h.MissingSourceError) as exc:
            h.resolve_source_uri({}, {"detail": {"uri": "s3://stale/x.wav"}}, None, "", ctx=ctx)
        assert "does NOT read a location off the upstream payload" in str(exc.value)


# ---------------------------------------------------------------------------
# Streamed input wiring
# ---------------------------------------------------------------------------


#: The handler must hand ffmpeg a numeric loopback URL — the static ffmpeg
#: build cannot resolve hostnames in the Lambda container, so ANY hostname-
#: bearing URL (including presigned S3) is a regression to a broken read.
_LOOPBACK_URL = re.compile(r"^http://127\.0\.0\.1:\d+/source$")


class TestS3RangeProxy:
    """Real loopback round trips against the fake S3 client."""

    def test_full_get_streams_the_object(self):
        client = _FakeS3Client(body=b"0123456789abcdef")
        with h.S3RangeProxy(client, "src", "orig.wav") as url:
            assert _LOOPBACK_URL.match(url)
            with urllib.request.urlopen(url) as resp:
                assert resp.status == 200
                assert resp.headers["Accept-Ranges"] == "bytes"
                assert resp.read() == b"0123456789abcdef"

    def test_range_get_returns_206_with_content_range(self):
        """Seeking is the whole point — MP4/MOV need the trailing moov atom."""
        client = _FakeS3Client(body=b"0123456789abcdef")
        with h.S3RangeProxy(client, "src", "orig.mov") as url:
            req = urllib.request.Request(url, headers={"Range": "bytes=4-7"})
            with urllib.request.urlopen(req) as resp:
                assert resp.status == 206
                assert resp.headers["Content-Range"] == "bytes 4-7/16"
                assert resp.read() == b"4567"
        # The range was forwarded to S3, not served from a buffered whole.
        assert client.get_calls[-1]["range"] == "bytes=4-7"

    def test_head_reports_length_without_a_body(self):
        client = _FakeS3Client(body=b"0123456789")
        with h.S3RangeProxy(client, "src", "orig.wav") as url:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req) as resp:
                assert resp.status == 200
                assert resp.headers["Content-Length"] == "10"

    def test_server_stops_on_exit(self):
        client = _FakeS3Client()
        with h.S3RangeProxy(client, "src", "k") as url:
            pass
        with pytest.raises(urllib.error.URLError):
            urllib.request.urlopen(url, timeout=1)


class TestStreamedInput:
    def test_ffmpeg_reads_the_loopback_proxy_url(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-123"}, asset_id="asset-123")
        h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/orig.wav"}}))
        # ffmpeg reads the loopback proxy URL — numeric host, no DNS, and
        # emphatically NOT a presigned hostname URL (unresolvable in Lambda).
        args = _fake_ffmpeg["args"]
        assert _LOOPBACK_URL.match(args[args.index("-i") + 1])

    def test_source_is_never_written_to_local_disk(self, _fake_ffmpeg):
        """The fake client has no download_file — staging would AttributeError."""
        ctx = _ctx({"asset_id": "asset-123"}, asset_id="asset-123")
        h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/orig.wav"}}))
        assert not hasattr(ctx.s3.client, "download_file")
        # Only the MP3 touches the filesystem.
        assert _fake_ffmpeg["args"][-1].endswith("proxy.mp3")

    def test_remote_reader_options_are_applied(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-123"}, asset_id="asset-123")
        h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/orig.mov"}}))
        args = _fake_ffmpeg["args"]
        # Ranged seeking is required for containers with a trailing index.
        assert args[args.index("-seekable") + 1] == "1"
        assert args[args.index("-multiple_requests") + 1] == "1"
        # Transient resets must resume, not lose the invocation.
        assert args[args.index("-reconnect") + 1] == "1"
        assert args[args.index("-reconnect_streamed") + 1] == "1"
        assert args[args.index("-reconnect_on_network_error") + 1] == "1"
        assert "-reconnect_delay_max" in args
        # Reader options must precede the input they apply to.
        assert args.index("-seekable") < args.index("-i")

    def test_local_input_gets_no_remote_options(self, _fake_ffmpeg, tmp_path):
        src = tmp_path / "in.wav"
        src.write_bytes(b"RIFF")
        h._transcode_to_mp3(
            str(src),
            str(tmp_path / "out.mp3"),
            bitrate_kbps=128,
            sample_rate=48000,
            channels=2,
        )
        assert "-seekable" not in _fake_ffmpeg["args"]


# ---------------------------------------------------------------------------
# Handler happy path
# ---------------------------------------------------------------------------


class TestHandler:
    def test_uploads_proxy_and_returns_component(self, _fake_ffmpeg):
        ctx = _ctx(
            {"asset_id": "asset-123"},
            asset_id="asset-123",
            subject_uri="s3://src/orig.wav",
        )
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        # One managed mp3 published from disk through the sanctioned
        # stage-then-copy path (staged in the step folder, copied to Derived).
        pubs = ctx.s3.published
        assert len(pubs) == 1
        pub = pubs[0]
        assert pub["instance_id"] == "n_aud0001"
        assert pub["name"] == "proxy.mp3"
        assert pub["content_type"] == "audio/mpeg"
        key = pub["destination_uri"].removeprefix("s3://derived-bucket/")
        assert key.startswith("tenant/t-1/assets/asset-123/representations/")
        assert key.endswith("/proxy.mp3")
        # Streamed from disk: the helper received a PATH, not bytes.
        assert pub["path"].endswith("proxy.mp3")
        assert pub["body"] == b"MP3PROXYBYTES"

        # Output carries a ready-to-register managed component.
        assert out.data["asset_id"] == "asset-123"
        assert out.data["source_uri"] == "s3://src/orig.wav"
        proxy = out.data["proxy"]
        assert proxy["origin"] == "managed"
        assert proxy["key"] == key
        assert proxy["components"][0]["kind"] == "audio"
        assert proxy["components"][0]["format"] == "mp3"
        assert proxy["technical"]["mediaType"] == "audio"
        assert proxy["technical"]["codec"] == "mp3"
        assert proxy["technical"]["duration_seconds"] == 205.43
        assert proxy["technical"]["size_bytes"] == len(b"MP3PROXYBYTES")

    def test_ffmpeg_invocation_carries_config(self, _fake_ffmpeg):
        ctx = _ctx(
            {
                "asset_id": "a-1",
                "audio_bitrate_kbps": 192,
                "sample_rate": 44100,
                "channels": 1,
            }
        )
        h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mp3"}}))
        args = _fake_ffmpeg["args"]
        assert args[0] == "/fake/ffmpeg"
        assert "-b:a" in args and args[args.index("-b:a") + 1] == "192k"
        assert "-ar" in args and args[args.index("-ar") + 1] == "44100"
        assert "-ac" in args and args[args.index("-ac") + 1] == "1"
        # Delivery-proxy hygiene: no video streams, stripped metadata, MP3 codec.
        assert "-vn" in args
        assert "-map_metadata" in args
        assert "libmp3lame" in args

    def test_video_source_yields_an_audio_only_stem(self, _fake_ffmpeg):
        """The video pipeline points this node at the source original."""
        ctx = _ctx({})
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a-vid", "uri": "s3://src/master.mxf"}}),
        )
        args = _fake_ffmpeg["args"]
        assert _LOOPBACK_URL.match(args[args.index("-i") + 1])
        assert "-vn" in args
        assert out.data["proxy"]["technical"]["mediaType"] == "audio"

    def test_asset_id_from_ingest_detail(self, _fake_ffmpeg):
        """The asset ID still comes off an ingest payload; the LOCATION does not."""
        ctx = _ctx({}, asset_id="a-from-detail")
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a-from-detail"}}),
        )
        assert out.data["asset_id"] == "a-from-detail"

    def test_asset_id_falls_back_to_the_resolved_subject(self, _fake_ffmpeg):
        """A downstream node gets its asset from the SUBJECT, not the payload.

        The trigger worker seeds a flat ``assetId`` for ENTRY nodes only. A node wired
        behind another receives that node's output, which need not carry an asset id —
        so before this fallback the node was rejected for want of an id the middleware
        had already resolved onto the context, while its manifest declared
        ``consumes.subject: required``.
        """
        ctx = _ctx({}, asset_id="a-from-subject", subject_uri="s3://src/o.wav")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert out.data["asset_id"] == "a-from-subject"

    def test_missing_asset_id_raises(self):
        """No asset id from config, the payload, OR the run's subject.

        The subject is now a legitimate source of the id — that is what makes the
        declared ``consumes.subject`` contract usable past the first hop — so this
        must clear it to exercise the genuine "no asset anywhere" refusal.
        """
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(ValueError, match="asset_id"):
            h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))

    @staticmethod
    def _probe_ok_transcode_fails(stderr: str):
        """ffmpeg fake: probe sees audio; the transcode then fails."""

        def _fake_run(args):
            if args[-2] == "-i":
                return subprocess.CompletedProcess(
                    args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR
                )
            return subprocess.CompletedProcess(args=args, returncode=1, stdout="", stderr=stderr)

        return _fake_run

    def test_ffmpeg_failure_raises_with_stderr_tail(self, monkeypatch):
        """A transcode failure on a source that HAS audio is still an error."""
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        monkeypatch.setattr(
            h, "_run_ffmpeg", self._probe_ok_transcode_fails("boom: unsupported codec")
        )
        ctx = _ctx({"asset_id": "a-1"})
        with pytest.raises(RuntimeError, match="unsupported codec"):
            h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))

    def test_ffmpeg_failure_does_not_leak_the_signature(self, monkeypatch):
        """ffmpeg echoes its input URL — the raised error must be redacted."""
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        monkeypatch.setattr(
            h,
            "_run_ffmpeg",
            self._probe_ok_transcode_fails(f"[in#0] Error opening input: {_PRESIGNED}: I/O error"),
        )
        ctx = _ctx({"asset_id": "a-1"})
        with pytest.raises(RuntimeError) as excinfo:
            h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))
        message = str(excinfo.value)
        assert "X-Amz-Signature" not in message
        assert "deadbeef" not in message
        assert "<redacted>" in message

    def test_no_partial_proxy_is_uploaded_on_failure(self, monkeypatch):
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        monkeypatch.setattr(h, "_run_ffmpeg", self._probe_ok_transcode_fails("boom"))
        ctx = _ctx({"asset_id": "a-1"})
        with pytest.raises(RuntimeError):
            h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))
        assert ctx.s3.published == []

    def test_video_only_source_skips_instead_of_failing(self, monkeypatch):
        """A source with NO audio stream (silent clip, screen recording) must
        skip gracefully: no proxy, no exception, downstream registration
        no-ops. The probe runs over the same presigned URL as the transcode."""
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        transcodes: list[list[str]] = []
        probes: list[list[str]] = []

        def _fake_run(args):
            if args[-2] == "-i":  # probe: video-only banner
                probes.append(args)
                return subprocess.CompletedProcess(
                    args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR_VIDEO_ONLY
                )
            transcodes.append(args)  # pragma: no cover - must not happen
            return subprocess.CompletedProcess(args=args, returncode=1, stdout="", stderr="")

        monkeypatch.setattr(h, "_run_ffmpeg", _fake_run)
        ctx = _ctx(
            {"asset_id": "a-video-only"},
            asset_id="a-video-only",
            subject_uri="s3://src/silent.mp4",
        )

        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        assert transcodes == [], "no transcode may be attempted without audio"
        assert ctx.s3.published == [], "nothing published"
        assert out.data["proxy"] is None
        assert out.data["skipped"]["reason"] == "no_audio_stream"
        assert out.data["asset_id"] == "a-video-only"
        assert out.data["source_uri"] == "s3://src/silent.mp4"
        # The probe streams too: loopback proxy URL + the remote reader options.
        probe_args = probes[0]
        assert _LOOPBACK_URL.match(probe_args[probe_args.index("-i") + 1])
        assert "-seekable" in probe_args

    def test_probe_regex_detects_audio_stream(self):
        assert h._AUDIO_STREAM_RE.search(_FFMPEG_STDERR)
        assert not h._AUDIO_STREAM_RE.search(_FFMPEG_STDERR_VIDEO_ONLY)


# ---------------------------------------------------------------------------
# 2.0.1: the handler's output is held to the manifest
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestOutputContract:
    def test_happy_path_matches_the_declared_schema(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-123"}, asset_id="asset-123", subject_uri="s3://src/orig.wav")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert_output_matches_manifest(out.data, _MANIFEST, label="audio proxy")

    def test_the_component_is_root_addressed(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-123"}, asset_id="asset-123", subject_uri="s3://src/orig.wav")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        proxy = next(v for v in out.data.values() if isinstance(v, dict) and v.get("components"))
        assert proxy["components"][0]["locations"] == [
            {"rootId": "managed:derived", "key": proxy["key"]}
        ]
