"""RED RAW mezzanine pipeline node (REDline → Apple ProRes).

Decodes a RED camera original (``.R3D``, REDCODE RAW) with RED's **REDline**
command-line tool and writes an **Apple ProRes QuickTime mezzanine** to the
managed **Derived bucket**. Downstream, the ordinary video graph — MediaConvert
viewing proxy, frame grabs, WebVTT scrub track, ffmpeg audio stem — reads the
mezzanine, because neither MediaConvert nor ffmpeg can decode REDCODE.

**Why a whole clip is staged on local disk, not streamed.** RED records one
clip as an ``.RDC`` folder holding ``<clip>_001.R3D``, ``<clip>_002.R3D``, …
(≈4 GB spans). The R3D SDK opens the FIRST segment and discovers the rest by
name in the same directory, through ordinary file I/O — there is no byte-range
or HTTP reader to hand it, unlike ffmpeg in ``audio-proxy``. So this node lists
the clip's segments next to the subject in S3, checks that they AND the ProRes
output fit the task's ephemeral disk (with headroom), downloads them, and only
then runs REDline. That is why the node runs on the ECS Fargate tier with a
large ``ephemeral_storage_gb`` rather than in Lambda.

**GPU when there is one, CPU otherwise.** REDline's *default* ``--gpuPlatform``
is OpenCL (``1``) and it aborts on a host without a device, so the flag is
always passed explicitly. ``gpu_platform: auto`` (the default) chooses CUDA
(``2``) when the container can see an NVIDIA device — the AWS Batch GPU tier
(node 1.1.0, ``execution_pattern: aws_batch``) exposes ``/dev/nvidia*`` and the
driver libraries through the NVIDIA container runtime — and CPU (``0``) on
Fargate (node 1.0.0). Measured CPU decode is 0.42 fps for 8K half-res on 8
vCPU; RED's CUDA path is an order of magnitude faster, which is what the Batch
tier exists for. The default ``decode_resolution`` is *half* (8K → 4K
mezzanine) in both cases.

**The ProRes spec is configuration**, not code: ``prores_profile``,
``decode_resolution``, ``max_width``, ``color_science``, ``apply_camera_look``,
``include_audio`` and ``decode_threads`` all map 1:1 onto REDline flags (see
the tables below) so a deployment templatizes its own mezzanine.

**RED camera metadata** is read with ``REDline --printMeta`` — mode 0 prints the
CSV header row, mode 2 the value row, mode 1 ``Key:<TAB>Value`` lines (verified
on 65.0.22) — kept in full under ``red_metadata.raw`` and normalised into the
stable ``red_metadata.camera`` keys the RED template embeds on the asset.

**``--res`` does not shrink the output.** Verified: a ``--res 2`` export of a
5760x3240 clip is 5760x3240 (decoded at half, scaled back up), and ``--resizeX``
alone keeps the source height. The mezzanine's size is therefore computed here
(:func:`output_dimensions`) and asked for explicitly on both axes.

**REDline is bring-your-own.** It is not in the repo or the published image:
RED's Software License Agreement licenses the customer to install it into their
own pipeline and forbids redistribution. ``install-redline.sh`` records the
outcome in ``$REDLINE_INSTALL_STATE``; the handler reads it first and raises a
permanent, actionable error when REDline is absent, so a pipeline authored
before the installer was staged fails in seconds, not after staging 100 GB.

Source resolution mirrors ``audio-proxy``: config ``source_uri`` → the run's
resolved SUBJECT (``consumes.accepts: source/original``) → an explicit config
``asset_id`` resolved through the Asset Service. Locations are never read off
the upstream payload.

REDline itself is resolved lazily (:func:`_redline_exe`) and invoked through
:func:`_run_redline`, so unit tests inject fakes and run without the binary.
"""

from __future__ import annotations

import csv
import glob
import hashlib
import io
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

# Add src to path for sibling module imports (parity with other Python nodes).
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside the container image
# (unit tests / local runs). In the built container the middleware is COPYed to
# the task root, so this fallback is a no-op there.
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core import rep_identity  # noqa: E402
from medialake_node_core.locations import derived_location  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = [
    "COLOR_SCIENCE",
    "DECODE_RESOLUTIONS",
    "PRORES_PROFILES",
    "MissingSourceError",
    "RedlineNotInstalledError",
    "build_redline_args",
    "check_disk_budget",
    "nvidia_gpu_visible",
    "resolve_gpu_platform",
    "discover_segments",
    "handler",
    "normalize_red_metadata",
    "output_dimensions",
    "parse_printmeta",
    "parse_segment_name",
    "resolve_source_uri",
]

logger = logging.getLogger(__name__)


class MissingSourceError(ValueError):
    """Raised when no source .R3D URI can be resolved."""


class RedlineNotInstalledError(NodePermanentError):
    """REDline is not present in this image (bring-your-own installer not staged)."""


# ---------------------------------------------------------------------------
# REDline option tables — the configurable ProRes spec
# ---------------------------------------------------------------------------

#: REDline ``--format`` value for Apple ProRes (QuickTime .mov output).
REDLINE_FORMAT_PRORES = 201

#: ``prores_profile`` → (REDline ``--PRcodec``, codec token for the technical block,
#: FourCC, nominal 1080p24 bit rate in Mbps used only for disk-budget estimation).
PRORES_PROFILES: dict[str, tuple[int, str, str, int]] = {
    "prores_422_proxy": (3, "prores_422_proxy", "apco", 45),
    "prores_422_lt": (2, "prores_422_lt", "apcs", 102),
    "prores_422": (1, "prores_422", "apcn", 147),
    "prores_422_hq": (0, "prores_422_hq", "apch", 220),
    "prores_4444": (4, "prores_4444", "ap4h", 330),
    "prores_4444_xq": (5, "prores_4444_xq", "ap4x", 495),
}

