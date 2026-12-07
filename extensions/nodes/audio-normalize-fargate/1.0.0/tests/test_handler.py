"""Unit tests for the audio-normalize node handler.

ffmpeg is injected via fakes (``_load_ffmpeg_exe`` / ``_run_ffmpeg`` are
monkeypatched) so the tests run without the native binary. S3 is a fake client
capturing publish calls — and deliberately *without* ``download_file``, so any
regression back to staging the source on local disk fails loudly here.
"""

from __future__ import annotations

import logging
import re
import subprocess

import handler as h
import pytest
from node_middleware import NodeContext, NodeContractError, NodeInput

_PRESIGNED = (
    "https://src.s3.us-east-1.amazonaws.com/orig.wav"
    "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=deadbeef"
    "&X-Amz-Security-Token=tok"
)

_FFMPEG_STDERR = (
    "Input #0, wav, from 'source.wav':\n"
    "  Duration: 00:03:25.43, bitrate: 1411 kb/s\n"
    "  Stream #0:0: Audio: pcm_s16le ([1][0][0][0] / 0x0001), 44100 Hz, stereo\n"
    "Output #0, wav, to 'normalized.wav':\n"
)

#: Probe banner for a source with NO audio stream (silent clip / screen recording).
_FFMPEG_STDERR_VIDEO_ONLY = (
    "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'source.mp4':\n"
    "  Duration: 00:00:10.00, start: 0.000000, bitrate: 789 kb/s\n"
    "  Stream #0:0[0x1](und): Video: h264 (High), yuv420p, 640x360, 25 fps\n"
    "At least one output file must be specified\n"
)

#: ffmpeg must read a numeric loopback URL — the static build cannot resolve
#: hostnames in the Lambda container.
_LOOPBACK_URL = re.compile(r"^http://127\.0\.0\.1:\d+/source$")


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeS3Client:
    """Fake S3 client exposing only the calls the streaming node may make."""

    def __init__(self, body: bytes = b"SOURCEBYTES") -> None:
        self.body = body

    def head_object(self, Bucket: str, Key: str):  # noqa: N803 — boto3 naming
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None):  # noqa: N803
        import io

        if Range is None:
            return {"Body": io.BytesIO(self.body), "ContentLength": len(self.body)}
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

    # Deliberately NO download_file: the source must never be staged on /tmp.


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


def _ctx(config: dict) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="audio-normalize",
        instance_id="n_norm0001",
        version="2.0.0",
        config=config,
        s3=_FakeS3(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


@pytest.fixture(autouse=True)
def _fake_ffmpeg(monkeypatch):
    """Fake the ffmpeg binary + subprocess run: writes the output file itself.

    Captures every transcode invocation (probe invocations — ``-i`` last —
    are answered with the audio banner and captured separately).
    """
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")

    captured: dict = {"transcodes": [], "probes": []}

    def _fake_run(args: list[str]) -> subprocess.CompletedProcess:
        if args[-2] == "-i":  # probe: banner only, non-zero exit like real ffmpeg
            captured["probes"].append(args)
            return subprocess.CompletedProcess(
                args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR
            )
        captured["transcodes"].append(args)
        with open(args[-1], "wb") as f:
            f.write(b"WAVBYTES")
        return subprocess.CompletedProcess(
            args=args, returncode=0, stdout="", stderr=_FFMPEG_STDERR
        )

    monkeypatch.setattr(h, "_run_ffmpeg", _fake_run)
    return captured


# ---------------------------------------------------------------------------
# Happy path — analysis master only
# ---------------------------------------------------------------------------


class TestNormalizeMaster:
    def test_publishes_wav_and_returns_component(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-123"})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/orig.mp3"}}))

        pubs = ctx.s3.published
        assert len(pubs) == 1
        pub = pubs[0]
        assert pub["name"] == "normalized.wav"
        assert pub["content_type"] == "audio/wav"
        key = pub["destination_uri"].removeprefix("s3://derived-bucket/")
        assert key.startswith("tenant/t-1/assets/asset-123/representations/")
        assert key.endswith("/normalized.wav")

        normalized = out.data["normalized"]
        assert normalized["origin"] == "managed"
        assert normalized["key"] == key
        assert normalized["components"][0]["kind"] == "audio"
        assert normalized["components"][0]["format"] == "wav"
        # Registered by storage root and key: the Derived bucket is managed:derived.
        (location,) = normalized["components"][0]["locations"]
        assert location == {"rootId": "managed:derived", "key": normalized["key"]}
        tech = normalized["technical"]
        assert tech["codec"] == "pcm_s16le"
        assert tech["sample_rate"] == 44100
        assert tech["channels"] == 2
        assert tech["profile"] == "wav-44100-2ch"
        assert tech["duration_seconds"] == 205.43
        assert tech["size_bytes"] == len(b"WAVBYTES")

        # No derivative unless asked for.
        assert out.data["asr_derivative"] is None
        assert out.data["analysis_profile"] == {
            "profile": "wav-44100-2ch",
            "sample_rate": 44100,
            "channels": 2,
            "codec": "pcm_s16le",
            "duration_seconds": 205.43,
        }
        assert out.data["asset_id"] == "asset-123"
        assert out.data["source_uri"] == "s3://src/orig.mp3"

    def test_ffmpeg_invocation_is_canonical_pcm(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "a-1"})
        h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.flac"}}))
        (args,) = _fake_ffmpeg["transcodes"]
        assert args[0] == "/fake/ffmpeg"
        assert args[args.index("-c:a") + 1] == "pcm_s16le"
        assert args[args.index("-ar") + 1] == "44100"
        assert args[args.index("-ac") + 1] == "2"
        # Analysis-master hygiene: no video streams, stripped metadata.
        assert "-vn" in args
        assert "-map_metadata" in args
        # Reads through the loopback proxy with the remote reader options.
        assert _LOOPBACK_URL.match(args[args.index("-i") + 1])
        assert args[args.index("-seekable") + 1] == "1"
        assert args.index("-seekable") < args.index("-i")

    def test_config_overrides_rate_and_channels(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "a-1", "sample_rate": 48000, "channels": 1})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))
        (args,) = _fake_ffmpeg["transcodes"]
        assert args[args.index("-ar") + 1] == "48000"
        assert args[args.index("-ac") + 1] == "1"
        assert out.data["analysis_profile"]["profile"] == "wav-48000-1ch"

    def test_source_is_never_written_to_local_disk(self, _fake_ffmpeg):
        """The fake client has no download_file — staging would AttributeError."""
        ctx = _ctx({"asset_id": "a-1"})
        h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))
        assert not hasattr(ctx.s3.client, "download_file")


