"""Unit tests for the red-raw-mezzanine node handler.

REDline is injected via fakes (``_redline_exe`` / ``_redline_lib_dir`` /
``_run_redline`` and the install-state file are monkeypatched) so the tests run
without the binary — which the repo cannot ship anyway (RED's licence). S3 is a
fake client that serves a listing of spanned segments and writes stub bytes on
``download_file``; publishing must go through ``ctx.s3.publish_managed_file``.
"""

from __future__ import annotations

import logging
import os
import subprocess
from types import SimpleNamespace

import handler as h
import pytest
from node_middleware import NodeContext, NodeContractError, NodeInput, NodePermanentError

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

CLIP = "A001_C001_0101AB"
PREFIX = f"cam-a/{CLIP}.RDC/"
BUCKET = "src"

#: Verified REDline 65.0.22 shapes. `--printMeta 0` prints ONLY the CSV header,
#: `--printMeta 2` ONLY the value row, `--printMeta 1` `Key:<TAB>Value` lines; every
#: run is prefixed by bracketed log lines. `Lens`/`Aperture`/`Focal Length` appear
#: TWICE in the header (camera block, then slate block).
_BANNER = (
    "[09-16-23-05-00-38139]<7f72de333a00> Using R3DSDK version R3DAPI 9.1.1 [./]\n"
    "[09-16-23-05-00-38140]<7f72de333a00> Warning: Using REDline default settings. "
    "You need to use --useMeta or --useRMD for actual clip settings.\n\n"
)
_PRINTMETA_HEADER = _BANNER + (
    "Clip Name,ReelID,CamReelID,Camera,Camera Model,Sensor Name,Frame Width,Frame Height,"
    "FPS,Record FPS,Total Frames,Abs TC,Kelvin,Tint,ISO,Shutter (deg),Firmware Version,"
    "File Segments,Lens,Focal Length,Aperture,Lens,Aperture,Focal Length,REDCODE,"
    "Clip Current Image Pipeline\n"
)
_PRINTMETA_VALUES = _BANNER + (
    f"{CLIP},001,A001,A,V-RAPTOR XE 8K VV,V-RAPTOR XE VV,8192,4320,"
    "23.976,47.95,1440,01:02:03:04,5600,0,800,180,1.2.3,"
    "3,Canon CN-E 50mm,50,T2.8,,,,ELQ,"
    "IPP2\n"
)
_PRINTMETA_KV = _BANNER + (
    f"Clip Name:\t{CLIP}\n"
    "Camera Model:\tKOMODO-X 6K S35\n"
    "Frame Width:\t5760\n"
    "Frame Height:\t3240\n"
    "FPS:\t24\n"
    "Record FPS:\t80\n"
    "Total Frames:\t86\n"
    "Luma Curve: Black X:\t0.00000\n"
    "Abs TC:\t15:52:19:12\n"
    "REDCODE:\tLQ\n"
    "Lens:\t\n"
    "Lens:\tSlate lens\n"
)
_EXPORT_LOG = (
    "[..] ProRes Output Filename: /tmp/out/clip.mov, Codec: 1634755432\n"
    "[..] Export Job frame complete. 85 0.988372\n"
    "[..] Export took 120593 ms\n"
    "[..] Export Summary: FPS: 0.71 Decode Factor: -nan (Max: 14)\n"
    "[..] Batch Job Complete: clip Duration: 00:02:00.613\n"
)


class _FakeS3Client:
    """S3 client fake: lists one clip's segments, downloads stub bytes."""

    def __init__(self, keys_and_sizes: dict[str, int]) -> None:
        self.objects = dict(keys_and_sizes)
        self.downloads: list[str] = []

    def head_object(self, Bucket: str, Key: str):  # noqa: N803
        return {"ContentLength": self.objects[Key]}

    def get_paginator(self, name: str):
        assert name == "list_objects_v2"
        objects = self.objects

        class _P:
            def paginate(self, *, Bucket: str, Prefix: str):  # noqa: N803
                contents = [
                    {"Key": k, "Size": v}
                    for k, v in sorted(objects.items())
                    if k.startswith(Prefix)
                ]
                # Two pages, to prove pagination is honoured.
                mid = len(contents) // 2
                yield {"Contents": contents[:mid]}
                yield {"Contents": contents[mid:]}

        return _P()

    def download_file(self, Bucket: str, Key: str, Filename: str) -> None:  # noqa: N803
        self.downloads.append(Key)
        with open(Filename, "wb") as fh:
            fh.write(b"R3D" * 4)