#: ``decode_resolution`` → (REDline ``--res``, linear scale factor vs. the sensor).
#: ``--res 2`` is "half high" (the higher-quality half-res demosaic); 3 is the
#: faster "half normal" — quality is the right default for a mezzanine.
DECODE_RESOLUTIONS: dict[str, tuple[int, float]] = {
    "full": (1, 1.0),
    "half": (2, 0.5),
    "quarter": (4, 0.25),
    "eighth": (8, 0.125),
}

#: ``color_science`` → REDline ``--colorSciVersion``.
COLOR_SCIENCE: dict[str, int] = {"current": 0, "flut": 2, "ipp2": 3}

DEFAULT_PRORES_PROFILE = "prores_422_hq"
DEFAULT_DECODE_RESOLUTION = "half"
DEFAULT_COLOR_SCIENCE = "ipp2"

#: ``gpu_platform`` config → REDline ``--gpuPlatform``. ``auto`` resolves at run
#: time via :func:`resolve_gpu_platform`.
GPU_PLATFORMS: dict[str, int] = {"none": 0, "opencl": 1, "cuda": 2}
DEFAULT_GPU_PLATFORM = "auto"

#: What this node reads (also declared in the manifest as ``consumes.accepts``).
SOURCE_ACCEPTS = ("source/original",)

#: ``<clip>_NNN.R3D`` — RED's spanned-segment naming (case-insensitive extension).
_SEGMENT_RE = re.compile(r"^(?P<base>.+?)_(?P<index>\d{3})\.(?P<ext>r3d)$", re.IGNORECASE)
_R3D_EXT_RE = re.compile(r"\.r3d$", re.IGNORECASE)

#: Bytes kept free on the work disk after staging + output estimate.
DISK_HEADROOM_BYTES = 2 * 1024**3
#: Multiplier on the nominal ProRes rate to stay conservative about output size.
OUTPUT_ESTIMATE_SAFETY = 1.25


# ---------------------------------------------------------------------------
# GPU detection
# ---------------------------------------------------------------------------


def nvidia_gpu_visible(*, environ: Any = None, exists: Any = None) -> bool:
    """Whether this container has an NVIDIA GPU exposed to it.

    Two signals, either suffices: the NVIDIA container runtime sets
    ``NVIDIA_VISIBLE_DEVICES`` to the device list (``all`` or GPU ids) when a
    job requests a GPU resource, and it mounts ``/dev/nvidia0``. A value of
    ``none``/``void`` means the runtime was told to expose nothing.
    """
    env = environ if environ is not None else os.environ
    exists = exists or os.path.exists
    visible = str(env.get("NVIDIA_VISIBLE_DEVICES", "")).strip().lower()
    if visible and visible not in ("none", "void"):
        return True
    return bool(exists("/dev/nvidia0"))


def resolve_gpu_platform(configured: str | None) -> tuple[str, int]:
    """Resolve the configured ``gpu_platform`` to ``(name, --gpuPlatform value)``.

    ``auto`` → ``cuda`` when an NVIDIA device is visible, else ``none`` (CPU).
    Explicit values pass through so a deployment can force CPU decode on a GPU
    host (to compare) or OpenCL on a non-NVIDIA one.
    """
    name = str(configured or DEFAULT_GPU_PLATFORM).strip().lower()
    if name == "auto":
        name = "cuda" if nvidia_gpu_visible() else "none"
    if name not in GPU_PLATFORMS:
        raise NodeContractError(
            f"Unknown gpu_platform {configured!r}; expected auto or one of {sorted(GPU_PLATFORMS)}"
        )
    return name, GPU_PLATFORMS[name]


# ---------------------------------------------------------------------------
# REDline process indirection (for testability)
# ---------------------------------------------------------------------------


def _redline_exe() -> str:
    """Path of the REDline binary (``$REDLINE_BIN``, default ``/usr/local/bin/REDline``)."""
    return os.environ.get("REDLINE_BIN") or "/usr/local/bin/REDline"


def _redline_lib_dir() -> str:
    return os.environ.get("REDLINE_LIB_DIR") or "/usr/local/lib"


def _run_redline(args: list[str], *, cwd: str) -> subprocess.CompletedProcess:
    """Run REDline (indirected for testability).

    ``cwd`` is the R3D SDK library directory: the SDK probes the CWD,
    ``/usr/local/lib`` and the binary's own directory for ``REDR3D-x64.so`` and
    ignores ``LD_LIBRARY_PATH`` — running from the lib dir works wherever the
    install prefix ended up.
    """
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env["LD_LIBRARY_PATH"] = cwd + (
        (":" + env["LD_LIBRARY_PATH"]) if env.get("LD_LIBRARY_PATH") else ""
    )
    return subprocess.run(  # noqa: S603 — fixed binary, list args, no shell
        args, cwd=cwd, env=env, capture_output=True, text=True, check=False
    )


def read_install_state() -> dict[str, str]:
    """Parse ``$REDLINE_INSTALL_STATE`` written by ``install-redline.sh``.

    Returns ``{"state": "INSTALLED", "label": ..., "r3dsdk": ...}`` or
    ``{"state": "NOT_INSTALLED", "detail": ...}``. A missing file (local dev run
    with REDline on PATH) is treated as installed if the binary exists.
    """
    path = os.environ.get("REDLINE_INSTALL_STATE") or "/opt/red/INSTALL_STATE"
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        exe = _redline_exe()
        if os.path.isfile(exe) and os.access(exe, os.X_OK):
            return {"state": "INSTALLED", "label": "unknown (no install state file)"}
        return {
            "state": "NOT_INSTALLED",
            "detail": f"no install state at {path} and no binary at {exe}",
        }
    if not lines:
        return {"state": "NOT_INSTALLED", "detail": "empty install state file"}
    out: dict[str, str] = {"state": lines[0].strip()}
    if out["state"] == "INSTALLED":
        for line in lines[1:]:
            k, _, v = line.partition("=")
            if k and v:
                out[k.strip()] = v.strip()
    else:
        out["detail"] = "\n".join(lines[1:]).strip()
    return out