# ---------------------------------------------------------------------------
# ASR derivative
# ---------------------------------------------------------------------------


class TestAsrDerivative:
    def test_emits_16k_mono_from_local_master(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-9", "emit_asr_derivative": True})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/orig.wav"}}))

        master_args, asr_args = _fake_ffmpeg["transcodes"]
        # Derivative reads the LOCAL master — one decode of the remote source.
        asr_input = asr_args[asr_args.index("-i") + 1]
        assert asr_input.endswith("normalized.wav")
        assert not _LOOPBACK_URL.match(asr_input)
        assert "-seekable" not in asr_args  # local input: no remote options
        assert asr_args[asr_args.index("-ar") + 1] == "16000"
        assert asr_args[asr_args.index("-ac") + 1] == "1"

        # Both outputs published, each under its own representation key.
        names = [p["name"] for p in ctx.s3.published]
        assert names == ["normalized.wav", "asr-16k-mono.wav"]
        asr = out.data["asr_derivative"]
        assert asr["technical"]["sample_rate"] == 16000
        assert asr["technical"]["channels"] == 1
        assert asr["technical"]["profile"] == "wav-16000-1ch"
        assert asr["key"].endswith("/asr-16k-mono.wav")
        assert asr["key"] != out.data["normalized"]["key"]

    def test_disabled_by_default(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "a-1"})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))
        assert len(_fake_ffmpeg["transcodes"]) == 1
        assert out.data["asr_derivative"] is None


# ---------------------------------------------------------------------------
# Skip contract (video-only sources)
# ---------------------------------------------------------------------------


class TestSkip:
    def test_video_only_source_skips_instead_of_failing(self, monkeypatch):
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        transcodes: list[list[str]] = []

        def _fake_run(args):
            if args[-2] == "-i":
                return subprocess.CompletedProcess(
                    args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR_VIDEO_ONLY
                )
            transcodes.append(args)  # pragma: no cover - must not happen
            return subprocess.CompletedProcess(args=args, returncode=1, stdout="", stderr="")

        monkeypatch.setattr(h, "_run_ffmpeg", _fake_run)
        ctx = _ctx({"asset_id": "a-silent", "emit_asr_derivative": True})

        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/silent.mp4"}}))

        assert transcodes == [], "no transcode may be attempted without audio"
        assert ctx.s3.published == []
        assert out.data["normalized"] is None
        assert out.data["asr_derivative"] is None
        assert out.data["analysis_profile"] is None
        assert out.data["skipped"]["reason"] == "no_audio_stream"
        assert out.data["asset_id"] == "a-silent"


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------


class TestFailures:
    @staticmethod
    def _probe_ok_transcode_fails(stderr: str):
        def _fake_run(args):
            if args[-2] == "-i":
                return subprocess.CompletedProcess(
                    args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR
                )
            return subprocess.CompletedProcess(args=args, returncode=1, stdout="", stderr=stderr)

        return _fake_run

    def test_ffmpeg_failure_raises_with_stderr_tail(self, monkeypatch):
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        monkeypatch.setattr(
            h, "_run_ffmpeg", self._probe_ok_transcode_fails("boom: unsupported codec")
        )
        ctx = _ctx({"asset_id": "a-1"})
        with pytest.raises(RuntimeError, match="unsupported codec"):
            h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))
        assert ctx.s3.published == []

    def test_ffmpeg_failure_does_not_leak_signed_urls(self, monkeypatch):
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

    def test_missing_asset_id_raises(self, _fake_ffmpeg):
        ctx = _ctx({})
        with pytest.raises(ValueError, match="asset_id"):
            h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))


# ---------------------------------------------------------------------------
# Source resolution (parity with audio-proxy)
# ---------------------------------------------------------------------------


