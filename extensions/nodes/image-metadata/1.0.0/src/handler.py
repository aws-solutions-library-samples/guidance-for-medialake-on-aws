"""Image metadata extraction pipeline node (libvips + OpenEXR + Pillow).

Reads technical + descriptive metadata from the source image using whichever reader
can actually parse it, always **header-only** — no full raster decode.

This node runs FIRST in the default image pipeline, which makes its failure mode the
important design constraint: libvips as shipped in the ``pyvips-binary`` wheel cannot
open EXR, JPEG XL, JPEG 2000, Radiance HDR, Netpbm, DPX, BMP, TGA, PSD, DDS, SGI,
PCX or ICO, so those sources used to raise here and kill the execution *before* the
proxy/thumbnail node ever ran. Two changes fix that:

* dedicated header probes for EXR (multi-part / AOV / deep inventory), Radiance HDR
  and DPX, plus a Pillow fallback — see :mod:`format_metadata`;
* **graceful degradation** — if nothing can parse the source, a minimal record is
  emitted and the pipeline continues, because metadata is enrichment while the
  proxy is what the user actually sees.


Reads technical + descriptive metadata from a broad range of image formats via
libvips, without decoding full pixel data (header/metadata access only):

* **technical** — width, height, bands, colour interpretation, resolution (DPI),
  alpha, orientation, page count, and the source loader.
* **descriptive** — embedded EXIF tags (camera make/model, exposure, timestamps,
  and optionally GPS), plus IPTC / XMP presence (and raw XMP when small).

Emits ``output.technical`` + ``output.descriptive`` (+ ``output.asset_id``) for a
downstream ``update-asset-metadata`` node.

Source resolution: config ``source_uri`` (an explicit override, typically an
execution-scoped intermediate an upstream node wrote) → the run's resolved SUBJECT,
which the middleware obtained from the Asset Service against this node's declared
``consumes.accepts``. Reading a location off the upstream payload is GONE, as is the
fabricated canonical-bucket path. A URI on an event is a cached authorization and
storage decision: it goes stale, it encodes a storage class that may since have
become Glacier, and it is only present at all when the trigger happened to be an
ingest — which is why two pipelines differing only in their trigger behaved
differently. The subject is a reference; the location is derived from it at use.

libvips is imported lazily via :func:`_load_vips` so unit tests can inject a
fake without the native library present.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import tempfile
from collections.abc import Iterator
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

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

from format_metadata import (  # noqa: E402
    dpx_metadata,
    exr_metadata,
    jsonable,
    pillow_metadata,
    probe_backend,
    psd_metadata,
    radiance_metadata,
)

__all__ = ["handler", "MissingSourceError", "resolve_source_uri", "extract_metadata"]

logger = logging.getLogger(__name__)


class MissingSourceError(ValueError):
    """Raised when no source image URI can be resolved."""


def _source_extension(key: str) -> str:
    """Lowercased extension of an S3 key (without the dot), or ``""``."""
    filename = key.rsplit("/", 1)[-1]
    if "." not in filename:
        return ""
    return filename.rsplit(".", 1)[-1].lower()


# Bounded header reads. These parsers only ever look at a fixed header, while the
# files themselves are routinely enormous (a 4K DPX plate is ~50 MB per frame, an
# HDR environment dome hundreds of MB) — reading the whole object into memory to
# parse its first few hundred bytes was this node's real memory ceiling.
_RADIANCE_HEADER_BYTES = 16384  # format_metadata._MAX_RADIANCE_HEADER
_RADIANCE_READ_BYTES = _RADIANCE_HEADER_BYTES + 256  # + the resolution line after it
_DPX_HEADER_BYTES = 852  # file info + image info + first image element

# OpenEXR's API is file-based, so an EXR must land on disk. Lambda's /tmp is 512 MB
# by default, so refuse (and degrade) rather than fail the download half-way through.
_MAX_EXR_DOWNLOAD_BYTES = int(os.environ.get("MAX_EXR_DOWNLOAD_BYTES", str(400 * 1024 * 1024)))

# Backends that need arbitrary access to the file, not just a header: psd-tools walks
# layer records, and Pillow/libvips seek wherever the container puts its metadata.
_FULL_READ_BACKENDS = frozenset({"psd", "pillow", "vips"})


def _read_head(ctx: NodeContext, bucket: str, key: str, size: int = 16) -> bytes:
    """Range-read the first *size* bytes of the source (magic bytes, or a header).

    Non-fatal: on failure, backend selection falls back to the file extension and a
    header parse degrades like any other unreadable header.
    """
    try:
        response = ctx.s3.client.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{size - 1}")
        return response["Body"].read()
    except Exception:  # noqa: BLE001 — extension-based routing is the fallback
        return b""


def _object_size(ctx: NodeContext, bucket: str, key: str) -> int | None:
    """ContentLength of the source object, or ``None`` when it cannot be read."""
    try:
        response = ctx.s3.client.head_object(Bucket=bucket, Key=key)
        size = response.get("ContentLength")
        return int(size) if size is not None else None
    except Exception:  # noqa: BLE001 — an unknown size must not block extraction
        return None


def _is_gps_key(name: Any) -> bool:
    """True for an EXIF key that carries GPS data."""
    return isinstance(name, str) and "gps" in name.lower()


def _strip_gps(meta: dict[str, Any]) -> dict[str, Any]:
    """Drop GPS EXIF entries from a metadata payload (``include_gps: false``).

    The libvips path filters GPS out field-by-field while reading, but Pillow's
    ``getexif()`` returns the whole IFD at once — including ``GPSInfo`` — so every
    Pillow result (native, the PSD fallback, and the libvips fallback) has to be
    filtered here or an image's shooting location is persisted against the operator's
    explicit opt-out.
    """
    descriptive = meta.get("descriptive")
    if not isinstance(descriptive, dict):
        return meta
    exif = descriptive.get("exif")
    if not isinstance(exif, dict):
        return meta
    filtered = {k: v for k, v in exif.items() if not _is_gps_key(k)}
    if len(filtered) == len(exif):
        return meta
    return {**meta, "descriptive": {**descriptive, "exif": filtered}}


@contextlib.contextmanager
def _downloaded_to_disk(ctx: NodeContext, bucket: str, key: str, suffix: str) -> Iterator[str]:
    """Download an S3 object to a temp file and yield its path.

    Needed because the OpenEXR bindings take a filename, not a buffer.
    """
    handle = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    handle.close()
    try:
        ctx.s3.client.download_file(bucket, key, handle.name)
        yield handle.name
    finally:
        with contextlib.suppress(OSError):
            os.unlink(handle.name)


def _load_vips() -> Any:
    """Import and return the ``pyvips`` module (indirected for testability)."""
    import pyvips  # noqa: PLC0415

    return pyvips


# ---------------------------------------------------------------------------
# S3 URI helpers + robust source resolution (parity with image-proxy)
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
    """The run's subject asset id, as resolved by the middleware.

    Last resort behind config and payload, and it is what makes the declared
    ``consumes.subject`` contract usable past the first hop. The trigger worker's
    seeded input carries a flat ``assetId`` for ENTRY nodes, so a node wired
    DOWNSTREAM of another — whose output need not carry an asset id — was otherwise
    rejected for want of an id that was already on the context.

    Only a SINGLE subject is used. Several means the run fans out and this node
    cannot know which one it is for; the middleware already refuses that shape for a
    declaring node, so returning ``None`` here keeps the two consistent rather than
    silently picking the first.
    """
    subject = getattr(ctx, "subject", None)
    resolved = getattr(subject, "asset_id", None)
    if resolved:
        return str(resolved)
    ids = getattr(ctx, "subject_asset_ids", None) or []
    return str(ids[0]) if len(ids) == 1 else None


def resolve_asset_identity(data: dict[str, Any], ctx: NodeContext) -> tuple[str | None, str]:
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


#: What this node reads, in preference order. Mirrored in the manifest as
#: ``consumes.accepts``: the middleware pre-resolves the run's subject from that,
#: and this constant drives the fallback resolve for an explicit config
#: ``asset_id`` that is not the run's subject.
SOURCE_ACCEPTS = ("source/original",)


def resolve_source_uri(
    config: dict[str, Any],
    data: dict[str, Any],
    asset_id: str | None,
    tenant_id: str,
    *,
    ctx: Any = None,
) -> str:
    """Resolve the source image ``s3://`` URI.

    Priority:

    1. An explicit config ``source_uri`` — the author pointing at specific bytes,
       typically an execution-scoped intermediate an upstream node just wrote.
    2. The middleware-resolved SUBJECT (``ctx.subject``), selected by the Asset
       Service against this node's declared ``accepts``.
    3. A direct resolve for an explicit config ``asset_id`` that is not the run's
       subject.

    What is deliberately NOT here any more: reading a location off the upstream
    payload (``detail.uri`` / ``location.uri`` / ``s3_uri`` / ``bucket``+``key``).
    A URI on an event is a cached authorization and storage decision — it goes
    stale, it encodes a storage class that may since have become Glacier, and it is
    only present at all when the trigger happened to be an ingest. Two pipelines
    differing only in their trigger behaved differently for exactly that reason.
    The subject is a reference; the location is derived from it, here, now.
    """
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured

    subject = getattr(ctx, "subject", None)
    if subject is not None and getattr(subject, "asset_id", None) == asset_id:
        uri = subject.primary().uri
        if uri:
            return uri

    accessor = getattr(ctx, "assets", None)
    if accessor is not None and asset_id:
        resolved = accessor.resolve_subject(asset_id, accepts=list(SOURCE_ACCEPTS))
        uri = resolved.primary().uri
        if uri:
            return uri

    raise MissingSourceError(
        f"Could not resolve source bytes for asset {asset_id!r} (tenant {tenant_id!r}). "
        f"The Asset Service has no representation matching {list(SOURCE_ACCEPTS)}, and no "
        "explicit 'source_uri' was configured. This node does NOT read a location off the "
        "upstream payload: a URI on an event is a cached authorization and storage decision "
        "that goes stale, and it is only present when the trigger happened to be an ingest "
        "— which is why two pipelines differing only in their trigger behaved differently. "
        "Register the source representation, or set 'source_uri' explicitly."
    )


# ---------------------------------------------------------------------------
# Metadata extraction (libvips)
# ---------------------------------------------------------------------------


def _clean_exif(value: Any) -> Any:
    """Strip libvips' trailing ``" (type, ...)"`` annotation from EXIF strings."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if stripped.endswith(")") and " (" in stripped:
        return stripped[: stripped.rfind(" (")].strip()
    return stripped