def ensure_redline_installed() -> dict[str, str]:
    """Raise :class:`RedlineNotInstalledError` unless REDline is usable in this image."""
    state = read_install_state()
    if state.get("state") != "INSTALLED":
        raise RedlineNotInstalledError(
            "REDline is not installed in the red-raw-mezzanine image. Media Lake cannot "
            "redistribute REDline (RED Software License Agreement); stage the installer in "
            "S3 and publish its URI at the node's build-assets SSM parameter, then rebuild "
            "the pipeline-node images. " + (state.get("detail") or "")
        )
    return state


# ---------------------------------------------------------------------------
# S3 helpers + source resolution (parity with audio-proxy)
# ---------------------------------------------------------------------------


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        raise ValueError(f"Invalid S3 URI: {s3_uri!r}")
    rest = s3_uri[len("s3://") :]
    if "/" not in rest:
        raise ValueError(f"Invalid S3 URI (no key): {s3_uri!r}")
    idx = rest.index("/")
    bucket, key = rest[:idx], rest[idx + 1 :]
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI (empty bucket or key): {s3_uri!r}")
    return bucket, key


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _subject_asset_id(ctx: NodeContext) -> str | None:
    subject = getattr(ctx, "subject", None)
    resolved = getattr(subject, "asset_id", None)
    if resolved:
        return str(resolved)
    ids = getattr(ctx, "subject_asset_ids", None) or []
    return str(ids[0]) if len(ids) == 1 else None


def resolve_asset_identity(data: dict[str, Any], ctx: NodeContext) -> tuple[str | None, str]:
    """Resolve ``(asset_id, tenant_id)`` from the upstream payload / context."""
    detail = _as_record(data.get("detail"))
    asset_id = (
        detail.get("asset_id")
        or detail.get("assetId")
        or data.get("asset_id")
        or data.get("assetId")
        or _subject_asset_id(ctx)
        or None
    )
    tenant_id = detail.get("tenant_id") or data.get("tenant_id") or ctx.tenant_id or ""
    return asset_id, tenant_id


def resolve_source_uri(
    config: dict[str, Any],
    asset_id: str | None,
    tenant_id: str,
    *,
    ctx: Any = None,
) -> str:
    """Resolve the ``s3://`` URI of one .R3D segment of the clip.

    Priority: explicit config ``source_uri`` → the middleware-resolved subject →
    an explicit config ``asset_id`` resolved through the Asset Service. Never a
    location off the upstream payload (see ``audio-proxy`` for the reasoning).
    """
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured

    subject = getattr(ctx, "subject", None)
    if subject is not None and getattr(subject, "asset_id", None) == asset_id:
        return subject.primary().uri or ""

    accessor = getattr(ctx, "assets", None)
    if accessor is not None and asset_id:
        resolved = accessor.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS))
        uri = resolved.primary().uri
        if uri:
            return uri

    raise MissingSourceError(
        f"Could not resolve the RED original for asset {asset_id!r} (tenant {tenant_id!r}). "
        f"The Asset Service has no {'/'.join(SOURCE_ACCEPTS)} representation for it, and "
        "no explicit 'source_uri' was configured."
    )


#: The mezzanine's role (``rep_identity``): one mezzanine representation per asset; a
#: re-encode (another ProRes profile, a new look) is a new version of it.
MEZZANINE_ROLE = "video:mezzanine"


def _derived_key(
    tenant_id: str, asset_id: str, representation_id: str, filename: str, content_hash: str = ""
) -> str:
    """Tenant-first, identity-addressed Derived key, under the bytes' content hash.

    ``rep_identity.content_segment``: the same bytes always land on the same key and a
    different encode never overwrites an earlier version's object.
    """
    segment = rep_identity.content_segment(content_hash)
    return (
        f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/"
        f"{segment}/{filename}"
    )