class _FakeS3:
    def __init__(self, client: _FakeS3Client) -> None:
        self.client = client
        self.published: list[dict] = []

    def publish_managed_file(self, *, instance_id, name, path, content_type, destination_uri):
        with open(path, "rb") as f:
            body = f.read()
        self.published.append(
            {
                "instance_id": instance_id,
                "name": name,
                "body": body,
                "content_type": content_type,
                "destination_uri": destination_uri,
            }
        )
        return destination_uri


class _FakeSubject:
    def __init__(self, asset_id: str, uri: str) -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self):
        return SimpleNamespace(component_id="comp-1", role="primary", uri=self._uri)


class _FakeAssets:

    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)
    def __init__(self, uri: str) -> None:
        self._uri = uri
        self.calls: list[tuple[str, list[str]]] = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


ASSET_ID = "a-1"


def _objects(segments: int = 3, *, rmd: bool = True, stray: bool = True) -> dict[str, int]:
    objs = {f"{PREFIX}{CLIP}_{i:03d}.R3D": 4_000 for i in range(1, segments + 1)}
    if rmd:
        objs[f"{PREFIX}{CLIP}.RMD"] = 10
    if stray:
        # Another clip in the same folder must never be mixed in.
        objs[f"{PREFIX}A001_C002_0101AB_001.R3D"] = 999
        objs[f"{PREFIX}{CLIP}_001.R3D.md5"] = 1
    return objs


def _ctx(config: dict, *, client: _FakeS3Client, subject_uri: str | None = None) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="red-raw-mezzanine",
        instance_id="n_red0001",
        version="1.2.0",
        config=config,
        s3=_FakeS3(client),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    uri = subject_uri if subject_uri is not None else f"s3://{BUCKET}/{PREFIX}{CLIP}_001.R3D"
    subject_asset = config.get("asset_id") or ASSET_ID
    ctx.subject = _FakeSubject(subject_asset, uri) if uri else None
    ctx.assets = _FakeAssets(uri or "")
    return ctx


@pytest.fixture
def installed(monkeypatch, tmp_path):
    """Pretend REDline is installed and make ``_run_redline`` a fake encoder."""
    state = tmp_path / "INSTALL_STATE"
    state.write_text("INSTALLED\nlabel=REDline 65.0.22\nr3dsdk=R3DSDK 9.1.1\n")
    monkeypatch.setenv("REDLINE_INSTALL_STATE", str(state))
    monkeypatch.setattr(h, "_redline_exe", lambda: "/fake/REDline")
    monkeypatch.setattr(h, "_redline_lib_dir", lambda: str(tmp_path))
    # No GPU in the test process unless a test says otherwise.
    monkeypatch.setattr(h, "nvidia_gpu_visible", lambda: False)

    calls: list[list[str]] = []

    def _fake_run(args: list[str], *, cwd: str) -> subprocess.CompletedProcess:
        calls.append(args)
        if "--printMeta" in args:
            mode = args[args.index("--printMeta") + 1]
            out = {"0": _PRINTMETA_HEADER, "2": _PRINTMETA_VALUES, "1": _PRINTMETA_KV}[mode]
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=out, stderr="")
        out_dir = args[args.index("--outDir") + 1]
        base = args[args.index("--o") + 1]
        with open(os.path.join(out_dir, f"{base}.mov"), "wb") as f:
            f.write(b"PRORESBYTES")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=_EXPORT_LOG, stderr="")

    monkeypatch.setattr(h, "_run_redline", _fake_run)
    # Disk budget: the fake objects are tiny, but make the check deterministic.
    monkeypatch.setattr(h, "DISK_HEADROOM_BYTES", 0)
    return calls


