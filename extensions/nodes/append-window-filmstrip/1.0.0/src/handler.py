"""Append Window Filmstrip node handler (1.1.1).

**The name-card crop is a setting (1.1.1).** Two optional settings change the ``ocr``
size's crop without restating ``frameSizes``: ``ocrCropFraction`` (the pipeline's
value) and ``ocrCropFractionBySource`` (a map from a live source asset id to its own
value, read against ``sourceAssetId``; it wins over the pipeline value). A fraction below
1 crops the bottom of the frame by that fraction; 1 captures the full frame. Found on
a test deployment, where a squeeze-back news layout puts the guest's name card at 37-47 % of the
frame height, outside the default bottom third, so no live card was ever read.

**An hour keeps the crop it was opened with (1.1.1).** When the hour's stored permanent
sizes differ from the configured ones only in ``crop`` / ``crop_fraction`` (same names,
widths and roles), a window captures the stored sizes and reports ``frame_sizes_kept``;
the new crop applies from the next hour. A crop change therefore never refuses the
windows of an open hour. Every other difference is still refused.

**Ephemeral sizes (1.1.0, person-faces).** A new optional setting,
``ephemeralFrameSizes`` (0 to 2 entries, the ``frameSizes`` rules without ``role``, names
unique across both lists), captures sizes that exist only for the hour pipeline's face
detection: a live hour's full-frame 1280 px ``faces`` frames. Each stored size carries
``retention: permanent | ephemeral`` in ``technical.frame_sizes``. Ephemeral sizes are
never in the VTT index and never a registered component, in window **and** seal mode;
they are published tagged ``medialake:pending=true`` and ``medialake:retention=ephemeral``,
and clearing the pending tag after the window's registration keeps the retention tag, so
the Derived bucket's ``ExpireEphemeralFrames`` rule deletes them after 7 days.

**Hours opened before 1.1.0.** When the hour's stored sizes equal the configured
``frameSizes`` (the hour stored no ephemeral size), a window captures the stored sizes only
and reports ``faces_size: absent`` with ``ephemeral_sizes_skipped``; the hour keeps its
scrub and ocr frames, and the faces branch of the hour pipeline skips it. A real conflict
is still refused: a stored size missing from the configuration, a size with the same name
and a different width or crop, or a different interval.

Captures frames for one media window of a live hour and keeps the hour's single
``still/filmstrip`` representation current, so the hour has a hover-scrub track and the
hour pipeline has name-card crops to read, without decoding the hour again at close.

**Where the frames go.** Media Lake's managed Derived bucket only, under the hour's
representation prefix::

    tenant/{tenant}/assets/{asset}/representations/{rep}/
        thumbnails-{sha256(vtt)[:16]}.vtt     the index (one per version)
        {size}/{t_ms:08d}.jpg                 one per configured frame size

Nothing is written to a TAMS store and no store call is made: the user decided the
filmstrip lives in managed S3 for every hour. ``t_ms`` is the frame's time on the
hour's timeline, so frame keys are time-addressed (a re-run addresses the same objects)
and the index is content-addressed (an earlier version keeps its own index).

**Two modes, one rule for building and registering.**

* ``window`` — one run per ``MediaWindowReady``: grab one frame every
  ``intervalSeconds`` of the window's slice from the staged clip, at every configured
  size, publish the ones not already stored, rebuild the index from a listing of the
  scrub size, and register a new version only when the rebuilt index has more frames
  than the stored one (a run that listed before a concurrent run's upload must not
  replace a larger index with a smaller one).
* ``seal`` — once per hour, after the hour pipeline's readiness wait: rebuild from the
  listing and register unconditionally. The Asset Service reaffirms on equal hashes and
  still upserts every component and location, which repairs a record a late window run
  left with a newer hash but an older index location.

**Register failures.** A lost version race on ``POST /assets/{id}/representations``
answers 400 with the repository's "changed concurrently" text (the route does not map
``WriteConflict`` to 409), so the node treats that, and a 409 on an asset that is still
active, as the race: re-list, rebuild, re-check and register again, at most three
attempts. 5xx is transient; any other 4xx is a contract error.

**Pending tags.** :meth:`S3Helpers.copy_to_managed` tags every published copy
``medialake:pending`` and the Derived bucket expires a copy still carrying it after
seven days; registration clears the tag only on locations that are objects. The frames
components are prefixes, so this node clears the tag on its window's frames itself once
the frames belong to an active hour's filmstrip, and the seal clears it on every frame it
registers (a window that published and then failed left its frames pending).

**Stored ``technical`` is camelCase.** ``GET /v1/assets/{id}`` camel-cases the whole
payload, so the stored filmstrip's fields are read as ``frameCount``, ``intervalSeconds``,
``frameSizes[].cropFraction`` and ``coveredUntilSeconds`` first, snake_case second.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import ceil
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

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

from medialake_node_core.locations import derived_location  # noqa: E402
from medialake_node_core.s3_helpers import clear_pending_tag  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)

__all__ = [
    "build_index_vtt",
    "parse_ephemeral_frame_sizes",
    "filmstrip_representation_id",
    "frame_grid",
    "handler",
    "listing_hash",
    "parse_frame_sizes",
]

logger = logging.getLogger(__name__)

FILMSTRIP_PURPOSE = "still/filmstrip"
JPEG_CONTENT_TYPE = "image/jpeg"
VTT_CONTENT_TYPE = "text/vtt"
CHECKSUM_ALGORITHM = "sha256"

MODES = ("window", "seal")
DEFAULT_INTERVAL_SECONDS = 2.0
MIN_INTERVAL_SECONDS = 1.0
MAX_INTERVAL_SECONDS = 10.0
DEFAULT_MAX_FRAMES_PER_WINDOW = 300
MAX_FRAMES_PER_WINDOW = 600
#: The assets service's ``MAX_WINDOW_SECONDS`` (``media_timeline.py``).
MAX_WINDOW_SECONDS = 600.0
#: The permanent size the hour pipeline reads name cards from (its ``frames.ocr`` component).
OCR_SIZE = "ocr"
DEFAULT_FRAME_SIZES: list[dict[str, Any]] = [
    {"name": "scrub", "role": "scrub", "width": 320, "crop": "full"},
    {"name": "ocr", "width": 960, "crop": "bottom", "crop_fraction": 0.33},
]
MAX_FRAME_SIZES = 4
#: Ephemeral sizes per hour (1.1.0).
MAX_EPHEMERAL_FRAME_SIZES = 2
RETENTION_PERMANENT = "permanent"
RETENTION_EPHEMERAL = "ephemeral"
#: The node error code of an invalid size list (1.1.0's ephemeral sizes).
SIZES_INVALID = "FILMSTRIP_SIZES_INVALID"
FACES_PRESENT = "present"
FACES_ABSENT = "absent"
FACES_NONE = "none"
MIN_WIDTH = 160
MAX_WIDTH = 1920
_SIZE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
_CROPS = ("full", "bottom")

#: ffmpeg grabs running at once on the local clip.
GRAB_CONCURRENCY = 4
#: Register attempts per run, the first included.
REGISTER_ATTEMPTS = 3
JITTER_SECONDS = (0.2, 1.0)

#: The middleware's register error text (``AssetAccessor.register_representation``).
_STATUS = re.compile(r"with status (\d{3})")
#: The repository's ``WriteConflict`` text for a lost version claim.
RACE_TEXT = "changed concurrently"

_FRAME_KEY = re.compile(r"/(\d{8,})\.jpg$")

#: Platform-wide unit separator: cannot occur inside a tenant or asset id.
_SEPARATOR = "\x1f"
_REP_ID_HEX = 20

REASON_NO_VIDEO = "no_video"
REASON_NO_FRAMES = "no_frames"
REASON_NOT_LARGER = "not_larger"
REASON_NO_FILMSTRIP = "no_filmstrip"
REASON_NOT_ACTIVE = "asset_not_active"
REASON_CONFLICT = "conflict"
REASON_SEAL_FAILED = "seal_failed"

#: Indirected so tests run without waiting.
_sleep = time.sleep


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def filmstrip_representation_id(tenant_id: str, asset_id: str) -> str:
    """The hour's one filmstrip representation id, for the asset's whole life."""
    if not tenant_id or not asset_id:
        raise NodePermanentError(
            "a filmstrip's representation id needs the tenant and the asset; got "
            f"tenant={tenant_id!r} asset={asset_id!r}"
        )
    digest = hashlib.sha256(
        _SEPARATOR.join((tenant_id, asset_id, "live-filmstrip")).encode()
    ).hexdigest()
    return f"rep-filmstrip-{digest[:_REP_ID_HEX]}"


def representation_base(tenant_id: str, asset_id: str, representation_id: str) -> str:
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/"


def frame_name(t_ms: int) -> str:
    return f"{t_ms:08d}.jpg"


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            return None
    return None


def parse_interval(value: Any) -> float:
    if value is None or value == "":
        return DEFAULT_INTERVAL_SECONDS
    number = _number(value)
    if number is None or not MIN_INTERVAL_SECONDS <= number <= MAX_INTERVAL_SECONDS:
        raise NodePermanentError(
            f"intervalSeconds must be a number from {MIN_INTERVAL_SECONDS:g} to "
            f"{MAX_INTERVAL_SECONDS:g}; got {value!r}"
        )
    return number


def parse_max_frames(value: Any) -> int:
    if value is None or value == "":
        return DEFAULT_MAX_FRAMES_PER_WINDOW
    number = _number(value)
    if number is None or number != int(number) or not 1 <= number <= MAX_FRAMES_PER_WINDOW:
        raise NodePermanentError(
            f"maxFramesPerWindow must be an integer from 1 to {MAX_FRAMES_PER_WINDOW}; "
            f"got {value!r}"
        )
    return int(number)


def _parse_size(entry: Any, names: set[str], *, prefix: str = "") -> dict[str, Any]:
    """One validated size ``{name, width, crop, crop_fraction?}`` (without ``role``)."""
    if not isinstance(entry, dict):
        raise NodePermanentError(f"{prefix}each frame size must be an object; got {entry!r}")
    name = _text(entry.get("name"))
    if not _SIZE_NAME.match(name):
        raise NodePermanentError(
            f"{prefix}frame size name {name!r} must match {_SIZE_NAME.pattern}"
        )
    if name in names:
        raise NodePermanentError(f"{prefix}frame size name {name!r} is used twice")
    names.add(name)
    width = _number(entry.get("width"))
    if width is None or width != int(width) or not MIN_WIDTH <= width <= MAX_WIDTH:
        raise NodePermanentError(
            f"{prefix}frame size {name!r}: width must be an integer from {MIN_WIDTH} to "
            f"{MAX_WIDTH}; got {entry.get('width')!r}"
        )
    crop = _text(entry.get("crop")) or "full"
    if crop not in _CROPS:
        raise NodePermanentError(
            f"{prefix}frame size {name!r}: crop must be one of {list(_CROPS)}; got {crop!r}"
        )
    size: dict[str, Any] = {"name": name, "width": int(width), "crop": crop}
    if crop == "bottom":
        fraction = _number(entry.get("crop_fraction", entry.get("cropFraction")))
        if fraction is None or not 0 < fraction <= 1:
            raise NodePermanentError(
                f"{prefix}frame size {name!r}: crop 'bottom' needs crop_fraction in (0, 1]; "
                f"got {entry.get('crop_fraction')!r}"
            )
        size["crop_fraction"] = fraction
    return size


def parse_ephemeral_frame_sizes(
    value: Any, permanent: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The validated ephemeral sizes (1.1.0): 0 to 2, no ``role``, names unique across both
    lists. Refused with ``FILMSTRIP_SIZES_INVALID``."""
    prefix = f"[{SIZES_INVALID}] ephemeralFrameSizes: "
    if value is None or value == "" or value == []:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise NodePermanentError(f"{prefix}not valid JSON: {exc}") from None
    if not isinstance(value, list) or len(value) > MAX_EPHEMERAL_FRAME_SIZES:
        raise NodePermanentError(
            f"{prefix}must be a list of 0 to {MAX_EPHEMERAL_FRAME_SIZES} sizes; got {value!r}"
        )
    names = {s["name"] for s in permanent}
    sizes: list[dict[str, Any]] = []
    for entry in value:
        if isinstance(entry, dict) and _text(entry.get("role")):
            raise NodePermanentError(f"{prefix}an ephemeral size has no role; got {entry!r}")
        sizes.append(_parse_size(entry, names, prefix=prefix))
    return sizes