class TestResolveSourceUri:
    def test_config_source_uri_wins(self):
        uri, rep = h.resolve_source_uri({"source_uri": "s3://b/k.wav"}, {}, "a-1", "t-1")
        assert (uri, rep) == ("s3://b/k.wav", None)

    def test_detail_uri(self):
        uri, _ = h.resolve_source_uri({}, {"detail": {"uri": "s3://b/orig.flac"}}, "a-1", "t-1")
        assert uri == "s3://b/orig.flac"

    def test_upstream_source_uri_field(self):
        uri, _ = h.resolve_source_uri({}, {"source_uri": "s3://b/fwd.mp3"}, "a-1", "t-1")
        assert uri == "s3://b/fwd.mp3"

    def test_bucket_key(self):
        uri, _ = h.resolve_source_uri({}, {"bucket": "b", "key": "k.aif"}, "a-1", "t-1")
        assert uri == "s3://b/k.aif"

    def test_no_location_and_no_accessor_raises(self):
        with pytest.raises(h.MissingSourceError, match="no asset id \\+ asset accessor"):
            h.resolve_source_uri({}, {}, None, "")

    def test_the_content_bucket_path_is_never_fabricated(self, monkeypatch):
        """1.0.0 guessed s3://{CONTENT_BUCKET}/tenants/{t}/assets/{a} — a key the intake
        layout never produces. With the env var set and no accessor, 1.1.0 refuses."""
        monkeypatch.setenv("CONTENT_BUCKET", "content-bucket")
        with pytest.raises(h.MissingSourceError):
            h.resolve_source_uri({}, {}, "a-1", "t-1")

    def test_falls_back_to_the_resolved_source_original(self):
        assets = _FakeAssets()
        uri, rep = h.resolve_source_uri({}, {}, "a-1", "t-1", assets=assets)
        assert (uri, rep) == ("s3://intake/tenants/t-1/a-1/master.mxf", "rep-src-4")
        assert assets.calls == [{"asset_id": "a-1", "accepts": ["source/original"]}]

    def test_an_upstream_location_wins_over_the_resolver(self):
        assets = _FakeAssets()
        uri, rep = h.resolve_source_uri(
            {}, {"detail": {"uri": "s3://b/orig.flac"}}, "a-1", "t-1", assets=assets
        )
        assert (uri, rep) == ("s3://b/orig.flac", None)
        assert assets.calls == []

    def test_an_unresolvable_source_is_a_missing_source(self):
        from node_middleware.assets import SubjectUnresolvedError

        assets = _FakeAssets(
            error=SubjectUnresolvedError("nothing", asset_id="a-1", accepts=["source/original"])
        )
        with pytest.raises(h.MissingSourceError, match="no readable source/original"):
            h.resolve_source_uri({}, {}, "a-1", "t-1", assets=assets)


class _FakeAssets:
    """resolve_subject double answering a source/original on an intake bucket."""

    def __init__(
        self,
        *,
        error: Exception | None = None,
        uri: str | None = None,
        reps: list[dict] | None = None,
    ) -> None:
        self.calls: list[dict] = []
        self.error = error
        self.uri = uri if uri is not None else "s3://intake/tenants/t-1/a-1/master.mxf"
        self.reps = reps or []
        self.list_calls: list[str] = []

    def list_representations(self, asset_id: str) -> list[dict]:
        self.list_calls.append(asset_id)
        return list(self.reps)

    def resolve_subject(self, asset_id: str, *, accepts: list[str], **kwargs):
        from node_middleware.assets import ResolvedComponent, ResolvedSubject

        self.calls.append({"asset_id": asset_id, "accepts": list(accepts)})
        if self.error is not None:
            raise self.error
        return ResolvedSubject(
            asset_id=asset_id,
            representation_id="rep-src-4",
            purpose="source/original",
            purpose_requested=list(accepts),
            structure="single_file",
            primary_component_id="comp-1",
            components=[
                ResolvedComponent(component_id="comp-1", role="primary", kind="video", uri=self.uri)
            ],
            version_id="ver-4",
            _signed=False,
        )


# ---------------------------------------------------------------------------
# 1.1.0: resolved source + master publish gating
# ---------------------------------------------------------------------------


class TestResolvedSourceAndMasterGating:
    def test_source_resolved_through_the_asset_service_when_nothing_names_it(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-123"})
        ctx.assets = _FakeAssets()
        out = h.handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-123"}))

        assert ctx.assets.calls == [{"asset_id": "asset-123", "accepts": ["source/original"]}]
        assert out.data["source_uri"] == "s3://intake/tenants/t-1/a-1/master.mxf"
        assert out.data["source_representation_id"] == "rep-src-4"

    def test_source_representation_id_is_none_when_the_payload_named_the_bytes(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-123"})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/orig.mp3"}}))
        assert out.data["source_representation_id"] is None

    def test_master_off_publishes_only_the_asr_derivative(self, _fake_ffmpeg):
        ctx = _ctx(
            {"asset_id": "asset-9", "emit_asr_derivative": True, "emit_analysis_master": False}
        )
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))

        # The master is still DECODED (it is the ASR intermediate) — two transcodes...
        assert len(_fake_ffmpeg["transcodes"]) == 2
        # ...but only the derivative is published.
        assert [p["name"] for p in ctx.s3.published] == ["asr-16k-mono.wav"]
        assert out.data["normalized"] is None
        asr = out.data["asr_derivative"]
        assert asr["technical"]["profile"] == "wav-16000-1ch"
        assert asr["representation_id"] == h.rep_identity.role_representation_id(
            "t-1", "asset-9", h.rep_identity.ROLE_AUDIO_ASR_DERIVATIVE
        )
        # The profile facts still describe the decode that happened.
        assert out.data["analysis_profile"]["profile"] == "wav-44100-2ch"

    def test_master_on_is_the_1_0_0_behaviour(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-9", "emit_asr_derivative": True})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))
        assert [p["name"] for p in ctx.s3.published] == ["normalized.wav", "asr-16k-mono.wav"]
        assert out.data["normalized"] is not None

    def test_nothing_to_publish_is_refused_up_front(self, _fake_ffmpeg):
        ctx = _ctx({"asset_id": "asset-9", "emit_analysis_master": False})
        with pytest.raises(ValueError, match="nothing would be published"):
            h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))
        assert _fake_ffmpeg["transcodes"] == []


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_parse_duration(self):
        assert h.parse_duration_seconds(_FFMPEG_STDERR) == 205.43
        assert h.parse_duration_seconds("") is None

    def test_redact_signed_urls(self):
        out = h.redact_signed_urls(f"Error opening input: {_PRESIGNED}")
        assert "X-Amz-Signature" not in out
        assert "<redacted>" in out
        assert h.redact_signed_urls("plain") == "plain"

    def test_profile_name(self):
        assert h._profile_name(44100, 2) == "wav-44100-2ch"
        assert h._profile_name(16000, 1) == "wav-16000-1ch"

    def test_probe_regex(self):
        assert h._AUDIO_STREAM_RE.search(_FFMPEG_STDERR)
        assert not h._AUDIO_STREAM_RE.search(_FFMPEG_STDERR_VIDEO_ONLY)