# ---------------------------------------------------------------------------
# Segment naming + discovery
# ---------------------------------------------------------------------------


class TestSegments:
    def test_parse_spanned_name(self):
        assert h.parse_segment_name("A001_C001_0101AB_007.R3D") == ("A001_C001_0101AB", 7)
        assert h.parse_segment_name("a001_c001_0101ab_001.r3d") == ("a001_c001_0101ab", 1)

    def test_parse_single_file_name(self):
        assert h.parse_segment_name("clip.R3D") == ("clip", None)

    def test_parse_rejects_non_r3d(self):
        with pytest.raises(ValueError):
            h.parse_segment_name("clip.mov")

    def test_discover_orders_segments_and_finds_rmd_only_for_this_clip(self):
        client = _FakeS3Client(_objects(segments=4))
        base, segs, rmd = h.discover_segments(client, BUCKET, f"{PREFIX}{CLIP}_002.R3D")
        assert base == CLIP
        assert [s["index"] for s in segs] == [1, 2, 3, 4]
        assert all(CLIP in s["key"] and "C002" not in s["key"] for s in segs)
        assert rmd == {"key": f"{PREFIX}{CLIP}.RMD", "size": 10}

    def test_discover_single_file_clip_uses_head(self):
        client = _FakeS3Client({"x/clip.R3D": 123})
        base, segs, rmd = h.discover_segments(client, BUCKET, "x/clip.R3D")
        assert (base, rmd) == ("clip", None)
        assert segs == [{"key": "x/clip.R3D", "size": 123, "index": 0}]

    def test_discover_none_raises(self):
        client = _FakeS3Client({f"{PREFIX}other_001.R3D": 1})
        with pytest.raises(h.MissingSourceError):
            h.discover_segments(client, BUCKET, f"{PREFIX}{CLIP}_001.R3D")


# ---------------------------------------------------------------------------
# --printMeta parsing + normalisation
# ---------------------------------------------------------------------------


class TestMetadata:
    def test_header_plus_values_csv_modes(self):
        raw = h.parse_printmeta(_PRINTMETA_VALUES, header_text=_PRINTMETA_HEADER)
        assert raw["Clip Name"] == CLIP
        assert raw["Kelvin"] == "5600"
        assert raw["REDCODE"] == "ELQ"
        assert not any(k.startswith("[") for k in raw)

    def test_duplicate_headers_keep_first_non_empty(self):
        raw = h.parse_printmeta(_PRINTMETA_VALUES, header_text=_PRINTMETA_HEADER)
        # Camera block populated, slate block empty → camera value wins.
        assert raw["Lens"] == "Canon CN-E 50mm"
        assert raw["Aperture"] == "T2.8"
        kv = h.parse_printmeta(_PRINTMETA_KV)
        # Camera block EMPTY, slate block populated → later non-empty fills it.
        assert kv["Lens"] == "Slate lens"

    def test_kv_mode_splits_on_colon_tab_so_keys_may_contain_colons(self):
        raw = h.parse_printmeta(_PRINTMETA_KV)
        assert raw["Camera Model"] == "KOMODO-X 6K S35"
        assert raw["Luma Curve: Black X"] == "0.00000"
        assert raw["Abs TC"] == "15:52:19:12"

    def test_values_only_without_header_falls_back_to_empty(self):
        # A lone value row cannot be paired; the caller then runs mode 1.
        assert h.parse_printmeta(_PRINTMETA_VALUES) == {}

    def test_parse_empty(self):
        assert h.parse_printmeta("") == {}
        assert h.parse_printmeta(_BANNER) == {}

    def test_normalize_maps_real_headers_and_coerces(self):
        camera = h.normalize_red_metadata(
            h.parse_printmeta(_PRINTMETA_VALUES, header_text=_PRINTMETA_HEADER)
        )
        assert camera["clip_name"] == CLIP
        assert camera["reel_id"] == "001" and camera["camera_reel_id"] == "A001"
        assert camera["camera_model"] == "V-RAPTOR XE 8K VV"
        assert camera["sensor"] == "V-RAPTOR XE VV"
        assert (camera["width"], camera["height"]) == (8192, 4320)
        assert camera["frame_rate"] == 23.976  # project rate
        assert camera["record_frame_rate"] == 47.95  # capture rate
        assert camera["frame_count"] == 1440
        assert camera["start_timecode"] == "01:02:03:04"
        assert camera["iso"] == 800 and camera["kelvin"] == 5600 and camera["tint"] == 0
        assert camera["shutter_angle"] == 180
        assert camera["firmware_version"] == "1.2.3"
        assert camera["file_segments"] == 3
        assert camera["lens"] == "Canon CN-E 50mm"
        assert camera["focal_length"] == 50 and camera["aperture"] == "T2.8"
        assert camera["redcode"] == "ELQ"
        assert camera["image_pipeline"] == "IPP2"

    def test_normalize_kv_mode(self):
        camera = h.normalize_red_metadata(h.parse_printmeta(_PRINTMETA_KV))
        assert camera["camera_model"] == "KOMODO-X 6K S35"
        assert (camera["width"], camera["height"]) == (5760, 3240)
        assert camera["frame_rate"] == 24 and camera["record_frame_rate"] == 80
        assert camera["redcode"] == "LQ"

    def test_normalize_parses_resolution_string(self):
        camera = h.normalize_red_metadata({"Resolution": "6144 x 3240"})
        assert (camera["width"], camera["height"]) == (6144, 3240)