def _sha256_of(path: str) -> str:
    """SHA-256 of a file, streamed: a ProRes mezzanine is gigabytes."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Clip discovery (spanned segments + RMD sidecar)
# ---------------------------------------------------------------------------


def parse_segment_name(filename: str) -> tuple[str, int | None]:
    """Split ``A001_C001_0101AB_001.R3D`` into ``("A001_C001_0101AB", 1)``.

    A name without the ``_NNN`` span index (some transcoders emit single-file
    clips) returns ``(stem, None)``.
    """
    m = _SEGMENT_RE.match(filename)
    if m:
        return m.group("base"), int(m.group("index"))
    if _R3D_EXT_RE.search(filename):
        return _R3D_EXT_RE.sub("", filename), None
    raise ValueError(f"Not an .R3D file name: {filename!r}")


def discover_segments(
    s3_client: Any, bucket: str, key: str
) -> tuple[str, list[dict[str, Any]], dict[str, Any] | None]:
    """List the clip's ``.R3D`` segments (and optional ``.RMD``) next to ``key``.

    Returns ``(clip_base, segments, rmd)`` where ``segments`` is ordered by span
    index and each entry is ``{"key", "size", "index"}``; ``rmd`` is the
    ``<clip>.RMD`` look sidecar when present. The listing is scoped to the
    directory prefix of ``key`` and filtered to ``<clip>_NNN.R3D`` — two clips
    in one folder never mix.
    """
    prefix, _, filename = key.rpartition("/")
    prefix = prefix + "/" if prefix else ""
    clip_base, index = parse_segment_name(filename)

    if index is None:
        head = s3_client.head_object(Bucket=bucket, Key=key)
        return clip_base, [{"key": key, "size": int(head["ContentLength"]), "index": 0}], None

    seg_re = re.compile(rf"^{re.escape(clip_base)}_(\d{{3}})\.r3d$", re.IGNORECASE)
    rmd_name = f"{clip_base}.rmd".lower()
    segments: list[dict[str, Any]] = []
    rmd: dict[str, Any] | None = None
    paginator = s3_client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}{clip_base}"):
        for obj in page.get("Contents", []) or []:
            name = obj["Key"].rsplit("/", 1)[-1]
            m = seg_re.match(name)
            if m:
                segments.append(
                    {"key": obj["Key"], "size": int(obj["Size"]), "index": int(m.group(1))}
                )
            elif name.lower() == rmd_name:
                rmd = {"key": obj["Key"], "size": int(obj["Size"])}
    if not segments:
        raise MissingSourceError(
            f"No .R3D segments found for clip {clip_base!r} under s3://{bucket}/{prefix}"
        )
    segments.sort(key=lambda s: s["index"])
    return clip_base, segments, rmd


# ---------------------------------------------------------------------------
# Disk budget
# ---------------------------------------------------------------------------


def estimate_output_bytes(
    source_bytes: int,
    *,
    prores_profile: str,
    frame_count: int | None,
    frame_rate: float | None,
    width: int | None,
    height: int | None,
) -> int:
    """Conservative ProRes output size estimate for the disk budget.

    Uses the profile's nominal 1080p rate scaled by pixel count and duration
    when metadata gave us frames/fps/dimensions; otherwise assumes the output
    is as large as the source (REDCODE at typical ratios is smaller than 422 HQ
    at the same resolution, so this is pessimistic, which is what we want).
    """
    _, _, _, mbps_1080p = PRORES_PROFILES[prores_profile]
    if frame_count and frame_rate and width and height:
        seconds = frame_count / frame_rate
        pixel_scale = (width * height) / (1920 * 1080)
        return int(mbps_1080p * 1e6 / 8 * pixel_scale * seconds * OUTPUT_ESTIMATE_SAFETY)
    return int(source_bytes * OUTPUT_ESTIMATE_SAFETY)


def check_disk_budget(workdir: str, needed_bytes: int) -> dict[str, int]:
    """Raise a permanent error unless ``needed_bytes`` + headroom fit on ``workdir``'s disk."""
    usage = shutil.disk_usage(workdir)
    required = needed_bytes + DISK_HEADROOM_BYTES
    if usage.free < required:
        raise NodePermanentError(
            f"Insufficient ephemeral disk for this clip: need ~{required / 1024**3:.1f} GiB "
            f"(segments + estimated ProRes output + headroom) but only "
            f"{usage.free / 1024**3:.1f} GiB is free. Raise the node's ephemeral_storage_gb "
            "(Fargate allows up to 200 GiB), choose a smaller ProRes profile / decode "
            "resolution, or split the clip."
        )
    return {"free_bytes": usage.free, "required_bytes": required}


# ---------------------------------------------------------------------------
# REDline metadata (--printMeta)
# ---------------------------------------------------------------------------


def _meta_lines(text: str) -> list[str]:
    """REDline output minus its bracketed log lines (timestamps, SDK banner, warnings)."""
    return [
        ln
        for ln in (text or "").splitlines()
        if ln.strip() and not ln.lstrip().startswith("[") and "Using R3DSDK" not in ln
    ]


def _zip_first_non_empty(header: list[str], values: list[str]) -> dict[str, str]:
    """Zip header/value rows, keeping the FIRST non-empty value for a repeated header.

    REDline's CSV header repeats ``Lens``, ``Aperture`` and ``Focal Length`` (the
    camera-reported block and the slate block); the camera-reported one comes
    first and is the one worth keeping.
    """
    out: dict[str, str] = {}
    for h, v in zip(header, values, strict=False):
        key = h.strip()
        if not key:
            continue
        if key not in out or (not out[key] and v.strip()):
            out[key] = v.strip()
    return out


def parse_printmeta(text: str, header_text: str | None = None) -> dict[str, str]:
    """Parse ``REDline --printMeta`` output into ``{header: value}``.

    Verified against REDline 65.0.22: ``--printMeta 0`` prints ONLY the CSV header
    row, ``--printMeta 2`` prints ONLY the CSV value row, and ``--printMeta 1``
    prints one ``Key:<TAB>Value`` line per field (keys themselves contain colons,
    e.g. ``Luma Curve: Black X:``, so the split is on the colon-tab pair, not the
    first colon). Pass the mode-0 text as ``header_text`` with the mode-2 text as
    ``text`` to get the CSV pairing; a mode-1 text parses on its own. Bracketed
    log lines are dropped.
    """
    lines = _meta_lines(text)
    if not lines:
        return {}

    header_lines = _meta_lines(header_text or "")
    if header_lines:
        header = next(csv.reader(io.StringIO(header_lines[0])))
        values = next(csv.reader(io.StringIO(lines[0])))
        if len(header) > 1 and len(values) > 1:
            return _zip_first_non_empty(header, values)

    kv: dict[str, str] = {}
    for ln in lines:
        key, sep, value = ln.partition(":\t")
        if not sep and "," not in ln:
            # Tolerate "Key: Value" without the tab, but never split a CSV row
            # (a value row's timecode "15:52:19:12" contains colons).
            key, sep, value = ln.partition(":")
        if sep and key.strip() and not key.strip()[0].isdigit():
            key, value = key.strip(), value.strip()
            if key not in kv or (not kv[key] and value):
                kv[key] = value
    if kv:
        return kv

    # A header row followed by a value row in one text (both modes concatenated).
    csv_rows = [ln for ln in lines if "," in ln]
    if len(csv_rows) >= 2:
        header, values = (next(csv.reader(io.StringIO(r))) for r in csv_rows[:2])
        if len(header) > 1 and len(values) > 1:
            return _zip_first_non_empty(header, values)
    return {}