class TestRepresentationIdsAreIdentityAddressed:
    """Re-running must address the SAME representations, not mint new ones.

    This node minted `f"rep-{uuid.uuid4().hex[:8]}"` for both outputs on every run, which
    is what left 21 `audio_analysis_master` representations and 11 copies of the ASR
    derivative on one 2-minute asset — nothing ever at version 2, because nothing was ever
    recognised as the same thing twice.
    """

    def _run(self, asset_id="a-1", _fake=None):
        ctx = _ctx({"asset_id": asset_id, "emit_asr_derivative": True})
        return h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.flac"}}))

    def test_two_runs_give_the_same_ids(self, _fake_ffmpeg):
        first = self._run()
        second = self._run()

        assert (
            first.data["normalized"]["representation_id"]
            == second.data["normalized"]["representation_id"]
        )
        assert (
            first.data["asr_derivative"]["representation_id"]
            == second.data["asr_derivative"]["representation_id"]
        )

    def test_the_two_outputs_are_different_representations(self, _fake_ffmpeg):
        out = self._run()

        assert (
            out.data["normalized"]["representation_id"]
            != out.data["asr_derivative"]["representation_id"]
        )

    def test_a_different_asset_gets_different_ids(self, _fake_ffmpeg):
        one = self._run(asset_id="a-1")
        two = self._run(asset_id="a-2")

        assert (
            one.data["normalized"]["representation_id"]
            != two.data["normalized"]["representation_id"]
        )

    def test_the_id_names_the_object_key(self, _fake_ffmpeg):
        # The producer forms the key, so the id it publishes and the id in the key are the
        # same value by construction. Producer and registrar minting separately is what
        # left 26 live representations whose key named a different id than the record.
        out = self._run()

        for block in ("normalized", "asr_derivative"):
            rep_id = out.data[block]["representation_id"]
            assert f"/representations/{rep_id}/" in out.data[block]["uri"]


class TestTheContentHashIsReported:
    """The hash is what makes create-vs-version decidable.

    The Asset Service compares an incoming representation's content hash against the stored
    one to tell "same bytes, nothing to do" from "the bytes changed, so this is a new
    version". With no hash both look identical, and a re-run either duplicates the
    representation or silently overwrites it. Measured before this: 1 of 117 component rows
    carried a hash and 0 of 93 representations carried one.
    """

    def _run(self, _fake=None):
        ctx = _ctx({"asset_id": "a-1", "emit_asr_derivative": True})
        return h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.flac"}}))

    def test_both_outputs_carry_a_component_hash(self, _fake_ffmpeg):
        out = self._run()

        for block in ("normalized", "asr_derivative"):
            comp = out.data[block]["components"][0]
            assert comp["contentHash"], f"{block} has no contentHash"
            assert comp["checksumAlgorithm"] == "SHA256"

    def test_the_hash_is_of_the_bytes_actually_written(self, _fake_ffmpeg):
        # The fake ffmpeg writes b"WAVBYTES", so the hash is checkable rather than merely
        # present — a hash of the wrong file would still be a plausible-looking hex string.
        import hashlib

        expected = hashlib.sha256(b"WAVBYTES").hexdigest()
        out = self._run()

        assert out.data["normalized"]["components"][0]["contentHash"] == expected

    def test_technical_carries_the_same_hash(self, _fake_ffmpeg):
        # One spelling across producers: separation-collect already puts a stem's hash on
        # `technical.sha256`, so a reader does not need to know which node wrote the row.
        out = self._run()
        block = out.data["normalized"]

        assert block["technical"]["sha256"] == block["components"][0]["contentHash"]

    def test_each_output_is_hashed_from_its_own_file(self, monkeypatch):
        # The master and the ASR derivative are different renders, so they must hash
        # differently. The shared fake writes identical bytes to every path, which cannot
        # distinguish per-file hashing from one file hashed twice — a plausible copy-paste
        # bug that would make the ASR derivative claim the master's hash and then never
        # appear changed. So this fake writes each file's own name into it.
        import subprocess

        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")

        def _run_distinct(args: list[str]) -> subprocess.CompletedProcess:
            if args[-2] == "-i":
                return subprocess.CompletedProcess(
                    args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR
                )
            with open(args[-1], "wb") as f:
                f.write(args[-1].encode())
            return subprocess.CompletedProcess(
                args=args, returncode=0, stdout="", stderr=_FFMPEG_STDERR
            )

        monkeypatch.setattr(h, "_run_ffmpeg", _run_distinct)
        out = self._run()

        assert (
            out.data["normalized"]["components"][0]["contentHash"]
            != out.data["asr_derivative"]["components"][0]["contentHash"]
        )