class TestOutputDimensions:
    """`--res` alone does not shrink REDline's output; the size must be explicit."""

    def test_half_of_8k(self):
        assert h.output_dimensions(8192, 4320, decode_resolution="half", max_width=0) == (
            4096,
            2160,
        )

    def test_quarter_of_6k(self):
        assert h.output_dimensions(5760, 3240, decode_resolution="quarter", max_width=0) == (
            1440,
            810,
        )

    def test_full_is_source(self):
        assert h.output_dimensions(5760, 3240, decode_resolution="full", max_width=0) == (
            5760,
            3240,
        )

    def test_max_width_caps_and_keeps_aspect(self):
        assert h.output_dimensions(8192, 4320, decode_resolution="full", max_width=3840) == (
            3840,
            2024,  # 3840 * 4320 / 8192 = 2025 → rounded down to even
        )

    def test_max_width_larger_than_scaled_is_ignored(self):
        assert h.output_dimensions(8192, 4320, decode_resolution="quarter", max_width=3840) == (
            2048,
            1080,
        )

    def test_even_dimensions(self):
        w, hgt = h.output_dimensions(4095, 2161, decode_resolution="half", max_width=0)
        assert w % 2 == 0 and hgt % 2 == 0

    def test_unknown_source_size(self):
        assert h.output_dimensions(None, None, decode_resolution="half", max_width=0) is None


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _args(**overrides) -> list[str]:
    kwargs = {
        "first_segment_path": "/w/c.RDC/c_001.R3D",
        "out_dir": "/w/out",
        "out_base": "c",
        "prores_profile": "prores_422_hq",
        "decode_resolution": "half",
        "max_width": 0,
        "color_science": "ipp2",
        "apply_camera_look": True,
        "include_audio": True,
        "decode_threads": 4,
        "rmd_path": None,
    }
    kwargs.update(overrides)
    return h.build_redline_args("/usr/local/bin/REDline", **kwargs)