def _fraction(value: Any, label: str) -> float | None:
    if value is None or value == "" or (isinstance(value, str) and "{{" in value):
        return None
    fraction = _number(value)
    if fraction is None or not 0 < fraction <= 1:
        raise NodePermanentError(
            f"[{SIZES_INVALID}] {label} must be a number in (0, 1]; got {value!r}"
        )
    return fraction


def parse_ocr_crop(config: dict[str, Any], source_asset_id: str) -> float | None:
    """The ``ocr`` size's crop fraction (1.1.1), or ``None`` to keep ``frameSizes``' own.

    ``ocrCropFractionBySource[sourceAssetId]`` wins over ``ocrCropFraction``.
    """
    by_source = config.get("ocrCropFractionBySource")
    if isinstance(by_source, str) and by_source.strip() and "{{" not in by_source:
        try:
            by_source = json.loads(by_source)
        except ValueError as exc:
            raise NodePermanentError(
                f"[{SIZES_INVALID}] ocrCropFractionBySource is not valid JSON: {exc}"
            ) from None
    if by_source in (None, "", {}) or (isinstance(by_source, str) and "{{" in by_source):
        by_source = {}
    if not isinstance(by_source, dict):
        raise NodePermanentError(
            f"[{SIZES_INVALID}] ocrCropFractionBySource must be an object of source asset id "
            f"to fraction; got {by_source!r}"
        )
    per_source = {
        str(key): _fraction(value, f"ocrCropFractionBySource[{key!r}]")
        for key, value in by_source.items()
    }
    if source_asset_id and per_source.get(source_asset_id) is not None:
        return per_source[source_asset_id]
    return _fraction(config.get("ocrCropFraction"), "ocrCropFraction")