def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


#: Normalised REDline header → stable snake_case key. Matched on the header with
#: all non-alphanumerics removed, so "Frame Width", "FrameWidth" and "frame_width"
#: all land on ``width``. The header set is REDline 65.0.22's actual ``--printMeta``
#: vocabulary (verified against KOMODO-X 6K and V-RAPTOR XE 8K clips); anything
#: unmatched stays in ``raw`` only.
_META_ALIASES: dict[str, str] = {
    # Identity
    "clipname": "clip_name",
    "filename": "file_name",
    "originalfilename": "original_file_name",
    "reelid": "reel_id",
    "altreelid": "alt_reel_id",
    "camreelid": "camera_reel_id",
    "reel": "reel",
    "clip": "clip",
    "uuid": "clip_uuid",
    "date": "record_date",
    "timestamp": "record_time",
    "filesegments": "file_segments",
    # Camera
    "camera": "camera_id",
    "cameramodel": "camera_model",
    "cameramodelid": "camera_model_id",
    "camerapin": "camera_pin",
    "cameraposition": "camera_position",
    "mediaserialnumber": "media_serial_number",
    "firmwareversion": "firmware_version",
    "firmwarerevision": "firmware_revision",
    "sensorname": "sensor",
    "sensorid": "sensor_id",
    "sensorolpfname": "olpf",
    "sensorsensitivityname": "sensor_sensitivity",
    "cameraaudiochannels": "audio_channels",
    "droppedframecount": "dropped_frames",
    # Picture
    "framewidth": "width",
    "frameheight": "height",
    "fps": "frame_rate",
    "recordfps": "record_frame_rate",
    "totalframes": "frame_count",
    "abstc": "start_timecode",
    "edgetc": "start_edgecode",
    "endabstc": "end_timecode",
    "endedgetc": "end_edgecode",
    "aspectratio": "aspect_ratio",
    "pixelaspectratio": "pixel_aspect_ratio",
    "frameguidename": "frame_guide",
    "redcode": "redcode",
    "hdrmode": "hdr_mode",
    "hdrstopsover": "hdr_stops_over",
    "stereosetup": "stereo_setup",
    "rotation": "rotation",
    "fliphorizontal": "flip_horizontal",
    "flipvertical": "flip_vertical",
    # Exposure / colour
    "iso": "iso",
    "kelvin": "kelvin",
    "tint": "tint",
    "exposure": "exposure",
    "saturation": "saturation",
    "contrast": "contrast",
    "brightness": "brightness",
    "shutterms": "shutter_ms",
    "shutter1sec": "shutter_speed",
    "shutterdeg": "shutter_angle",
    "colorspace": "color_space",
    "gammaspace": "gamma_space",
    "lookname": "look_name",
    "clipcurrentimagepipeline": "image_pipeline",
    "cliporiginalimagepipeline": "original_image_pipeline",
    "rolloff": "roll_off",
    "outputtonemap": "output_tone_map",
    "3dlut": "lut_3d",
    "camera3dlut": "camera_lut_3d",
    # Lens
    "lens": "lens",
    "lensname": "lens_name",
    "lensbrand": "lens_brand",
    "lensmount": "lens_mount",
    "lensserialnumber": "lens_serial",
    "lensowner": "lens_owner",
    "aperture": "aperture",
    "focallength": "focal_length",
    "focusdistance": "focus_distance",
    "focaldistance": "focus_distance",
    "ndstops": "nd_stops",
    "filter": "filter",
    # Slate / production
    "project": "project",
    "productionname": "production",
    "scene": "scene",
    "shot": "shot",
    "take": "take",
    "unit": "unit",
    "location": "location",
    "directorofphotography": "director_of_photography",
    "director": "director",
    "cameraoperator": "camera_operator",
    "owner": "owner",
    "copyright": "copyright",
    "circle": "circled",
    "notes": "notes",
    "scriptnotes": "script_notes",
    "cameranotes": "camera_notes",
    "scenedescription": "scene_description",
    "clipin": "clip_in",
    "clipout": "clip_out",
    "wavfilename": "wav_filename",
    "audiotimecode": "audio_timecode",
}


def normalize_red_metadata(raw: dict[str, str]) -> dict[str, Any]:
    """Project REDline's header names onto stable snake_case ``camera`` keys.

    Numeric-looking values are coerced (int, then float); everything else stays a
    string. Unrecognised headers are left in ``raw`` only.
    """
    camera: dict[str, Any] = {}
    for key, value in raw.items():
        alias = _META_ALIASES.get(_norm(key))
        if not alias or alias in camera or value == "":
            continue
        camera[alias] = _coerce(value)
    if "width" not in camera or "height" not in camera:
        res = str(camera.get("resolution") or raw.get("Resolution") or "")
        m = re.search(r"(\d{3,5})\s*[x×]\s*(\d{3,5})", res)
        if m:
            camera.setdefault("width", int(m.group(1)))
            camera.setdefault("height", int(m.group(2)))
    return camera