class TestTheDurationIsMeasuredFromTheWrittenWav:
    """ffmpeg's banner is the INPUT container's header, and a header can be short.

    A test programme's header said 1960.607 s while every decode ran 2562 s. The node
    reported the banner, and downstream duration checks rejected audio that was there.
    """

    _SHORT_HEADER_BANNER = (
        "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'source.mp4':\n"
        "  Duration: 00:32:40.61, start: 0.000000, bitrate: 1411 kb/s\n"
        "  Stream #0:0: Audio: aac (LC), 44100 Hz, stereo\n"
    )

    def _fake(self, monkeypatch, seconds: float) -> None:
        import wave

        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        banner = self._SHORT_HEADER_BANNER

        def _run(args: list[str]) -> subprocess.CompletedProcess:
            if args[-2] == "-i":
                return subprocess.CompletedProcess(
                    args=args, returncode=1, stdout="", stderr=banner
                )
            rate = int(args[args.index("-ar") + 1])
            channels = int(args[args.index("-ac") + 1])
            with wave.open(args[-1], "wb") as wav:
                wav.setnchannels(channels)
                wav.setsampwidth(2)
                wav.setframerate(rate)
                wav.writeframes(b"\x00\x00" * channels * int(rate * seconds))
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr=banner)

        monkeypatch.setattr(h, "_run_ffmpeg", _run)

    def test_the_measured_length_is_reported_not_the_banner(self, monkeypatch):
        self._fake(monkeypatch, 3.0)
        ctx = _ctx({"asset_id": "a-1", "emit_asr_derivative": True})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mp4"}}))

        assert out.data["normalized"]["technical"]["duration_seconds"] == 3.0
        assert out.data["analysis_profile"]["duration_seconds"] == 3.0
        assert out.data["asr_derivative"]["technical"]["duration_seconds"] == 3.0

    def test_an_unreadable_header_falls_back_to_the_pcm_byte_count(self, tmp_path):
        path = tmp_path / "raw.wav"
        path.write_bytes(b"\x00" * 44 + b"\x00" * (16000 * 1 * 2 * 2))

        assert h.measure_wav_duration_seconds(str(path), sample_rate=16000, channels=1) == 2.0

    def test_a_file_too_short_to_measure_is_none(self, tmp_path):
        path = tmp_path / "tiny.wav"
        path.write_bytes(b"WAVBYTES")

        assert h.measure_wav_duration_seconds(str(path), sample_rate=16000, channels=1) is None


class TestTheKeysAreContentAddressed:
    """Every render's bytes get their own key, so a version record stays resolvable.

    The estate writes a hardcoded `/v1/` segment. That is survivable while nothing versions
    and fatal once something does: this node is identity-addressed, so a re-render targets
    the representation the previous run produced, and on a fixed key it would overwrite the
    bytes the current version's record still describes.
    """

    def _run(self, monkeypatch, payload: bytes):
        import subprocess

        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")

        def _fake(args: list[str]) -> subprocess.CompletedProcess:
            if args[-2] == "-i":
                return subprocess.CompletedProcess(
                    args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR
                )
            with open(args[-1], "wb") as f:
                f.write(payload)
            return subprocess.CompletedProcess(
                args=args, returncode=0, stdout="", stderr=_FFMPEG_STDERR
            )

        monkeypatch.setattr(h, "_run_ffmpeg", _fake)
        ctx = _ctx({"asset_id": "a-1"})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.flac"}}))
        return out, ctx

    def test_the_key_carries_the_content_hash_not_a_fixed_version(self, monkeypatch):
        import hashlib

        out, _ = self._run(monkeypatch, b"WAVBYTES")
        expected = hashlib.sha256(b"WAVBYTES").hexdigest()[:16]

        assert f"/sha256-{expected}/" in out.data["normalized"]["key"]
        assert "/v1/" not in out.data["normalized"]["key"]

    def test_a_changed_render_lands_on_a_different_key(self, monkeypatch):
        # Same asset, same role, so the same representation id — but different bytes must
        # not share an object, or v1's record would describe v2's content.
        first, _ = self._run(monkeypatch, b"WAVBYTES")
        second, _ = self._run(monkeypatch, b"DIFFERENT")

        first_rep = first.data["normalized"]["representation_id"]
        assert first_rep == second.data["normalized"]["representation_id"]
        assert first.data["normalized"]["key"] != second.data["normalized"]["key"]

    def test_an_unchanged_render_lands_on_the_same_key(self, monkeypatch):
        # Content-addressing is what makes the write idempotent: re-running with identical
        # bytes must not accumulate objects.
        first, _ = self._run(monkeypatch, b"WAVBYTES")
        second, _ = self._run(monkeypatch, b"WAVBYTES")

        assert first.data["normalized"]["key"] == second.data["normalized"]["key"]


def _run(**config):
    """Run the node with the fixture source, returning its NodeOutput."""
    ctx = _ctx({"asset_id": "a-1", **config})
    return h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))