def _safe_get(image: Any, field: str) -> Any:
    """Return ``image.get(field)`` or ``None`` if the field is absent."""
    try:
        get_typeof = getattr(image, "get_typeof", None)
        if get_typeof is not None and not get_typeof(field):
            return None
        return image.get(field)
    except Exception:  # noqa: BLE001 — missing/unsupported field
        return None


def extract_metadata(image: Any, *, include_gps: bool) -> dict[str, Any]:
    """Build the ``{technical, descriptive}`` metadata payload from a vips image."""
    xres = float(getattr(image, "xres", 0) or 0)
    yres = float(getattr(image, "yres", 0) or 0)
    has_alpha = bool(image.hasalpha()) if hasattr(image, "hasalpha") else None

    technical: dict[str, Any] = {
        "mediaType": "image",
        "width": int(getattr(image, "width", 0) or 0),
        "height": int(getattr(image, "height", 0) or 0),
        "bands": int(getattr(image, "bands", 0) or 0),
        "interpretation": str(
            _safe_get(image, "interpretation") or getattr(image, "interpretation", "")
        )
        or None,
        "loader": _safe_get(image, "vips-loader"),
        "orientation": _safe_get(image, "orientation"),
        "n_pages": _safe_get(image, "n-pages") or 1,
        "has_alpha": has_alpha,
        # libvips resolution is px/mm; convert to DPI (px/inch).
        "xdpi": round(xres * 25.4) if xres else None,
        "ydpi": round(yres * 25.4) if yres else None,
    }
    technical = {k: v for k, v in technical.items() if v is not None}

    exif: dict[str, Any] = {}
    iptc_present = False
    xmp_present = False
    fields = image.get_fields() if hasattr(image, "get_fields") else []
    for field in fields:
        if field == "iptc-data":
            iptc_present = True
            continue
        if field == "xmp-data":
            xmp_present = True
            continue
        if not field.startswith("exif-"):
            continue
        is_gps = "gps" in field.lower() or "ifd3" in field.lower()
        if is_gps and not include_gps:
            continue
        exif[field] = _clean_exif(_safe_get(image, field))

    descriptive: dict[str, Any] = {
        "exif": exif,
        "iptc_present": iptc_present,
        "xmp_present": xmp_present,
    }
    return {"technical": technical, "descriptive": descriptive}


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Extract technical + descriptive metadata from the source image."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    include_gps = bool(config.get("include_gps", True))

    resolved_asset_id, tenant_id = resolve_asset_identity(data, ctx)
    asset_id = (config.get("asset_id") or "").strip() or resolved_asset_id
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.asset_id or an "
            "ingest payload carrying detail.asset_id."
        )

    source_uri = resolve_source_uri(config, data, asset_id, tenant_id, ctx=ctx)
    src_bucket, src_key = _parse_s3_uri(source_uri)

    log.info(
        "image-metadata: extracting technical + descriptive metadata",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "correlation_id": ctx.correlation_id,
        },
    )

    source_ext = _source_extension(src_key)
    head = _read_head(ctx, src_bucket, src_key)
    backend = probe_backend(source_ext, head)

    meta: dict[str, Any] | None = None
    degraded_reason: str | None = None

    if backend == "exr":
        # OpenEXR's API is file-based, so the object must land on /tmp first. The
        # header_only read itself is cheap regardless of size — the DOWNLOAD is not,
        # so size-gate it instead of blowing up mid-transfer on a 2 GB deep EXR.
        exr_size = _object_size(ctx, src_bucket, src_key)
        if exr_size is not None and exr_size > _MAX_EXR_DOWNLOAD_BYTES:
            degraded_reason = (
                f"EXR is {exr_size} bytes, above the "
                f"{_MAX_EXR_DOWNLOAD_BYTES}-byte download limit "
                "(MAX_EXR_DOWNLOAD_BYTES)"
            )
        else:
            try:
                with _downloaded_to_disk(ctx, src_bucket, src_key, ".exr") as exr_path:
                    meta = exr_metadata(exr_path)
            except Exception as exc:  # noqa: BLE001 — degrade, never kill the pipeline
                degraded_reason = f"EXR header read failed: {exc}"
    else:
        if backend == "radiance":
            try:
                meta = radiance_metadata(_read_head(ctx, src_bucket, src_key, _RADIANCE_READ_BYTES))
            except Exception:  # noqa: BLE001 — a mislabelled .pic, most likely
                backend = "vips"
        if backend == "dpx" and meta is None:
            try:
                meta = dpx_metadata(_read_head(ctx, src_bucket, src_key, _DPX_HEADER_BYTES))
            except Exception as exc:  # noqa: BLE001
                degraded_reason = f"DPX header read failed: {exc}"

        # Only now — and only for the backends that need more than a header — is the
        # whole object buffered.
        src_bytes = b""
        if backend in _FULL_READ_BACKENDS and meta is None and degraded_reason is None:
            src_obj = ctx.s3.client.get_object(Bucket=src_bucket, Key=src_key)
            src_bytes = src_obj["Body"].read()

        if backend == "psd" and meta is None:
            # psd-tools reads PSD and PSB; Pillow can still cover version-1 PSD
            # if psd-tools fails on a particular file.
            try:
                meta = psd_metadata(src_bytes)
            except Exception as psd_exc:  # noqa: BLE001
                try:
                    meta = pillow_metadata(src_bytes)
                    backend = "pillow"
                except Exception as pillow_exc:  # noqa: BLE001
                    degraded_reason = f"psd-tools: {psd_exc}; Pillow: {pillow_exc}"
        if backend == "pillow" and meta is None:
            try:
                meta = pillow_metadata(src_bytes)
            except Exception as exc:  # noqa: BLE001
                degraded_reason = f"Pillow header read failed: {exc}"
        if backend == "vips" and meta is None:
            vips = _load_vips()
            try:
                # access="sequential" keeps this a header/metadata read; no full decode.
                image = vips.Image.new_from_buffer(src_bytes, "", access="sequential")
                meta = extract_metadata(image, include_gps=include_gps)
            except Exception as vips_exc:  # noqa: BLE001 — try Pillow, then degrade
                try:
                    meta = pillow_metadata(src_bytes)
                    backend = "pillow"
                except Exception as pillow_exc:  # noqa: BLE001
                    degraded_reason = f"libvips: {vips_exc}; Pillow: {pillow_exc}"

    if meta is None:
        # Metadata is enrichment, not a gate. This node runs FIRST in the default
        # image pipeline, so raising here would stop the proxy/thumbnail from ever
        # being produced — which is the outcome that actually matters to a user.
        # Emit a minimal record and let the pipeline continue.
        log.warning(
            "image-metadata: no reader could parse the source; degrading",
            extra={
                "asset_id": asset_id,
                "source_uri": source_uri,
                "backend": backend,
                "reason": degraded_reason,
                "correlation_id": ctx.correlation_id,
            },
        )
        meta = {
            "technical": {
                "mediaType": "image",
                "format": source_ext or None,
                "metadata_available": False,
            },
            "descriptive": {},
        }
        meta["technical"] = {k: v for k, v in meta["technical"].items() if v is not None}

    if not include_gps:
        # Belt-and-braces for every non-libvips reader (see _strip_gps): the opt-out
        # must hold before anything is persisted, whichever backend produced the EXIF.
        meta = _strip_gps(meta)

    technical = dict(meta["technical"])
    technical["metadata_backend"] = backend
    if degraded_reason:
        technical["metadata_degraded_reason"] = degraded_reason

    log.info(
        "IMAGE_METADATA_COMPLETED",
        extra={
            "journal_event": "IMAGE_METADATA_COMPLETED",
            "asset_id": asset_id,
            "metadata_backend": backend,
            "degraded": degraded_reason is not None,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # Forward the resolved source URI so a downstream node in a linear
            # chain (e.g. image-proxy) can resolve the original without
            # re-deriving it from the trigger event.
            "source_uri": source_uri,
            # Coerced because EXR/DPX headers carry numpy arrays and pybind enums
            # that json.dumps would reject at the S3 payload boundary.
            "technical": jsonable(technical),
            "descriptive": jsonable(meta["descriptive"]),
        }
    )