def _coerce(value: str) -> Any:
    v = value.strip()
    digits = v.lstrip("+-")
    if re.fullmatch(r"[-+]?\d+", v) and not (len(digits) > 1 and digits[0] == "0"):
        # Zero-padded identifiers ("001" reel, "0523" clip) stay strings.
        try:
            return int(v)
        except ValueError:
            return v
    if re.fullmatch(r"[-+]?\d*\.\d+(?:[eE][-+]?\d+)?", v) or re.fullmatch(r"[-+]?\d+\.\d*", v):
        try:
            return float(v)
        except ValueError:
            return v
    return v


def read_red_metadata(first_segment_path: str) -> tuple[dict[str, str], dict[str, Any]]:
    """Read the clip header with REDline and return ``(raw, camera)``.

    ``--printMeta 0`` is the CSV header row and ``--printMeta 2`` the CSV value
    row (each on its own — verified against 65.0.22), so both are run and zipped;
    ``--printMeta 1`` (``Key:<TAB>Value`` lines) is the fallback. Each read is a
    header-only pass and takes a second or two; a failure yields empty dicts
    rather than failing the transcode.
    """
    exe, lib = _redline_exe(), _redline_lib_dir()
    header = _run_redline([exe, "--i", first_segment_path, "--printMeta", "0"], cwd=lib)
    values = _run_redline([exe, "--i", first_segment_path, "--printMeta", "2"], cwd=lib)
    raw = parse_printmeta(
        (values.stdout or "") + "\n" + (values.stderr or ""),
        header_text=(header.stdout or "") + "\n" + (header.stderr or ""),
    )
    if not raw:
        kv = _run_redline([exe, "--i", first_segment_path, "--printMeta", "1"], cwd=lib)
        raw = parse_printmeta((kv.stdout or "") + "\n" + (kv.stderr or ""))
    return raw, normalize_red_metadata(raw)


# ---------------------------------------------------------------------------
# REDline encode
# ---------------------------------------------------------------------------


def output_dimensions(
    src_width: int | None,
    src_height: int | None,
    *,
    decode_resolution: str,
    max_width: int,
) -> tuple[int, int] | None:
    """The mezzanine's frame size: source × decode scale, then capped at ``max_width``.

    REDline's ``--res`` alone does NOT shrink the output — verified on 65.0.22, a
    ``--res 2`` export of a 5760x3240 clip came out 5760x3240 (decoded at half,
    scaled back up). And ``--resizeX`` alone keeps the source HEIGHT
    (``--resizeX 2880`` → 2880x3240). So the size has to be asked for on BOTH
    axes, and the height is derived here from the source aspect. Dimensions are
    rounded to even numbers (4:2:2 chroma). ``None`` when the header gave no size:
    REDline then exports at source size.
    """
    if not src_width or not src_height:
        return None
    scale = DECODE_RESOLUTIONS.get(
        decode_resolution, DECODE_RESOLUTIONS[DEFAULT_DECODE_RESOLUTION]
    )[1]
    width = int(src_width * scale)
    if max_width and width > int(max_width):
        width = int(max_width)
    width = max(2, width - (width % 2))
    height = int(round(width * src_height / src_width))
    height = max(2, height - (height % 2))
    return width, height


def build_redline_args(
    exe: str,
    *,
    first_segment_path: str,
    out_dir: str,
    out_base: str,
    prores_profile: str,
    decode_resolution: str,
    max_width: int,
    color_science: str,
    apply_camera_look: bool,
    include_audio: bool,
    decode_threads: int,
    rmd_path: str | None,
    output_size: tuple[int, int] | None = None,
    gpu_platform: int = 0,
) -> list[str]:
    """Translate the node's configuration into a REDline command line.

    ``--gpuPlatform`` is always passed explicitly: REDline defaults to OpenCL
    and aborts on a host without a device. ``0`` on Fargate (CPU), ``2`` (CUDA)
    on the Batch GPU tier — see :func:`resolve_gpu_platform`. ``output_size``
    is what :func:`output_dimensions` computed; without it REDline exports at
    the SOURCE size regardless of ``--res`` (see that function).
    """
    if prores_profile not in PRORES_PROFILES:
        raise NodeContractError(
            f"Unknown prores_profile {prores_profile!r}; expected one of {sorted(PRORES_PROFILES)}"
        )
    if decode_resolution not in DECODE_RESOLUTIONS:
        raise NodeContractError(
            f"Unknown decode_resolution {decode_resolution!r}; expected one of {sorted(DECODE_RESOLUTIONS)}"
        )
    if color_science not in COLOR_SCIENCE:
        raise NodeContractError(
            f"Unknown color_science {color_science!r}; expected one of {sorted(COLOR_SCIENCE)}"
        )
    pr_codec = PRORES_PROFILES[prores_profile][0]
    res = DECODE_RESOLUTIONS[decode_resolution][0]

    args = [
        exe,
        "--i",
        first_segment_path,
        "--format",
        str(REDLINE_FORMAT_PRORES),
        "--PRcodec",
        str(pr_codec),
        "--res",
        str(res),
        "--gpuPlatform",
        str(int(gpu_platform)),
        "--outDir",
        out_dir,
        "--o",
        out_base,
        "--colorSciVersion",
        str(COLOR_SCIENCE[color_science]),
        "--errorsOnly",
    ]
    if output_size:
        args += ["--resizeX", str(output_size[0]), "--resizeY", str(output_size[1]), "--fit", "1"]
    elif max_width and int(max_width) > 0:
        # No source dimensions to derive a height from: fit the width only.
        args += ["--resizeX", str(int(max_width)), "--fit", "1"]
    if apply_camera_look:
        # Clip look metadata as defaults; the RMD sidecar (when it exists and
        # was staged next to the segments) takes priority via --useRMD.
        args += ["--useMeta"]
        if rmd_path:
            args += ["--useRMD", "1"]
    if not include_audio:
        args += ["--noAudio"]
    if decode_threads and int(decode_threads) > 0:
        args += ["--decodeThreads", str(int(decode_threads))]
    else:
        cpus = os.cpu_count() or 2
        args += ["--decodeThreads", str(max(1, cpus))]
    return args