class TestResolveMarkInOut:
    """m2cv6's ``resolve_mark_in_out``, decision for decision.

    Pure function, so every branch is asserted directly. The two that would otherwise be
    surprising are the short-asset case (which DISABLES partial rather than failing) and the
    asymmetry between ``mark_out`` — clamped — and ``mark_in`` — refused.
    """

    def test_partial_off_ignores_the_marks_entirely(self):
        assert h.resolve_mark_in_out(False, [10, 40], 300.0) == (False, [0.0, 0.0])

    def test_a_valid_clip_is_returned_unchanged(self):
        assert h.resolve_mark_in_out(True, [30, 90], 300.0) == (True, [30.0, 90.0])

    def test_a_short_asset_disables_partial_rather_than_failing(self):
        """Below 10 s there is not enough audio to diarize a clip of, and doing the whole
        (already short) asset is what the caller wanted anyway."""
        assert h.resolve_mark_in_out(True, [1, 5], 8.0) == (False, [0.0, 0.0])

    def test_the_duration_is_rounded_half_up_as_m2cv6_does(self):
        """floor(d + 0.5): at 10.4 s the asset counts as 10 s and partial is disabled; at
        10.5 s it counts as 11 and a clip is possible."""
        assert h.resolve_mark_in_out(True, [0, 10], 10.4)[0] is False
        assert h.resolve_mark_in_out(True, [0, 11], 10.5)[0] is True

    def test_mark_out_is_clamped_to_the_duration(self):
        used, marks = h.resolve_mark_in_out(True, [30, 9999], 300.0)
        assert used is True
        assert marks == [30.0, 300.0]

    def test_mark_in_past_the_end_is_refused_not_clamped(self):
        """Clamping it would silently process a different region than was asked for."""
        with pytest.raises(NodeContractError, match="at or past"):
            h.resolve_mark_in_out(True, [400, 500], 300.0)

    def test_too_little_audio_after_mark_in_is_refused(self):
        with pytest.raises(NodeContractError, match="remains after"):
            h.resolve_mark_in_out(True, [295, 500], 300.0)

    def test_a_clip_shorter_than_ten_seconds_is_refused(self):
        with pytest.raises(NodeContractError, match="below the"):
            h.resolve_mark_in_out(True, [30, 35], 300.0)

    def test_a_clip_that_becomes_too_short_after_clamping_is_refused(self):
        """The clamp is what makes it short, so the check has to come after it."""
        with pytest.raises(NodeContractError, match="below the"):
            h.resolve_mark_in_out(True, [295, 9999], 300.0)

    def test_an_unknown_duration_is_refused_rather_than_clipped_blind(self):
        """A clip against an unknown length can silently be the whole asset, or empty."""
        with pytest.raises(NodeContractError, match="known source duration"):
            h.resolve_mark_in_out(True, [10, 40], None)

    def test_a_malformed_marks_pair_is_refused(self):
        for bad in ([10], [10, 20, 30], "10-20", None):
            with pytest.raises(NodeContractError):
                h.resolve_mark_in_out(True, bad, 300.0)

    def test_a_negative_start_is_refused(self):
        with pytest.raises(NodeContractError, match="must be >= 0"):
            h.resolve_mark_in_out(True, [-5, 40], 300.0)


class TestPartialClipping:
    """The node end to end with ``usePartial``. The fixture source is 205.43 s."""

    def test_the_clip_reaches_ffmpeg_as_an_input_seek(self, _fake_ffmpeg):
        """`-ss` BEFORE `-i` is an input seek: ffmpeg jumps in the container instead of
        decoding and discarding. On a long asset clipped to its tail that is the difference
        between decoding the clip and decoding everything."""
        _run(usePartial=True, markInOut=[30, 90])

        master = _fake_ffmpeg["transcodes"][0]
        assert "-ss" in master
        assert master.index("-ss") < master.index("-i"), "an output seek decodes everything"
        assert master[master.index("-ss") + 1] == "30.000"

    def test_the_duration_passed_to_ffmpeg_is_the_clip_length(self, _fake_ffmpeg):
        """`-to` after an input seek is measured on the seeked timeline, so it must be the
        clip's LENGTH and not mark_out — passing 90 there would yield 90 s from the 30 s
        mark, i.e. 60 s more audio than was asked for."""
        _run(usePartial=True, markInOut=[30, 90])

        master = _fake_ffmpeg["transcodes"][0]
        assert master[master.index("-to") + 1] == "60.000"

    def test_the_asr_derivative_is_not_clipped_a_second_time(self, _fake_ffmpeg):
        """It is derived from the ALREADY-CLIPPED master. Clipping again would take the
        first 60 s of a 60 s clip's first 30 s — a silent, plausible-looking truncation."""
        _run(usePartial=True, markInOut=[30, 90], emit_asr_derivative=True)

        assert len(_fake_ffmpeg["transcodes"]) == 2
        derivative = _fake_ffmpeg["transcodes"][1]
        assert "-ss" not in derivative
        assert "-to" not in derivative

    def test_the_offset_is_published_so_a_consumer_can_rebase(self, _fake_ffmpeg):
        """m2cv6 does not rebase either: the clip's timeline becomes the pipeline's, so
        this offset is the only way back to asset time."""
        out = _run(usePartial=True, markInOut=[30, 90])

        assert out.data["partial"] == {
            "used": True,
            "mark_in_out": [30.0, 90.0],
            "offset_seconds": 30.0,
        }

    def test_partial_is_reported_even_when_unused(self, _fake_ffmpeg):
        """`[0, 0]` rather than absent, so a reader never distinguishes absent from zero."""
        out = _run()

        assert out.data["partial"] == {
            "used": False,
            "mark_in_out": [0.0, 0.0],
            "offset_seconds": 0.0,
        }

    def test_no_clip_arguments_are_sent_when_partial_is_off(self, _fake_ffmpeg):
        _run()

        master = _fake_ffmpeg["transcodes"][0]
        assert "-ss" not in master
        assert "-to" not in master


# ---------------------------------------------------------------------------
# The image ships THIS version's source
# ---------------------------------------------------------------------------