def _opt(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


class TestGpuPlatform:
    def test_auto_is_cpu_without_a_visible_gpu(self, monkeypatch):
        monkeypatch.setattr(h, "nvidia_gpu_visible", lambda: False)
        assert h.resolve_gpu_platform("auto") == ("none", 0)
        assert h.resolve_gpu_platform(None) == ("none", 0)

    def test_auto_is_cuda_with_a_visible_gpu(self, monkeypatch):
        monkeypatch.setattr(h, "nvidia_gpu_visible", lambda: True)
        assert h.resolve_gpu_platform("auto") == ("cuda", 2)

    def test_explicit_values_pass_through(self, monkeypatch):
        monkeypatch.setattr(h, "nvidia_gpu_visible", lambda: True)
        assert h.resolve_gpu_platform("none") == ("none", 0)
        assert h.resolve_gpu_platform("opencl") == ("opencl", 1)
        assert h.resolve_gpu_platform("CUDA") == ("cuda", 2)

    def test_unknown_is_a_contract_error(self):
        with pytest.raises(NodeContractError):
            h.resolve_gpu_platform("metal")

    def test_visibility_signals(self):
        # NVIDIA container runtime sets the device list…
        assert h.nvidia_gpu_visible(
            environ={"NVIDIA_VISIBLE_DEVICES": "all"}, exists=lambda p: False
        )
        assert h.nvidia_gpu_visible(
            environ={"NVIDIA_VISIBLE_DEVICES": "GPU-abc"}, exists=lambda p: False
        )
        # …or the device node exists…
        assert h.nvidia_gpu_visible(environ={}, exists=lambda p: p == "/dev/nvidia0")
        # …and "none"/"void" mean the runtime was told to expose nothing.
        assert not h.nvidia_gpu_visible(
            environ={"NVIDIA_VISIBLE_DEVICES": "none"}, exists=lambda p: False
        )
        assert not h.nvidia_gpu_visible(environ={}, exists=lambda p: False)


class TestBuildArgs:
    def test_cpu_only_prores_defaults(self):
        args = _args()
        assert _opt(args, "--format") == "201"
        assert _opt(args, "--PRcodec") == "0"  # 422 HQ
        assert _opt(args, "--res") == "2"  # half high
        assert _opt(args, "--gpuPlatform") == "0"  # explicit: REDline defaults to OpenCL
        assert _opt(args, "--colorSciVersion") == "3"  # IPP2
        assert _opt(args, "--decodeThreads") == "4"
        assert "--useMeta" in args
        assert "--useRMD" not in args
        assert "--noAudio" not in args
        assert "--resizeX" not in args  # no output_size / max_width given

    @pytest.mark.parametrize(
        ("profile", "code"),
        [
            ("prores_422_proxy", "3"),
            ("prores_422_lt", "2"),
            ("prores_422", "1"),
            ("prores_422_hq", "0"),
            ("prores_4444", "4"),
            ("prores_4444_xq", "5"),
        ],
    )
    def test_every_profile_maps_to_redline_prcodec(self, profile, code):
        assert _opt(_args(prores_profile=profile), "--PRcodec") == code

    def test_options_are_templatized(self):
        args = _args(
            prores_profile="prores_4444",
            decode_resolution="full",
            max_width=3840,
            color_science="current",
            apply_camera_look=False,
            include_audio=False,
            rmd_path="/w/c.RDC/c.RMD",
            output_size=(3840, 2024),
        )
        assert _opt(args, "--PRcodec") == "4"
        assert _opt(args, "--res") == "1"
        # Both axes, always: --resizeX alone keeps the source height (verified).
        assert _opt(args, "--resizeX") == "3840" and _opt(args, "--resizeY") == "2024"
        assert _opt(args, "--fit") == "1"
        assert _opt(args, "--colorSciVersion") == "0"
        assert "--useMeta" not in args and "--useRMD" not in args
        assert "--noAudio" in args

    def test_gpu_platform_flag_is_passed_through(self):
        assert _opt(_args(gpu_platform=2), "--gpuPlatform") == "2"

    def test_max_width_without_source_size_fits_width_only(self):
        args = _args(max_width=1920, output_size=None)
        assert _opt(args, "--resizeX") == "1920" and "--resizeY" not in args

    def test_rmd_enables_use_rmd(self):
        args = _args(rmd_path="/w/c.RDC/c.RMD")
        assert "--useMeta" in args and _opt(args, "--useRMD") == "1"

    def test_zero_threads_defaults_to_cpu_count(self, monkeypatch):
        monkeypatch.setattr(os, "cpu_count", lambda: 8)
        assert _opt(_args(decode_threads=0), "--decodeThreads") == "8"

    def test_unknown_profile_is_a_contract_error(self):
        with pytest.raises(NodeContractError):
            _args(prores_profile="dnxhr")
        with pytest.raises(NodeContractError):
            _args(decode_resolution="third")
        with pytest.raises(NodeContractError):
            _args(color_science="aces")


# ---------------------------------------------------------------------------
# Disk budget + install state
# ---------------------------------------------------------------------------


class TestGuards:
    def test_disk_budget_raises_permanent(self, tmp_path):
        with pytest.raises(NodePermanentError, match="ephemeral_storage_gb"):
            h.check_disk_budget(str(tmp_path), 10**18)

    def test_disk_budget_ok(self, tmp_path):
        out = h.check_disk_budget(str(tmp_path), 1)
        assert out["required_bytes"] == 1 + h.DISK_HEADROOM_BYTES

    def test_output_estimate_from_metadata_and_fallback(self):
        est = h.estimate_output_bytes(
            10**9,
            prores_profile="prores_422_hq",
            frame_count=24,
            frame_rate=24.0,
            width=1920,
            height=1080,
        )
        # 220 Mbps for 1 s at 1080p, x1.25 safety.
        assert est == int(220e6 / 8 * 1.25)
        assert h.estimate_output_bytes(
            10**9,
            prores_profile="prores_422",
            frame_count=None,
            frame_rate=None,
            width=None,
            height=None,
        ) == int(10**9 * 1.25)

    def test_not_installed_fails_before_any_s3_call(self, monkeypatch, tmp_path):
        state = tmp_path / "INSTALL_STATE"
        state.write_text("NOT_INSTALLED\nstage the installer\n")
        monkeypatch.setenv("REDLINE_INSTALL_STATE", str(state))
        client = _FakeS3Client(_objects())
        ctx = _ctx({}, client=client)
        with pytest.raises(NodePermanentError, match="not installed"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert client.downloads == []

    def test_install_state_parsed(self, monkeypatch, tmp_path):
        state = tmp_path / "s"
        state.write_text("INSTALLED\nlabel=REDline 65.0.22\nr3dsdk=X\n")
        monkeypatch.setenv("REDLINE_INSTALL_STATE", str(state))
        assert h.read_install_state() == {
            "state": "INSTALLED",
            "label": "REDline 65.0.22",
            "r3dsdk": "X",
        }


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


def _run(ctx: NodeContext, data: dict | None = None):
    """Invoke the raw handler (bypassing the middleware's Lambda-event wrapper)."""
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {}))