def apply_ocr_crop(sizes: list[dict[str, Any]], fraction: float | None) -> list[dict[str, Any]]:
    """``sizes`` with the ``ocr`` size cropped at ``fraction`` (1 = the full frame)."""
    if fraction is None:
        return sizes
    if not any(s["name"] == OCR_SIZE for s in sizes):
        raise NodePermanentError(
            f"[{SIZES_INVALID}] an ocr crop is set but frameSizes has no {OCR_SIZE!r} size"
        )
    out: list[dict[str, Any]] = []
    for size in sizes:
        if size["name"] != OCR_SIZE:
            out.append(size)
            continue
        base = {k: v for k, v in size.items() if k not in ("crop", "crop_fraction")}
        if fraction >= 1:
            out.append({**base, "crop": "full"})
        else:
            out.append({**base, "crop": "bottom", "crop_fraction": fraction})
    return out


def _same_but_crop(stored: list[dict[str, Any]], configured: list[dict[str, Any]]) -> bool:
    """The two lists name the same sizes at the same widths and roles (crops may differ)."""

    def shape(sizes: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return [(s["name"], s["width"], s.get("role")) for s in sizes]

    return shape(stored) == shape(configured)


def parse_frame_sizes(value: Any) -> list[dict[str, Any]]:
    """The validated, normalised frame-size list (the scrub size first).

    Each entry is ``{name, width, crop, crop_fraction?, role?}``; exactly one entry has
    ``role: scrub`` (its frames are the index's cue targets).
    """
    if value is None or value == "" or value == []:
        value = DEFAULT_FRAME_SIZES
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise NodePermanentError(f"frameSizes is not valid JSON: {exc}") from None
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_FRAME_SIZES:
        raise NodePermanentError(
            f"frameSizes must be a list of 1 to {MAX_FRAME_SIZES} sizes; got {value!r}"
        )
    sizes: list[dict[str, Any]] = []
    names: set[str] = set()
    for entry in value:
        if not isinstance(entry, dict):
            raise NodePermanentError(f"each frame size must be an object; got {entry!r}")
        name = _text(entry.get("name"))
        if not _SIZE_NAME.match(name):
            raise NodePermanentError(f"frame size name {name!r} must match {_SIZE_NAME.pattern}")
        if name in names:
            raise NodePermanentError(f"frame size name {name!r} is used twice")
        names.add(name)
        width = _number(entry.get("width"))
        if width is None or width != int(width) or not MIN_WIDTH <= width <= MAX_WIDTH:
            raise NodePermanentError(
                f"frame size {name!r}: width must be an integer from {MIN_WIDTH} to "
                f"{MAX_WIDTH}; got {entry.get('width')!r}"
            )
        crop = _text(entry.get("crop")) or "full"
        if crop not in _CROPS:
            raise NodePermanentError(
                f"frame size {name!r}: crop must be one of {list(_CROPS)}; got {crop!r}"
            )
        size: dict[str, Any] = {"name": name, "width": int(width), "crop": crop}
        if crop == "bottom":
            fraction = _number(entry.get("crop_fraction"))
            if fraction is None or not 0 < fraction <= 1:
                raise NodePermanentError(
                    f"frame size {name!r}: crop 'bottom' needs crop_fraction in (0, 1]; "
                    f"got {entry.get('crop_fraction')!r}"
                )
            size["crop_fraction"] = fraction
        role = _text(entry.get("role"))
        if role:
            if role != "scrub":
                raise NodePermanentError(
                    f"frame size {name!r}: the only role is 'scrub'; got {role!r}"
                )
            size["role"] = "scrub"
        sizes.append(size)
    scrub = [s for s in sizes if s.get("role") == "scrub"]
    if len(scrub) != 1:
        raise NodePermanentError(f"exactly one frame size must have role 'scrub'; {len(scrub)} do")
    return scrub + [s for s in sizes if s.get("role") != "scrub"]


def frame_grid(slice_start: float, slice_end: float, interval: float) -> list[int]:
    """``T_k = k·I`` (ms) for every ``k`` with ``sliceStart ≤ T_k < sliceEnd``.

    Aligned to the hour's time 0, so the pieces of a straddling window and two runs of
    one window produce the same times. Integer milliseconds, so the keys are exact.
    """
    interval_ms = round(interval * 1000)
    start_ms = round(slice_start * 1000)
    end_ms = round(slice_end * 1000)
    first = ceil(start_ms / interval_ms)
    times: list[int] = []
    t_ms = first * interval_ms
    while t_ms < end_ms:
        times.append(t_ms)
        t_ms += interval_ms
    return times


def format_vtt_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    return (
        f"{ms // 3_600_000:02d}:{(ms // 60_000) % 60:02d}:{(ms // 1000) % 60:02d}.{ms % 1000:03d}"
    )


def build_index_vtt(times_ms: list[int], interval: float, scrub_name: str) -> str:
    """One cue per stored scrub frame, ``[T_i, min(T_{i+1}, T_i + I))``.

    Cue payloads are relative to the VTT's own location (``scrub/00012000.jpg``), as
    ``generate-webvtt`` writes with ``url_style: relative``. A time with no frame leaves a
    gap with no cue.
    """
    interval_ms = round(interval * 1000)
    ordered = sorted(set(times_ms))
    lines = ["WEBVTT", ""]
    for i, t_ms in enumerate(ordered):
        end = t_ms + interval_ms
        if i + 1 < len(ordered):
            end = min(end, ordered[i + 1])
        lines.append(str(i + 1))
        lines.append(f"{format_vtt_timestamp(t_ms)} --> {format_vtt_timestamp(end)}")
        lines.append(f"{scrub_name}/{frame_name(t_ms)}")
        lines.append("")
    return "\n".join(lines) + "\n" if ordered else "WEBVTT\n"


def listing_hash(objects: list[dict[str, Any]]) -> str:
    """sha256 of the sorted ``key etag`` lines: stable under listing order."""
    lines = sorted(f"{o['key']} {o['etag']}" for o in objects)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _frame_time(key: str) -> int | None:
    match = _FRAME_KEY.search(key)
    return int(match.group(1)) if match else None


def _crop_scale(size: dict[str, Any]) -> str:
    if size["crop"] == "bottom":
        f = f"{float(size['crop_fraction']):.4f}"
        return f"crop=iw:ih*{f}:0:ih-ih*{f},scale={size['width']}:-2"
    return f"scale={size['width']}:-2"


# ---------------------------------------------------------------------------
# ffmpeg (indirected for testability)
# ---------------------------------------------------------------------------


def _load_ffmpeg_exe() -> str:
    """The bundled static ffmpeg (``imageio-ffmpeg``); monkeypatched in tests."""
    import imageio_ffmpeg  # noqa: PLC0415

    return imageio_ffmpeg.get_ffmpeg_exe()


def _run_ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603


def grab_frame(
    ffmpeg: str, clip: str, clip_seconds: float, sizes: list[dict[str, Any]], outputs: list[str]
) -> bool:
    """One decode at ``clip_seconds``, ``split`` into one JPEG per size."""
    labels = [f"o{i}" for i in range(len(sizes))]
    if len(sizes) == 1:
        graph = f"[0:v]{_crop_scale(sizes[0])}[{labels[0]}]"
    else:
        splits = "".join(f"[s{i}]" for i in range(len(sizes)))
        chains = ";".join(f"[s{i}]{_crop_scale(s)}[{labels[i]}]" for i, s in enumerate(sizes))
        graph = f"[0:v]split={len(sizes)}{splits};{chains}"
    args = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    args += ["-ss", f"{clip_seconds:.3f}", "-i", clip, "-filter_complex", graph]
    for label, out in zip(labels, outputs, strict=True):
        args += ["-map", f"[{label}]", "-frames:v", "1", "-q:v", "3", out]
    result = _run_ffmpeg(args)
    if result.returncode != 0:
        logger.warning(
            "append-window-filmstrip: ffmpeg failed for one frame",
            extra={"clip_seconds": clip_seconds, "stderr_tail": (result.stderr or "")[-500:]},
        )
        return False
    return all(os.path.exists(o) and os.path.getsize(o) > 0 for o in outputs)


# ---------------------------------------------------------------------------
# Asset Service
# ---------------------------------------------------------------------------


class _RegisterRace(Exception):
    """Another run superseded the same version first (or the route answered 409)."""


def _asset_service_url() -> str:
    base = os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise NodePermanentError("append-window-filmstrip requires ASSET_SERVICE_URL")
    return base.rstrip("/")


def _asset_is_active(ctx: NodeContext, asset_id: str) -> bool:
    """``GET /v1/assets/{id}``'s ``lifecycle.state`` is ``active``; a 404 is not."""
    response = ctx.http.get(f"{_asset_service_url()}/v1/assets/{asset_id}")
    if response.status_code == 404:
        return False
    if response.status_code != 200:
        raise NodeTransientError(
            f"asset lookup for {asset_id!r} failed with status {response.status_code}"
        )
    data = (response.json() or {}).get("data") or {}
    state = str(((data.get("lifecycle") or {}).get("state")) or "active")
    return state == "active"


def _current(ctx: NodeContext, asset_id: str, representation_id: str) -> dict[str, Any] | None:
    for rep in ctx.assets.list_representations(asset_id):
        if str(rep.get("representationId") or rep.get("representation_id") or "") == (
            representation_id
        ):
            return rep
    return None


def _current_version_id(rep: dict[str, Any] | None) -> str | None:
    """The representation's current version id (``GET /v1/assets/{id}`` camel-cases it).

    Representation versions are opaque ids since the object-version model; the integer
    ``version`` this node reports is always null now (1.1.2 adds ``version_id``).
    """
    value = (rep or {}).get("currentVersionId") or (rep or {}).get("current_version_id")
    return str(value) if value else None


def _technical(rep: dict[str, Any] | None, camel: str, snake: str) -> Any:
    """A stored ``technical`` field, camelCase first.

    ``GET /v1/assets/{id}`` camel-cases the whole payload recursively (``json_response``
    preserves only ``providerFacts``), so the stored ``frame_count`` arrives as
    ``frameCount``. The snake spelling is the fallback for any reader that hands the
    record over as stored.
    """
    technical = (rep or {}).get("technical") or {}
    value = technical.get(camel)
    return technical.get(snake) if value is None else value


def _stored_split(
    rep: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """``(permanent, ephemeral)`` stored sizes (1.1.0), each validated and without
    ``retention``; ``(None, [])`` when none are stored.

    A stored entry without ``retention`` (an hour opened at 1.0.x) is permanent.
    """
    stored = _technical(rep, "frameSizes", "frame_sizes")
    if not stored:
        return None, []
    if not isinstance(stored, list):
        return _stored_sizes(rep), []
    permanent = [
        e for e in stored if not (isinstance(e, dict) and e.get("retention") == RETENTION_EPHEMERAL)
    ]
    ephemeral = [
        e for e in stored if isinstance(e, dict) and e.get("retention") == RETENTION_EPHEMERAL
    ]
    perm = _stored_sizes({"technical": {"frame_sizes": permanent}}) if permanent else None
    names = {s["name"] for s in perm or []}
    eph = [_parse_size(e, names) for e in ephemeral]
    return perm, eph


def _technical_sizes(
    permanent: list[dict[str, Any]], ephemeral: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The ``technical.frame_sizes`` list: every stored size with its ``retention``."""
    return [{**s, "retention": RETENTION_PERMANENT} for s in permanent] + [
        {**s, "retention": RETENTION_EPHEMERAL} for s in ephemeral
    ]


def _stored_sizes(rep: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """The hour's stored frame sizes, validated, or ``None`` when none are stored.

    Each entry's ``cropFraction`` (the API's spelling) is read back as ``crop_fraction``
    so the stored list validates and compares like a configured one. ``retention`` is
    dropped (it is not part of a size's identity); use :func:`_stored_split` to tell
    permanent from ephemeral.
    """
    stored = _technical(rep, "frameSizes", "frame_sizes")
    if not stored:
        return None
    if isinstance(stored, list):
        stored = [
            {k: v for k, v in entry.items() if k != "retention"}
            if isinstance(entry, dict)
            else entry
            for entry in stored
        ]
        stored = [
            (
                {
                    **{k: v for k, v in entry.items() if k != "cropFraction"},
                    "crop_fraction": entry.get("cropFraction", entry.get("crop_fraction")),
                }
                if isinstance(entry, dict) and "cropFraction" in entry
                else entry
            )
            for entry in stored
        ]
    return parse_frame_sizes(stored)


def _stored_frame_count(rep: dict[str, Any] | None) -> int:
    value = _number(_technical(rep, "frameCount", "frame_count"))
    return int(value) if value is not None else 0


def _status_of(exc: Exception) -> int | None:
    match = _STATUS.search(str(exc))
    return int(match.group(1)) if match else None


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def _list(ctx: NodeContext, bucket: str, prefix: str) -> list[dict[str, Any]]:
    """Every object under ``prefix``, every page to the end."""
    paginator = ctx.s3.client.get_paginator("list_objects_v2")
    objects: list[dict[str, Any]] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents") or []:
            key = str(item.get("Key") or "")
            if _frame_time(key) is None:
                continue
            objects.append(
                {
                    "key": key,
                    "etag": str(item.get("ETag") or "").strip('"'),
                    "size": int(item.get("Size") or 0),
                }
            )
    return objects


@dataclass
class _Snapshot:
    """What storage holds for the hour, per size."""

    by_size: dict[str, list[dict[str, Any]]]

    def times(self, name: str) -> set[int]:
        return {t for o in self.by_size.get(name, []) if (t := _frame_time(o["key"])) is not None}


def _snapshot(ctx: NodeContext, bucket: str, base: str, sizes: list[dict[str, Any]]) -> _Snapshot:
    return _Snapshot({s["name"]: _list(ctx, bucket, f"{base}{s['name']}/") for s in sizes})


@dataclass
class _Index:
    vtt: bytes
    key: str
    frame_count: int
    covered_until_seconds: float | None


def _index(snapshot: _Snapshot, base: str, sizes: list[dict[str, Any]], interval: float) -> _Index:
    scrub = sizes[0]["name"]
    times = sorted(snapshot.times(scrub))
    vtt = build_index_vtt(times, interval, scrub).encode("utf-8")
    covered = None
    if times:
        covered = round((times[-1] + round(interval * 1000)) / 1000.0, 3)
    key = f"{base}thumbnails-{hashlib.sha256(vtt).hexdigest()[:16]}.vtt"
    return _Index(vtt=vtt, key=key, frame_count=len(times), covered_until_seconds=covered)


def _components(
    bucket: str,
    base: str,
    sizes: list[dict[str, Any]],
    snapshot: _Snapshot,
    index: _Index,
) -> list[dict[str, Any]]:
    components = [
        {
            "kind": "webvtt",
            "format": "vtt",
            "role": "index",
            "contentHash": hashlib.sha256(index.vtt).hexdigest(),
            "checksumAlgorithm": CHECKSUM_ALGORITHM,
            "sizeBytes": len(index.vtt),
            "locations": [derived_location(f"s3://{bucket}/{index.key}", bucket=bucket)],
        }
    ]
    for i, size in enumerate(sizes):
        objects = snapshot.by_size.get(size["name"], [])
        components.append(
            {
                "kind": "frame_sequence",
                "format": "jpeg",
                "role": "frames" if i == 0 else f"frames.{size['name']}",
                "contentHash": listing_hash(objects),
                "checksumAlgorithm": CHECKSUM_ALGORITHM,
                "sizeBytes": sum(o["size"] for o in objects),
                "locations": [
                    derived_location(f"s3://{bucket}/{base}{size['name']}/", bucket=bucket)
                ],
            }
        )
    return components


def _register(
    ctx: NodeContext,
    asset_id: str,
    representation_id: str,
    bucket: str,
    base: str,
    sizes: list[dict[str, Any]],
    interval: float,
    snapshot: _Snapshot,
    index: _Index,
    technical_sizes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Publish the index, then register; maps the register failure classes.

    ``sizes`` are the permanent sizes (the components); ``technical_sizes`` is the stored
    list with every size's ``retention`` (1.1.0), so a later window still matches.
    """
    ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name=index.key.rsplit("/", 1)[-1],
        body=index.vtt,
        content_type=VTT_CONTENT_TYPE,
        destination_uri=f"s3://{bucket}/{index.key}",
    )
    components = _components(bucket, base, sizes, snapshot, index)
    try:
        return ctx.assets.register_representation(
            asset_id,
            representation_id=representation_id,
            purposes=[FILMSTRIP_PURPOSE],
            structure="frame_sequence",
            technical={
                "media_type": "image",
                "format": "jpeg",
                "interval_seconds": interval,
                "frame_count": index.frame_count,
                "frame_sizes": technical_sizes
                if technical_sizes is not None
                else _technical_sizes(sizes, []),
                "covered_until_seconds": index.covered_until_seconds,
            },
            derived_from=None,
            components=components,
            size_bytes=sum(c["sizeBytes"] for c in components),
        )
    except RuntimeError as exc:
        status = _status_of(exc)
        if status is None:
            raise
        if status == 400 and RACE_TEXT in str(exc):
            raise _RegisterRace(str(exc)) from exc
        if status == 409:
            if not _asset_is_active(ctx, asset_id):
                raise _NotActive from exc
            raise _RegisterRace(str(exc)) from exc
        if status >= 500:
            raise NodeTransientError(str(exc)) from exc
        raise NodePermanentError(str(exc)) from exc


class _NotActive(Exception):
    """The asset is no longer active (trashed, archived, purging or gone)."""


def _clear_pending(ctx: NodeContext, bucket: str, keys: list[str], log: Any) -> int:
    """Take this window's frames off the Derived bucket's pending-tag sweep."""
    cleared = 0

    def _one(key: str) -> bool:
        return clear_pending_tag(ctx.s3.client, f"s3://{bucket}/{key}")

    with ThreadPoolExecutor(max_workers=GRAB_CONCURRENCY) as pool:
        for done in pool.map(_one, keys):
            cleared += int(bool(done))
    log.info(
        "append-window-filmstrip: cleared pending tags",
        extra={"frames_checked": len(keys), "tags_cleared": cleared},
    )
    return cleared


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    configured = _text(config.get("assetId"))
    if configured and "{{" not in configured:
        return configured
    if configured:
        raise NodePermanentError(f"assetId {configured!r} did not resolve")
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
    for candidate in (
        data.get("asset_id"),
        data.get("assetId"),
        params.get("asset_id"),
        detail.get("asset_id"),
    ):
        text = _text(candidate)
        if text and "{{" not in text:
            return text
    raise NodePermanentError(
        "append-window-filmstrip: no asset id; set assetId or follow a node whose output "
        "names asset_id"
    )


def _source_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The live source the window is on (1.1.1), for ``ocrCropFractionBySource``."""
    configured = _text(config.get("sourceAssetId"))
    if configured and "{{" not in configured:
        return configured
    text = _text(data.get("source_asset_id"))
    return text if "{{" not in text else ""


@dataclass
class _Window:
    clip_uri: str
    clip_offset: float
    clip_duration: float
    slice_start: float
    slice_end: float


def _window(config: dict[str, Any]) -> _Window | None:
    """The window's clip and slice; ``None`` when the window staged no picture."""
    clip_uri = _text(config.get("clipUri"))
    if not clip_uri:
        return None
    if not clip_uri.startswith("s3://") or "/" not in clip_uri[5:] or clip_uri.endswith("/"):
        raise NodePermanentError(f"clipUri must be s3://bucket/key; got {clip_uri!r}")
    numbers: dict[str, float] = {}
    for name in (
        "clipOffsetSeconds",
        "clipDurationSeconds",
        "sliceStartSeconds",
        "sliceEndSeconds",
    ):
        value = _number(config.get(name))
        if value is None:
            raise NodePermanentError(f"{name} must be a number when clipUri is set")
        numbers[name] = value
    if numbers["clipDurationSeconds"] <= 0:
        raise NodePermanentError("clipDurationSeconds must be greater than 0")
    span = numbers["sliceEndSeconds"] - numbers["sliceStartSeconds"]
    if span <= 0:
        raise NodePermanentError("sliceEndSeconds must be after sliceStartSeconds")
    if span > MAX_WINDOW_SECONDS:
        raise NodePermanentError(
            f"the slice is {span:g} s; a window is at most {MAX_WINDOW_SECONDS:g} s"
        )
    return _Window(
        clip_uri=clip_uri,
        clip_offset=numbers["clipOffsetSeconds"],
        clip_duration=numbers["clipDurationSeconds"],
        slice_start=numbers["sliceStartSeconds"],
        slice_end=numbers["sliceEndSeconds"],
    )


@dataclass
class _Plan:
    """What a window captures: the permanent sizes and the ephemeral ones it may take."""

    permanent: list[dict[str, Any]]
    ephemeral: list[dict[str, Any]]
    skipped: list[str]
    #: 1.1.1: the hour's stored crops differ from the configured ones and were kept.
    sizes_kept: bool = False

    @property
    def captured(self) -> list[dict[str, Any]]:
        return self.permanent + self.ephemeral

    @property
    def faces_size(self) -> str:
        if self.ephemeral:
            return FACES_PRESENT
        return FACES_ABSENT if self.skipped else FACES_NONE


def _check_stored(
    rep: dict[str, Any] | None,
    interval: float,
    sizes: list[dict[str, Any]],
    ephemeral: list[dict[str, Any]] | None = None,
) -> _Plan:
    """A window must capture on the grid and at the sizes the hour already uses.

    1.1.0's subset rule: stored sizes equal to the configured ``frameSizes`` with no
    stored ephemeral size (an hour opened before the upgrade) capture the stored sizes
    only and skip the configured ephemeral ones; every other difference is refused.
    """
    ephemeral = list(ephemeral or [])
    if rep is None:
        return _Plan(permanent=sizes, ephemeral=ephemeral, skipped=[])
    stored_interval = _number(_technical(rep, "intervalSeconds", "interval_seconds"))
    if stored_interval is not None and abs(stored_interval - interval) > 1e-9:
        raise NodePermanentError(
            f"intervalSeconds {interval:g} differs from this hour's filmstrip "
            f"({stored_interval:g}); its frames would not line up"
        )
    stored_perm, stored_eph = _stored_split(rep)
    if stored_perm is None:
        return _Plan(permanent=sizes, ephemeral=ephemeral, skipped=[])
    kept = False
    if stored_perm != sizes:
        if not _same_but_crop(stored_perm, sizes):
            raise NodePermanentError(
                "frameSizes differs from this hour's filmstrip; its frames would not line up"
            )
        # 1.1.1: only a crop changed. The hour keeps the crop it was opened with, so its
        # frames stay one size; the configured crop applies from the next hour.
        sizes, kept = stored_perm, True
    if not stored_eph:
        return _Plan(
            permanent=sizes,
            ephemeral=[],
            skipped=[s["name"] for s in ephemeral],
            sizes_kept=kept,
        )
    if stored_eph != ephemeral:
        raise NodePermanentError(
            f"[{SIZES_INVALID}] ephemeralFrameSizes differs from this hour's filmstrip; "
            "its frames would not line up"
        )
    return _Plan(permanent=sizes, ephemeral=ephemeral, skipped=[], sizes_kept=kept)


def _output(
    asset_id: str,
    representation_id: str,
    *,
    reason: str | None = None,
    version: Any = None,
    version_id: str | None = None,
    registered: bool = False,
    frame_count: int = 0,
    window_frame_count: int = 0,
    existing_skipped_count: int = 0,
    failed_count: int = 0,
    register_attempts: int = 0,
    covered_until_seconds: float | None = None,
    index_uri: str | None = None,
    faces_size: str = FACES_NONE,
    ephemeral_sizes_skipped: list[str] | None = None,
    frame_sizes_kept: bool = False,
    ocr_crop_fraction: float | None = None,
) -> NodeOutput:
    return NodeOutput(
        data={
            "faces_size": faces_size,
            "ephemeral_sizes_skipped": list(ephemeral_sizes_skipped or []),
            "frame_sizes_kept": frame_sizes_kept,
            "ocr_crop_fraction": ocr_crop_fraction,
            "asset_id": asset_id,
            "representation_id": representation_id,
            "version": version,
            "version_id": version_id,
            "registered": registered,
            "reason": reason,
            "frame_count": frame_count,
            "window_frame_count": window_frame_count,
            "existing_skipped_count": existing_skipped_count,
            "failed_count": failed_count,
            "register_attempts": register_attempts,
            "covered_until_seconds": covered_until_seconds,
            "index_uri": index_uri,
        },
        status="skipped" if reason else "completed",
    )


def _stored_index_uri(rep: dict[str, Any] | None) -> str | None:
    for component in (rep or {}).get("components") or []:
        if isinstance(component, dict) and component.get("role") == "index":
            for location in component.get("locations") or []:
                uri = _text((location or {}).get("uri"))
                if uri:
                    return uri
    return None


def _stored_covered(rep: dict[str, Any] | None) -> float | None:
    return _number(_technical(rep, "coveredUntilSeconds", "covered_until_seconds"))


# ---------------------------------------------------------------------------
# Window mode
# ---------------------------------------------------------------------------


def _capture(
    ctx: NodeContext,
    window: _Window,
    targets: list[tuple[int, list[dict[str, Any]]]],
    bucket: str,
    base: str,
    log: Any,
    ephemeral_names: set[str] | None = None,
) -> tuple[list[str], int]:
    """Grab and publish every missing size at every target time.

    Returns ``(published_keys, failed_count)``.
    """
    ffmpeg = _load_ffmpeg_exe()
    src_bucket, _, src_key = window.clip_uri[len("s3://") :].partition("/")
    published: list[str] = []
    failed = 0
    with tempfile.TemporaryDirectory(prefix="append-window-filmstrip-") as work:
        clip = os.path.join(work, "clip")
        ctx.s3.client.download_file(src_bucket, src_key, clip)

        def _one(target: tuple[int, list[dict[str, Any]]]) -> list[tuple[str, str]] | None:
            t_ms, sizes = target
            outputs = [os.path.join(work, f"{s['name']}_{frame_name(t_ms)}") for s in sizes]
            clip_seconds = t_ms / 1000.0 - window.clip_offset
            if not grab_frame(ffmpeg, clip, clip_seconds, sizes, outputs):
                return None
            return [
                (f"{base}{s['name']}/{frame_name(t_ms)}", o, s["name"])
                for s, o in zip(sizes, outputs, strict=True)
            ]

        with ThreadPoolExecutor(max_workers=GRAB_CONCURRENCY) as pool:
            results = list(pool.map(_one, targets))
        for result in results:
            if result is None:
                failed += 1
                continue
            for key, path, size_name in result:
                ctx.s3.publish_managed_file(
                    instance_id=ctx.instance_id,
                    name=key[len(base) :].replace("/", "_"),
                    path=path,
                    content_type=JPEG_CONTENT_TYPE,
                    destination_uri=f"s3://{bucket}/{key}",
                    retention=(
                        RETENTION_EPHEMERAL
                        if size_name in (ephemeral_names or set())
                        else RETENTION_PERMANENT
                    ),
                )
                published.append(key)
    if failed:
        log.warning(
            "append-window-filmstrip: some frames did not decode",
            extra={"failed_count": failed, "target_count": len(targets)},
        )
    return published, failed


def _run_window(
    ctx: NodeContext,
    asset_id: str,
    representation_id: str,
    window: _Window,
    interval: float,
    sizes: list[dict[str, Any]],
    max_frames: int,
    bucket: str,
    log: Any,
    ephemeral: list[dict[str, Any]] | None = None,
) -> NodeOutput:
    grid = frame_grid(window.slice_start, window.slice_end, interval)
    if len(grid) > max_frames:
        raise NodePermanentError(
            f"the slice needs {len(grid)} frames at {interval:g} s; maxFramesPerWindow is "
            f"{max_frames}"
        )
    if not _asset_is_active(ctx, asset_id):
        log.info("append-window-filmstrip: asset not active", extra={"asset_id": asset_id})
        return _output(asset_id, representation_id, reason=REASON_NOT_ACTIVE)
    rep = _current(ctx, asset_id, representation_id)
    plan = _check_stored(rep, interval, sizes, ephemeral)
    if plan.sizes_kept:
        log.info(
            "append-window-filmstrip: the hour keeps the crops it was opened with",
            extra={"asset_id": asset_id, "stored": plan.permanent, "configured": sizes},
        )
    sizes = plan.permanent
    if plan.skipped:
        log.info(
            "append-window-filmstrip: the hour was opened without ephemeral sizes; "
            "capturing its stored sizes only",
            extra={"asset_id": asset_id, "ephemeral_sizes_skipped": plan.skipped},
        )
    captured_sizes = plan.captured
    technical_sizes = _technical_sizes(plan.permanent, plan.ephemeral)
    ephemeral_names = {s["name"] for s in plan.ephemeral}
    ocr = next((s for s in sizes if s["name"] == OCR_SIZE), None)
    faces = {
        "faces_size": plan.faces_size,
        "ephemeral_sizes_skipped": plan.skipped,
        "frame_sizes_kept": plan.sizes_kept,
        "ocr_crop_fraction": (None if ocr is None else float(ocr.get("crop_fraction") or 1.0)),
    }

    in_clip = [
        t_ms for t_ms in grid if 0 <= t_ms / 1000.0 - window.clip_offset < window.clip_duration
    ]
    base = representation_base(ctx.tenant_id, asset_id, representation_id)
    before = _snapshot(ctx, bucket, base, captured_sizes)
    present = {s["name"]: before.times(s["name"]) for s in captured_sizes}
    targets: list[tuple[int, list[dict[str, Any]]]] = []
    existing = 0
    for t_ms in in_clip:
        missing = [s for s in captured_sizes if t_ms not in present[s["name"]]]
        if missing:
            targets.append((t_ms, missing))
        else:
            existing += 1

    published: list[str] = []
    failed = 0
    if targets:
        published, failed = _capture(
            ctx, window, targets, bucket, base, log, ephemeral_names=ephemeral_names
        )
    captured = len(targets) - failed
    if (targets and captured == 0) or (not in_clip):
        log.warning(
            "append-window-filmstrip: no frame captured",
            extra={"asset_id": asset_id, "target_count": len(targets), "grid": len(grid)},
        )
        if not existing:
            return _output(
                asset_id,
                representation_id,
                reason=REASON_NO_FRAMES,
                version=(rep or {}).get("version"),
                version_id=_current_version_id(rep),
                failed_count=failed,
                **faces,
            )

    window_keys = [
        f"{base}{s['name']}/{frame_name(t_ms)}" for t_ms in in_clip for s in captured_sizes
    ]
    attempts = 0
    while True:
        # The listing covers every captured size (the pending clear below needs the
        # ephemeral keys too); the index and the components use the permanent ones.
        snapshot = _snapshot(ctx, bucket, base, captured_sizes)
        index = _index(snapshot, base, sizes, interval)
        if index.frame_count <= _stored_frame_count(rep):
            reason = REASON_NOT_LARGER
            result_version = (rep or {}).get("version")
            result_version_id = _current_version_id(rep)
            registered = False
            break
        attempts += 1
        try:
            result = _register(
                ctx,
                asset_id,
                representation_id,
                bucket,
                base,
                sizes,
                interval,
                snapshot,
                index,
                technical_sizes=technical_sizes,
            )
        except _NotActive:
            log.info("append-window-filmstrip: asset not active", extra={"asset_id": asset_id})
            return _output(
                asset_id,
                representation_id,
                reason=REASON_NOT_ACTIVE,
                window_frame_count=captured,
                existing_skipped_count=existing,
                failed_count=failed,
                register_attempts=attempts,
                **faces,
            )
        except _RegisterRace as exc:
            if attempts >= REGISTER_ATTEMPTS:
                log.warning(
                    "append-window-filmstrip: lost the register race on every attempt",
                    extra={"asset_id": asset_id, "attempts": attempts, "error": str(exc)},
                )
                reason = REASON_CONFLICT
                result_version = (rep or {}).get("version")
                result_version_id = _current_version_id(rep)
                registered = False
                break
            _sleep(random.uniform(*JITTER_SECONDS))  # noqa: S311 — jitter, not security
            rep = _current(ctx, asset_id, representation_id)
            continue
        reason = None
        result_version = result.get("version")
        result_version_id = result.get("version_id")
        registered = True
        break

    if window_keys:
        existing_keys = {o["key"] for objs in snapshot.by_size.values() for o in objs}
        _clear_pending(ctx, bucket, [k for k in window_keys if k in existing_keys], log)

    log.info(
        "append-window-filmstrip: window done",
        extra={
            "asset_id": asset_id,
            "registered": registered,
            "reason": reason,
            "frame_count": index.frame_count,
            "window_frame_count": captured,
            "version": result_version,
            "faces_size": plan.faces_size,
        },
    )
    return _output(
        asset_id,
        representation_id,
        reason=reason,
        version=result_version,
        version_id=result_version_id,
        registered=registered,
        frame_count=index.frame_count if registered else _stored_frame_count(rep),
        window_frame_count=captured,
        existing_skipped_count=existing,
        failed_count=failed,
        register_attempts=attempts,
        covered_until_seconds=(index.covered_until_seconds if registered else _stored_covered(rep)),
        index_uri=f"s3://{bucket}/{index.key}" if registered else _stored_index_uri(rep),
        **faces,
    )


# ---------------------------------------------------------------------------
# Seal mode
# ---------------------------------------------------------------------------


def _is_s3_error(exc: Exception) -> bool:
    try:
        from botocore.exceptions import BotoCoreError, ClientError  # noqa: PLC0415
    except ImportError:  # pragma: no cover - botocore ships in the runtime
        return False
    return isinstance(exc, (BotoCoreError, ClientError))


def _run_seal(
    ctx: NodeContext,
    asset_id: str,
    representation_id: str,
    interval: float,
    sizes: list[dict[str, Any]],
    bucket: str,
    log: Any,
) -> NodeOutput:
    attempts = 0
    tries = 0
    while True:
        tries += 1
        try:
            if not _asset_is_active(ctx, asset_id):
                log.info("append-window-filmstrip: asset not active", extra={"asset_id": asset_id})
                return _output(asset_id, representation_id, reason=REASON_NOT_ACTIVE)
            rep = _current(ctx, asset_id, representation_id)
            use_interval = (
                _number(_technical(rep, "intervalSeconds", "interval_seconds")) or interval
            )
            # 1.1.0: components are the PERMANENT stored sizes only, so `frames.faces`
            # (the prefix that expires after 7 days) is never registered; the stored
            # list keeps its ephemeral entries so a late window still matches.
            stored_perm, stored_eph = _stored_split(rep)
            use_sizes = stored_perm or sizes
            technical_sizes = _technical_sizes(use_sizes, stored_eph)
            base = representation_base(ctx.tenant_id, asset_id, representation_id)
            snapshot = _snapshot(ctx, bucket, base, use_sizes)
            index = _index(snapshot, base, use_sizes, use_interval)
            if index.frame_count == 0:
                log.info("append-window-filmstrip: no filmstrip", extra={"asset_id": asset_id})
                return _output(
                    asset_id,
                    representation_id,
                    reason=REASON_NO_FILMSTRIP,
                    version=(rep or {}).get("version"),
                    version_id=_current_version_id(rep),
                )
            attempts += 1
            result = _register(
                ctx,
                asset_id,
                representation_id,
                bucket,
                base,
                use_sizes,
                use_interval,
                snapshot,
                index,
                technical_sizes=technical_sizes,
            )
            # A window that published frames and then failed (retries exhausted, a
            # timeout) left them pending; registration clears tags only on object
            # locations, not on the frames prefixes. Without this the Derived bucket
            # would delete frames the sealed index names a week after the hour.
            _clear_pending(
                ctx,
                bucket,
                [o["key"] for objs in snapshot.by_size.values() for o in objs],
                log,
            )
        except _NotActive:
            log.info("append-window-filmstrip: asset not active", extra={"asset_id": asset_id})
            return _output(
                asset_id, representation_id, reason=REASON_NOT_ACTIVE, register_attempts=attempts
            )
        except (_RegisterRace, NodeTransientError) as exc:
            failure: Exception | None = exc
        except Exception as exc:
            if not _is_s3_error(exc):
                raise
            failure = exc
        else:
            failure = None
        if failure is None:
            log.info(
                "append-window-filmstrip: sealed",
                extra={
                    "asset_id": asset_id,
                    "version": result.get("version"),
                    "frame_count": index.frame_count,
                },
            )
            return _output(
                asset_id,
                representation_id,
                version=result.get("version"),
                version_id=result.get("version_id"),
                registered=True,
                frame_count=index.frame_count,
                register_attempts=attempts,
                covered_until_seconds=index.covered_until_seconds,
                index_uri=f"s3://{bucket}/{index.key}",
            )
        if tries >= REGISTER_ATTEMPTS:
            log.warning(
                "append-window-filmstrip: seal failed; the hour keeps its last version",
                extra={"asset_id": asset_id, "attempts": tries, "error": str(failure)},
            )
            current = None
            try:
                current = _current(ctx, asset_id, representation_id)
            except Exception:  # noqa: BLE001 — the output is best effort here
                current = None
            return _output(
                asset_id,
                representation_id,
                reason=REASON_SEAL_FAILED,
                version=(current or {}).get("version"),
                version_id=_current_version_id(current),
                frame_count=_stored_frame_count(current),
                register_attempts=attempts,
                covered_until_seconds=_stored_covered(current),
                index_uri=_stored_index_uri(current),
            )
        _sleep(random.uniform(*JITTER_SECONDS))  # noqa: S311 — jitter, not security


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Capture a window's frames into the hour's filmstrip, or seal the filmstrip."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    # Everything that needs no I/O first, so a misconfigured node fails on every run.
    mode = _text(config.get("mode")) or "window"
    if mode not in MODES:
        raise NodePermanentError(f"mode must be one of {list(MODES)}; got {mode!r}")
    asset_id = _asset_id(config, data)
    interval = parse_interval(config.get("intervalSeconds"))
    representation_id = filmstrip_representation_id(ctx.tenant_id, asset_id)

    ephemeral: list[dict[str, Any]] = []
    if mode == "window":
        sizes = apply_ocr_crop(
            parse_frame_sizes(config.get("frameSizes")),
            parse_ocr_crop(config, _source_asset_id(config, data)),
        )
        ephemeral = parse_ephemeral_frame_sizes(config.get("ephemeralFrameSizes"), sizes)
        max_frames = parse_max_frames(config.get("maxFramesPerWindow"))
        window = _window(config)
        if window is None:
            log.info(
                "append-window-filmstrip: the window staged no picture",
                extra={"asset_id": asset_id},
            )
            return _output(asset_id, representation_id, reason=REASON_NO_VIDEO)
    else:
        sizes = parse_frame_sizes(config.get("frameSizes"))

    bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not bucket:
        raise NodePermanentError(
            "no managed Derived bucket is configured (ctx.derived_bucket / DERIVED_BUCKET)"
        )
    if ctx.assets is None or ctx.http is None:
        raise RuntimeError("append-window-filmstrip: ctx.assets and ctx.http are required")

    if mode == "seal":
        return _run_seal(ctx, asset_id, representation_id, interval, sizes, bucket, log)
    return _run_window(
        ctx,
        asset_id,
        representation_id,
        window,
        interval,
        sizes,
        max_frames,
        bucket,
        log,
        ephemeral=ephemeral,
    )