class TestTheImageShipsThisVersionsSource:
    """A container node's Dockerfile must copy ITS OWN src, and nothing else's.

    Ported from extract-lower-third-frames, where a copied Dockerfile that still
    named the previous version's ``src/`` put the old handler under the new tag —
    silently, because Docker produced one image and ECR put both tags on it.
    """

    def _version_root(self):
        import pathlib

        return pathlib.Path(__file__).resolve().parents[1]

    def test_the_handler_source_copied_is_this_versions(self):
        import json

        manifest = json.loads((self._version_root() / "node-manifest.json").read_text())
        node, version = manifest["node_id"], manifest["version"]
        dockerfile = (self._version_root() / "Dockerfile").read_text()
        expected = f"COPY extensions/nodes/{node}/{version}/src/ ${{LAMBDA_TASK_ROOT}}/"
        assert expected in dockerfile
        assert f"COPY extensions/nodes/{node}/{version}/src/requirements.txt" in dockerfile

    def test_no_other_version_of_this_node_is_referenced(self):
        import json
        import re

        manifest = json.loads((self._version_root() / "node-manifest.json").read_text())
        node, version = manifest["node_id"], manifest["version"]
        dockerfile = (self._version_root() / "Dockerfile").read_text()
        others = {
            f"{m.group(1)}/{m.group(2)}"
            for m in re.finditer(r"extensions/nodes/(audio-normalize[a-z-]*)/(\d+\.\d+\.\d+)/", dockerfile)
        } - {f"{node}/{version}"}
        assert not others, f"Dockerfile references other version(s): {sorted(others)}"


class TestItRunsOnFargate:
    """2.0.0's whole change is the runtime: the manifest, the image and the state settings
    must agree on ECS Fargate, or the image boots the Lambda RIC inside a task (and waits
    forever for an invoke) while the state machine waits for a task token."""

    def _version_root(self):
        import pathlib

        return pathlib.Path(__file__).resolve().parents[1]

    def _manifest(self):
        import json

        return json.loads((self._version_root() / "node-manifest.json").read_text())

    def test_the_manifest_declares_the_fargate_pattern(self):
        assert self._manifest()["execution_pattern"] == "ecs_fargate"

    def test_the_image_runs_the_ecs_runtime_adapter_not_the_lambda_ric(self):
        dockerfile = (self._version_root() / "Dockerfile").read_text()
        assert 'ENTRYPOINT ["python", "-m", "node_middleware.ecs_entrypoint"]' in dockerfile
        assert 'CMD ["handler.handler"]' not in dockerfile
        assert 'ENV PYTHONPATH="${LAMBDA_TASK_ROOT}"' in dockerfile

    def test_the_state_wall_clock_and_heartbeat_are_settings(self):
        params = {p["name"]: p for p in self._manifest()["parameters"]}
        assert params["timeout_seconds"]["default"] == 14400
        assert params["heartbeat_seconds"]["default"] == 600
        assert self._manifest()["compute"]["timeout_seconds"] == 14400

    def test_the_handler_is_byte_identical_to_the_lambda_node(self):
        """The WAV's identity, key and content hash come from the handler, and both
        audio-normalize (Lambda) and this node (Fargate) write the same analysis WAV. A
        handler that drifted between them would re-version every asset's WAV the first time
        the other runtime ran on it."""
        root = self._version_root()
        lambda_line = root.parents[1] / "audio-normalize" / root.name / "src" / "handler.py"
        assert (root / "src" / "handler.py").read_bytes() == lambda_line.read_bytes()


# ---------------------------------------------------------------------------
# 1.1.0: in-line reuse of an existing ASR derivative
# ---------------------------------------------------------------------------


def _existing_asr_rep(asset_id: str = "asset-9", *, derived_from: str = "rep-src-4") -> dict:
    rep_id = h.rep_identity.role_representation_id(
        "t-1", asset_id, h.rep_identity.ROLE_AUDIO_ASR_DERIVATIVE
    )
    return {
        "representationId": rep_id,
        "purposes": ["analysis/speech"],
        "currentVersionId": "ver-2",
        "sizeBytes": 3_200_000,
        "technical": {"profile": "wav-16000-1ch", "durationSeconds": 100.5, "sha256": "sha-asr"},
        "derivedFrom": {"representationId": derived_from},
        "components": [
            {
                "componentId": "c1",
                "contentHash": "sha-asr",
                "locations": [
                    {
                        "provider": "s3",
                        "uri": "s3://derived-bucket/tenant/t-1/assets/asset-9/representations/x/asr-16k-mono.wav",
                    }
                ],
            }
        ],
    }


_ASR_ONLY = {"asset_id": "asset-9", "emit_asr_derivative": True, "emit_analysis_master": False}