class TestHandler:
    def test_happy_path_publishes_mezzanine_and_metadata(self, installed):
        client = _FakeS3Client(_objects(segments=3))
        ctx = _ctx({"prores_profile": "prores_422_hq", "decode_resolution": "half"}, client=client)
        out = _run(ctx, {"detail": {"asset_id": ASSET_ID, "tenant_id": "t-1"}})
        data = out.data

        # Every segment + the RMD were staged; the stray clip and .md5 were not.
        assert sorted(client.downloads) == sorted(
            [f"{PREFIX}{CLIP}_00{i}.R3D" for i in (1, 2, 3)] + [f"{PREFIX}{CLIP}.RMD"]
        )
        # Metadata read first (header), then the encode.
        assert "--printMeta" in installed[0]
        encode = installed[-1]
        assert _opt(encode, "--gpuPlatform") == "0"  # no GPU visible in the test process
        assert _opt(encode, "--PRcodec") == "0"
        assert _opt(encode, "--useRMD") == "1"
        # half of 8192x4320, asked for explicitly on both axes
        assert _opt(encode, "--resizeX") == "4096" and _opt(encode, "--resizeY") == "2160"
        assert _opt(encode, "--res") == "2"
        assert encode[encode.index("--i") + 1].endswith(f"{CLIP}.RDC/{CLIP}_001.R3D")

        # Published through the sanctioned path to a tenant-scoped Derived key.
        assert len(ctx.s3.published) == 1
        pub = ctx.s3.published[0]
        assert pub["body"] == b"PRORESBYTES"
        assert pub["content_type"] == "video/quicktime"
        assert pub["destination_uri"].startswith(
            f"s3://derived-bucket/tenant/t-1/assets/{ASSET_ID}/representations/rep-"
        )
        # 1.2.0: the id is the asset's mezzanine role, the segment the bytes' SHA-256.
        import hashlib

        from medialake_node_core import rep_identity

        rep = rep_identity.role_representation_id("t-1", ASSET_ID, "video:mezzanine")
        digest = hashlib.sha256(b"PRORESBYTES").hexdigest()
        assert pub["destination_uri"].endswith(
            f"/representations/{rep}/sha256-{digest[:16]}/mezzanine.mov"
        )
        assert data["mezzanine"]["representation_id"] == rep
        assert data["mezzanine"]["components"][0]["contentHash"] == digest
        assert data["mezzanine"]["technical"]["sha256"] == digest

        # Output contract.
        assert data["asset_id"] == ASSET_ID
        assert data["source_uri"] == pub["destination_uri"]  # downstream reads the mezzanine
        assert data["original_uri"] == f"s3://{BUCKET}/{PREFIX}{CLIP}_001.R3D"
        comp = data["mezzanine"]
        assert comp["origin"] == "managed" and comp["components"][0]["kind"] == "video"
        tech = comp["technical"]
        assert tech["codec"] == "prores_422_hq" and tech["codec_fourcc"] == "apch"
        assert (tech["width"], tech["height"]) == (4096, 2160)  # half of 8192x4320
        assert (tech["source_width"], tech["source_height"]) == (8192, 4320)
        assert tech["frame_rate"] == 23.976 and tech["record_frame_rate"] == 47.95
        assert tech["frame_count"] == 1440
        assert tech["duration_seconds"] == round(1440 / 23.976, 3)
        assert tech["encode_fps"] == 0.71 and tech["encode_seconds"] == 120.6
        assert tech["size_bytes"] == len(b"PRORESBYTES")
        assert tech["source_segment_count"] == 3
        meta = data["red_metadata"]
        assert meta["camera"]["camera_model"] == "V-RAPTOR XE 8K VV"
        assert meta["raw"]["Kelvin"] == "5600"
        assert meta["camera"]["redcode"] == "ELQ"
        assert meta["rmd_key"] == f"{PREFIX}{CLIP}.RMD"
        assert meta["redline"]["label"] == "REDline 65.0.22"
        assert meta["mezzanine"]["prores_profile"] == "prores_422_hq"
        assert meta["mezzanine"]["gpu_platform"] == "none" and tech["gpu_platform"] == "none"

    def test_gpu_host_selects_cuda_automatically(self, installed, monkeypatch):
        """On the Batch GPU tier the NVIDIA runtime exposes the device; auto → CUDA."""
        monkeypatch.setattr(h, "nvidia_gpu_visible", lambda: True)
        client = _FakeS3Client(_objects(segments=1, rmd=False, stray=False))
        out = _run(_ctx({}, client=client))
        assert _opt(installed[-1], "--gpuPlatform") == "2"
        assert out.data["mezzanine"]["technical"]["gpu_platform"] == "cuda"

    def test_forced_cpu_on_a_gpu_host(self, installed, monkeypatch):
        monkeypatch.setattr(h, "nvidia_gpu_visible", lambda: True)
        client = _FakeS3Client(_objects(segments=1, rmd=False, stray=False))
        _run(_ctx({"gpu_platform": "none"}, client=client))
        assert _opt(installed[-1], "--gpuPlatform") == "0"

    def test_max_width_caps_reported_dimensions_and_passes_resize(self, installed):
        client = _FakeS3Client(_objects(segments=1, rmd=False, stray=False))
        ctx = _ctx({"decode_resolution": "full", "max_width": 3840}, client=client)
        out = _run(ctx)
        tech = out.data["mezzanine"]["technical"]
        assert (tech["width"], tech["height"]) == (3840, 2024)
        assert _opt(installed[-1], "--resizeX") == "3840"
        assert _opt(installed[-1], "--resizeY") == "2024"

    def test_no_rmd_and_look_off(self, installed):
        client = _FakeS3Client(_objects(segments=2, rmd=False))
        # String booleans (hand-authored canvas) must not read as True.
        ctx = _ctx({"apply_camera_look": "false", "include_audio": False}, client=client)
        out = _run(ctx)
        enc = installed[-1]
        assert "--useMeta" not in enc and "--useRMD" not in enc and "--noAudio" in enc
        assert out.data["red_metadata"]["rmd_key"] is None
        assert out.data["mezzanine"]["technical"]["has_audio"] is False

    def test_explicit_source_uri_wins(self, installed):
        client = _FakeS3Client(_objects(segments=1, rmd=False, stray=False))
        ctx = _ctx(
            {"source_uri": f"s3://{BUCKET}/{PREFIX}{CLIP}_001.R3D"},
            client=client,
            subject_uri="s3://other/x_001.R3D",
        )
        out = _run(ctx)
        assert out.data["original_uri"] == f"s3://{BUCKET}/{PREFIX}{CLIP}_001.R3D"

    def test_non_r3d_subject_is_a_contract_error(self, installed):
        client = _FakeS3Client({})
        ctx = _ctx({}, client=client, subject_uri="s3://src/a.mov")
        with pytest.raises(NodeContractError, match=r"\.R3D"):
            _run(ctx)
        assert client.downloads == []

    def test_redline_failure_is_permanent_with_tail(self, installed, monkeypatch):
        def _fail(args, *, cwd):
            if "--printMeta" in args:
                mode = args[args.index("--printMeta") + 1]
                out = {"0": _PRINTMETA_HEADER, "2": _PRINTMETA_VALUES, "1": _PRINTMETA_KV}[mode]
                return subprocess.CompletedProcess(args=args, returncode=0, stdout=out, stderr="")
            return subprocess.CompletedProcess(
                args=args, returncode=3, stdout="", stderr="Decode error: bad frame"
            )

        monkeypatch.setattr(h, "_run_redline", _fail)
        client = _FakeS3Client(_objects(segments=1, rmd=False, stray=False))
        with pytest.raises(NodePermanentError, match="bad frame"):
            _run(_ctx({}, client=client))

    def test_disk_budget_blocks_before_staging_remaining_segments(self, installed, monkeypatch):
        monkeypatch.setattr(h, "DISK_HEADROOM_BYTES", 10**18)
        client = _FakeS3Client(_objects(segments=3, rmd=False, stray=False))
        with pytest.raises(NodePermanentError, match="Insufficient ephemeral disk"):
            _run(_ctx({}, client=client))
        # Only the first segment (needed to read metadata) was downloaded.
        assert client.downloads == [f"{PREFIX}{CLIP}_001.R3D"]

    def test_missing_derived_bucket(self, installed):
        client = _FakeS3Client(_objects(segments=1, rmd=False, stray=False))
        ctx = _ctx({}, client=client)
        ctx.derived_bucket = ""
        with pytest.raises(ValueError, match="DERIVED_BUCKET"):
            _run(ctx)


def test_the_output_matches_its_declared_schema(installed):
    """Every declared ``output_schema`` path is present on a real success output, and
    no undeclared top-level key is returned — held here so the manifest and the
    handler cannot drift apart (extensions/nodes/tests guardrail)."""
    import json as _json
    from pathlib import Path as _Path

    from medialake_node_core.output_contract import assert_output_matches_manifest

    manifest = _json.loads((_Path(__file__).parents[1] / "node-manifest.json").read_text())
    client = _FakeS3Client(_objects(segments=2))
    out = _run(_ctx({}, client=client), {"detail": {"asset_id": ASSET_ID, "tenant_id": "t-1"}})
    # One returned dict feeds BOTH data handles (mezzanine, red_metadata), so the
    # whole manifest is the contract: every declared path across the handles must be
    # present, and no top-level key may be undeclared.
    assert_output_matches_manifest(out.data, manifest)