_ENCODE_FPS_RE = re.compile(r"Export Summary: FPS: ([0-9.]+)")
_ENCODE_MS_RE = re.compile(r"Export took (\d+) ms")


def _encode(args: list[str], out_dir: str) -> tuple[str, dict[str, Any]]:
    """Run REDline; return the single ``.mov`` it produced (``<outDir>/<o>.mov``) + stats.

    Verified on 65.0.22: the file is exactly ``<outDir>/<--o>.mov``, the exit code
    is 0 on success, and the log ends with ``Export took N ms`` and
    ``Export Summary: FPS: x.xx`` — kept as ``encode_fps`` / ``encode_seconds`` in
    the technical block so a deployment can see what CPU decode actually costs.
    """
    result = _run_redline(args, cwd=_redline_lib_dir())
    log_text = (result.stdout or "") + "\n" + (result.stderr or "")
    movs = sorted(glob.glob(os.path.join(out_dir, "*.mov")))
    if result.returncode != 0 or not movs:
        raise NodePermanentError(
            f"REDline exited {result.returncode} without producing a ProRes .mov "
            f"({len(movs)} .mov files in outDir). Output tail: {log_text[-3000:].strip()}"
        )
    if len(movs) > 1:
        raise NodePermanentError(
            f"REDline produced {len(movs)} .mov files; expected exactly one: {movs}"
        )
    stats: dict[str, Any] = {}
    m = _ENCODE_FPS_RE.search(log_text)
    if m:
        stats["encode_fps"] = float(m.group(1))
    m = _ENCODE_MS_RE.search(log_text)
    if m:
        stats["encode_seconds"] = round(int(m.group(1)) / 1000.0, 1)
    return movs[0], stats


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _bool(value: Any, default: bool) -> bool:
    """Config booleans arrive typed from template variables, but a hand-authored
    canvas may send "false"/"0"; ``bool("false")`` would be True."""
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off")
    return bool(value)


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Stage the RED clip, encode a ProRes mezzanine with REDline, publish it.

    Returns:
        NodeOutput whose ``data`` carries ``mezzanine`` (a managed component for
        representation-register), ``red_metadata`` (for update-asset-metadata),
        ``source_uri`` (the MEZZANINE, so a downstream mediaconvert-submit in
        upstream mode reads it), ``original_uri`` and the staged ``segments``.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    # Fail in milliseconds, not after staging 100 GB, when REDline is absent.
    install = ensure_redline_installed()

    asset_id_cfg = config.get("asset_id")
    resolved_asset_id, tenant_id = resolve_asset_identity(data, ctx)
    asset_id = (asset_id_cfg or "").strip() or resolved_asset_id
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError("Missing or unresolved asset_id; provide config.asset_id or a subject.")

    source_uri = resolve_source_uri(config, asset_id, tenant_id, ctx=ctx)
    src_bucket, src_key = _parse_s3_uri(source_uri)
    if not _R3D_EXT_RE.search(src_key):
        raise NodeContractError(
            f"red-raw-mezzanine expects a .R3D original; the subject is {source_uri}. "
            "Route non-RED video through the default video pipeline."
        )

    prores_profile = str(config.get("prores_profile") or DEFAULT_PRORES_PROFILE)
    decode_resolution = str(config.get("decode_resolution") or DEFAULT_DECODE_RESOLUTION)
    color_science = str(config.get("color_science") or DEFAULT_COLOR_SCIENCE)
    max_width = _int_or_none(config.get("max_width")) or 0
    apply_camera_look = _bool(config.get("apply_camera_look"), True)
    include_audio = _bool(config.get("include_audio"), True)
    decode_threads = _int_or_none(config.get("decode_threads")) or 0
    gpu_name, gpu_platform = resolve_gpu_platform(config.get("gpu_platform"))

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

    s3 = ctx.s3.client
    clip_base, segments, rmd = discover_segments(s3, src_bucket, src_key)
    source_bytes = sum(int(s["size"]) for s in segments)

    log.info(
        "red-raw-mezzanine: staging clip",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "clip": clip_base,
            "segment_count": len(segments),
            "source_bytes": source_bytes,
            "has_rmd": rmd is not None,
            "prores_profile": prores_profile,
            "decode_resolution": decode_resolution,
            "gpu_platform": gpu_name,
            "redline": install.get("label"),
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 1.2.0: one mezzanine representation per asset (1.1.x minted rep-<uuid4> per run,
    # so every re-run added another), stored under the encode's content hash.
    mezz_rep = rep_identity.role_representation_id(tenant_id, asset_id, MEZZANINE_ROLE)

    with tempfile.TemporaryDirectory(
        prefix="red-raw-", dir=os.environ.get("REDLINE_WORKDIR") or None
    ) as workdir:
        clip_dir = os.path.join(workdir, f"{clip_base}.RDC")
        out_dir = os.path.join(workdir, "out")
        os.makedirs(clip_dir)
        os.makedirs(out_dir)

        # 1. Budget the disk BEFORE downloading anything: the whole clip plus
        #    the ProRes output must fit with headroom, else fail with the fix.
        first_path = os.path.join(clip_dir, segments[0]["key"].rsplit("/", 1)[-1])
        s3.download_file(src_bucket, segments[0]["key"], first_path)
        raw_meta, camera = read_red_metadata(first_path)
        src_w, src_h = _int_or_none(camera.get("width")), _int_or_none(camera.get("height"))
        size = output_dimensions(
            src_w, src_h, decode_resolution=decode_resolution, max_width=max_width
        )
        out_w, out_h = size if size else (None, None)
        estimate = estimate_output_bytes(
            source_bytes,
            prores_profile=prores_profile,
            frame_count=_int_or_none(camera.get("frame_count")),
            frame_rate=_float_or_none(camera.get("frame_rate")),
            width=out_w,
            height=out_h,
        )
        budget = check_disk_budget(workdir, (source_bytes - int(segments[0]["size"])) + estimate)

        # 2. Stage the remaining segments (+ RMD look sidecar) beside the first.
        for seg in segments[1:]:
            s3.download_file(
                src_bucket, seg["key"], os.path.join(clip_dir, seg["key"].rsplit("/", 1)[-1])
            )
        rmd_path = None
        if rmd is not None and apply_camera_look:
            rmd_path = os.path.join(clip_dir, rmd["key"].rsplit("/", 1)[-1])
            s3.download_file(src_bucket, rmd["key"], rmd_path)

        # 3. Encode.
        args = build_redline_args(
            _redline_exe(),
            first_segment_path=first_path,
            out_dir=out_dir,
            out_base=clip_base,
            prores_profile=prores_profile,
            decode_resolution=decode_resolution,
            max_width=max_width,
            color_science=color_science,
            apply_camera_look=apply_camera_look,
            include_audio=include_audio,
            decode_threads=decode_threads,
            rmd_path=rmd_path,
            output_size=size,
            gpu_platform=gpu_platform,
        )
        log.info(
            "red-raw-mezzanine: REDline encode",
            extra={"asset_id": asset_id, "redline_args": args[1:], "disk": budget},
        )
        mov_path, encode_stats = _encode(args, out_dir)
        mezz_size = os.path.getsize(mov_path)
        content_hash = _sha256_of(mov_path)
        mezz_key = _derived_key(tenant_id, asset_id, mezz_rep, "mezzanine.mov", content_hash)

        # 4. Publish: stage in the step folder, then server-side copy to Derived.
        mezz_uri = ctx.s3.publish_managed_file(
            instance_id=ctx.instance_id,
            name="mezzanine.mov",
            path=mov_path,
            content_type="video/quicktime",
            destination_uri=f"s3://{derived_bucket}/{mezz_key}",
        )

    _, codec, fourcc, _ = PRORES_PROFILES[prores_profile]
    # `FPS` is the clip's PROJECT (playback) rate, which is the mezzanine's
    # timeline; `Record FPS` is the sensor capture rate (80 fps on a 24 fps
    # project for a slow-motion take). Duration follows the project rate.
    frame_rate = _float_or_none(camera.get("frame_rate"))
    record_frame_rate = _float_or_none(camera.get("record_frame_rate"))
    frame_count = _int_or_none(camera.get("frame_count"))
    technical: dict[str, Any] = {
        **encode_stats,
        "mediaType": "video",
        "format": "mov",
        "container": "quicktime",
        "codec": codec,
        "codec_fourcc": fourcc,
        "prores_profile": prores_profile,
        "decode_resolution": decode_resolution,
        "color_science": color_science,
        "camera_look_applied": apply_camera_look,
        "gpu_platform": gpu_name,
        "has_audio": include_audio,
        "size_bytes": mezz_size,
        "sha256": content_hash,
        "source_bytes": source_bytes,
        "source_segment_count": len(segments),
    }
    if out_w and out_h:
        technical["width"], technical["height"] = out_w, out_h
    if frame_rate:
        technical["frame_rate"] = frame_rate
    if record_frame_rate:
        technical["record_frame_rate"] = record_frame_rate
    if src_w and src_h:
        technical["source_width"], technical["source_height"] = src_w, src_h
    if frame_count:
        technical["frame_count"] = frame_count
        if frame_rate:
            technical["duration_seconds"] = round(frame_count / frame_rate, 3)

    mezzanine_component = {
        "uri": mezz_uri,
        "bucket": derived_bucket,
        "key": mezz_key,
        "origin": "managed",
        # Pass to representation-register's outputRepresentationId: the record and the
        # key then name the same id, and a re-run reaffirms or versions it.
        "representation_id": mezz_rep,
        "components": [
            {
                "kind": "video",
                "format": "mov",
                "contentHash": content_hash,
                "checksumAlgorithm": "SHA256",
                "locations": [derived_location(mezz_uri, bucket=derived_bucket)],
            }
        ],
        "technical": technical,
    }

    red_metadata = {
        "camera": camera,
        "raw": raw_meta,
        "clip": clip_base,
        "segments": [s["key"] for s in segments],
        "rmd_key": rmd["key"] if rmd else None,
        "redline": {k: v for k, v in install.items() if k != "state"},
        "mezzanine": {
            "prores_profile": prores_profile,
            "decode_resolution": decode_resolution,
            "color_science": color_science,
            "camera_look_applied": apply_camera_look,
            "gpu_platform": gpu_name,
        },
    }

    log.info(
        "RED_MEZZANINE_COMPLETED",
        extra={
            "journal_event": "RED_MEZZANINE_COMPLETED",
            "asset_id": asset_id,
            "mezzanine_uri": mezz_uri,
            "mezzanine_size_bytes": mezz_size,
            "source_bytes": source_bytes,
            "segment_count": len(segments),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # The MEZZANINE is what downstream reads: mediaconvert-submit in
            # upstream mode takes `source_uri` off this payload.
            "source_uri": mezz_uri,
            "original_uri": source_uri,
            "segments": [s["key"] for s in segments],
            "mezzanine": mezzanine_component,
            "red_metadata": red_metadata,
        }
    )