class TestInlineReuse:
    def test_an_existing_derivative_is_returned_without_decoding(self, _fake_ffmpeg):
        ctx = _ctx({**_ASR_ONLY, "source_representation_id": "rep-src-4"})
        ctx.assets = _FakeAssets(reps=[_existing_asr_rep()])
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))

        assert _fake_ffmpeg["transcodes"] == [] and _fake_ffmpeg["probes"] == []
        assert ctx.s3.published == []
        assert out.data["reused"] is True
        assert out.data["normalized"] is None
        asr = out.data["asr_derivative"]
        assert asr["uri"].endswith("asr-16k-mono.wav")
        assert asr["representation_id"] == _existing_asr_rep()["representationId"]
        assert asr["technical"]["profile"] == "wav-16000-1ch"
        assert asr["technical"]["duration_seconds"] == 100.5
        assert asr["technical"]["sha256"] == "sha-asr"
        assert asr["components"][0]["contentHash"] == "sha-asr"
        assert out.data["analysis_profile"]["duration_seconds"] == 100.5
        assert out.data["source_representation_id"] == "rep-src-4"

    def test_a_derivative_from_another_source_version_is_not_reused(self, _fake_ffmpeg):
        """The master was re-ingested: the old derivative's lineage names the old source."""
        ctx = _ctx({**_ASR_ONLY, "source_representation_id": "rep-src-5"})
        ctx.assets = _FakeAssets(reps=[_existing_asr_rep(derived_from="rep-src-4")])
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))
        assert out.data["reused"] is False
        assert len(_fake_ffmpeg["transcodes"]) == 2
        assert [p["name"] for p in ctx.s3.published] == ["asr-16k-mono.wav"]

    def test_no_existing_derivative_means_produce(self, _fake_ffmpeg):
        ctx = _ctx(dict(_ASR_ONLY))
        ctx.assets = _FakeAssets(reps=[])
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))
        assert out.data["reused"] is False
        assert ctx.assets.list_calls == ["asset-9"]

    def test_reuse_is_only_attempted_for_asr_only_runs(self, _fake_ffmpeg):
        """A run that publishes the master must produce: the master is not reusable."""
        ctx = _ctx({"asset_id": "asset-9", "emit_asr_derivative": True})
        ctx.assets = _FakeAssets(reps=[_existing_asr_rep()])
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))
        assert ctx.assets.list_calls == []
        assert out.data["reused"] is False

    def test_reuse_can_be_switched_off(self, _fake_ffmpeg):
        ctx = _ctx({**_ASR_ONLY, "reuse_existing_asr": False})
        ctx.assets = _FakeAssets(reps=[_existing_asr_rep()])
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))
        assert ctx.assets.list_calls == []
        assert out.data["reused"] is False

    def test_a_catalog_read_failure_falls_back_to_producing(self, _fake_ffmpeg):
        class _Broken(_FakeAssets):
            def list_representations(self, asset_id):
                raise RuntimeError("503")

        ctx = _ctx(dict(_ASR_ONLY))
        ctx.assets = _Broken()
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))
        assert out.data["reused"] is False
        assert [p["name"] for p in ctx.s3.published] == ["asr-16k-mono.wav"]

    def test_explicit_source_representation_id_is_emitted_and_beats_the_resolver(
        self, _fake_ffmpeg
    ):
        ctx = _ctx({"asset_id": "asset-123", "source_representation_id": "rep-explicit"})
        ctx.assets = _FakeAssets()  # would report rep-src-4
        out = h.handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-123"}))
        assert out.data["source_representation_id"] == "rep-explicit"

    def test_the_reused_id_is_the_one_a_fresh_produce_publishes_under(self, _fake_ffmpeg):
        """Produce, then reuse: same representation id both ways."""
        ctx1 = _ctx(dict(_ASR_ONLY))
        ctx1.assets = _FakeAssets(reps=[])
        produced = h.handler.__wrapped__(
            ctx1, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}})
        )
        ctx2 = _ctx(dict(_ASR_ONLY))
        ctx2.assets = _FakeAssets(reps=[_existing_asr_rep()])
        reused = h.handler.__wrapped__(ctx2, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))
        assert (
            produced.data["asr_derivative"]["representation_id"]
            == reused.data["asr_derivative"]["representation_id"]
        )


# ---------------------------------------------------------------------------
# The declared output IS the emitted output
# ---------------------------------------------------------------------------
#
# Gate G15 resolves shipped references against output_schema; nothing else holds that
# declaration to what the handler returns. Every shape-changing switch runs here.

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    declared_output_paths,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
_DECLARED = declared_output_paths(_MANIFEST)


def _children(root: str) -> list[str]:
    """Declared paths UNDER ``root`` — absent when ``root`` itself is null."""
    return [p for p in _DECLARED if p.startswith(root + ".")]


#: ``skipped`` is the no-audio branch's own field; every run that had audio lacks it.
_HAD_AUDIO = ["skipped"]
#: The no-audio branch predates ``reused``/``partial`` and does not emit them — a 1.1.0
#: inconsistency the handler's "always present" comment does not match. Recorded rather
#: than fixed here: 1.1.0 is released, so the fix is a new version, and no shipped body
#: reads either field.
_NO_AUDIO_LACKS = ["reused", "partial", *_children("partial")]


class TestTheDeclaredOutputIsTheEmittedOutput:
    def test_master_and_asr_derivative(self, _fake_ffmpeg):
        out = _run(emit_asr_derivative=True)
        assert_output_matches_manifest(
            out.data, _MANIFEST, absent_ok=_HAD_AUDIO, label="master + asr"
        )

    def test_master_only(self, _fake_ffmpeg):
        out = _run()
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            absent_ok=[*_HAD_AUDIO, *_children("asr_derivative")],
            label="master only",
        )

    def test_asr_only_reused_from_the_catalog(self, _fake_ffmpeg):
        ctx = _ctx({**_ASR_ONLY, "source_representation_id": "rep-src-4"})
        ctx.assets = _FakeAssets(reps=[_existing_asr_rep()])
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))
        assert out.data["reused"] is True
        assert_output_matches_manifest(
            out.data, _MANIFEST, absent_ok=[*_HAD_AUDIO, *_children("normalized")], label="reused"
        )

    def test_video_only_source_skips(self, monkeypatch):
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        monkeypatch.setattr(
            h,
            "_run_ffmpeg",
            lambda args: subprocess.CompletedProcess(
                args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR_VIDEO_ONLY
            ),
        )
        ctx = _ctx({"asset_id": "a-silent", "emit_asr_derivative": True})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/silent.mp4"}}))
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            absent_ok=[*_NO_AUDIO_LACKS, *_children("normalized"), *_children("asr_derivative")],
            label="skipped",
        )
