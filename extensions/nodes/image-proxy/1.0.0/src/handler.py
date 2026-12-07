"""Image proxy + thumbnail pipeline node (libvips + LibRaw + OpenEXR + Pillow).

Decodes source images through whichever backend can actually read them and produces
two standardized WebP renditions. The pinned ``pyvips-binary`` wheel ships a lean
libvips — verified to have **no** loader for EXR, JPEG XL, JPEG 2000, Radiance HDR,
the Netpbm family, DPX, or ImageMagick (and therefore none for BMP/TGA/PSD/DDS/SGI/
PCX/ICO either) — so four decode backends are used, chosen by extension with
magic-byte confirmation:

* **libvips** — JPEG, PNG, WebP, TIFF, GIF, HEIF/HEIC, AVIF, SVG. Kept as the
  primary path because ``thumbnail_buffer`` is shrink-on-load (fast, low memory).
* **rawpy / LibRaw** — camera RAW (CR2, CR3, NEF, ARW, DNG, ORF, RAF, RW2, ...),
  which needs a real demosaic; libvips' ``tiffload`` would otherwise "succeed" on
  TIFF-based RAWs by returning the sensor mosaic or a tiny embedded preview.
* **OpenEXR** — EXR including **multi-part / AOV** files (the beauty layer is
  selected out of the parts, data passes are skipped) and **deep** images
  (``deepscanline`` / ``deeptile``, flattened by front-to-back ``over``
  compositing). See :mod:`exr_decode`.
* **psd-tools** — Photoshop PSD **and PSB**, via the flattened composite the file
  embeds. Pillow's PSD reader is version-1 only and cannot open PSB at all. See
  :mod:`psd_decode`.
* **Pillow** — everything else libvips cannot open: JPEG 2000, JPEG XL, BMP, TGA,
  DDS, SGI, PCX, ICO, Netpbm, and friends. See :mod:`pillow_decode`.

Radiance HDR (:mod:`radiance_decode`) and DPX (:mod:`dpx_decode`) are decoded in
this package because no available library reads them at all.

HDR sources (EXR, Radiance, log/linear DPX) are **scene-linear** and are tone-mapped
to display-referred sRGB before the 8-bit encode — see :mod:`tonemap`. Without that
step every highlight above 1.0 clips to white.

Standardized WebP renditions are produced:

* **proxy** — longest side bounded by ``proxy_max_dimension`` (aspect preserved).
* **thumbnail ladder** (1.3.0) — one WebP per
  ``THUMBNAIL_LADDER`` tier (400 and 800 long edge), each named by its ACTUAL
  rendered long edge (``{width}.webp``) so the frontend's ``srcset`` extractor
  (``extractThumbnailSrcSet`` — regex ``/(\\d{2,4})\\.webp$/``) advertises
  honest widths. Rendering never upscales (``size="down"``), so a small source
  yields fewer/smaller tiers and duplicates collapse; the single 512
  ``thumbnail.webp`` of ≤1.2.0 is retired (existing assets keep serving theirs
  until reprocessed — the card ``srcset`` lists whatever tiers exist).
  All tiers are aspect-preserving — never square-cropped, never distorted:
  preserving the source aspect is what lets the card system's fit/fill
  thumbnail-scale preference actually mean something (CSS ``object-fit`` does
  the box-fitting client-side; cropping is art direction, not box-fitting).

Both are written to the managed **Derived bucket** with tenant-scoped,
identity-addressed keys (mirroring ``s3-copy``) and emitted as ready-to-register
managed components under ``output.proxy`` / ``output.thumbnail`` for the
downstream ``representation-register`` (derive) nodes.

Source resolution: config ``source_uri`` (an explicit override, typically an
execution-scoped intermediate an upstream node wrote) → the run's resolved SUBJECT,
which the middleware obtained from the Asset Service against this node's declared
``consumes.accepts``. Reading a location off the upstream payload is GONE, as is the
fabricated canonical-bucket path. A URI on an event is a cached authorization and
storage decision: it goes stale, it encodes a storage class that may since have
become Glacier, and it is only present at all when the trigger happened to be an
ingest — which is why two pipelines differing only in their trigger behaved
differently. The subject is a reference; the location is derived from it at use.

Every native library is imported lazily (:func:`_load_vips`, :func:`_load_rawpy`,
and the loaders inside the decode modules) so unit tests can inject fakes and run
without the native libraries present.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import tempfile
import uuid
from collections.abc import Iterator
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

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)
from medialake_node_core.locations import derived_location  # noqa: E402

from dpx_decode import (  # noqa: E402
    DPX_EXTENSIONS,
    DpxDecodeError,
    decode_dpx,
    is_dpx_bytes,
)
from exr_decode import (  # noqa: E402
    DEFAULT_MAX_DEEP_SAMPLES,
    EXR_EXTENSIONS,
    ExrDecodeError,
    decode_exr,
    is_exr_bytes,
)
from pillow_decode import (  # noqa: E402
    PILLOW_ONLY_EXTENSIONS,
    PillowDecodeError,
    decode_with_pillow,
)
from psd_decode import (  # noqa: E402
    PSD_EXTENSIONS,
    PsdDecodeError,
    decode_psd,
    is_psd_bytes,
)
from radiance_decode import (  # noqa: E402
    RADIANCE_EXTENSIONS,
    RadianceDecodeError,
    decode_radiance,
    is_radiance_bytes,
)
from tonemap import (  # noqa: E402
    DEFAULT_TONE_MAP,
    TONE_MAPS,
    display_referred_u8,
    linear_to_srgb_u8,
)

__all__ = ["handler", "MissingSourceError", "resolve_source_uri"]

logger = logging.getLogger(__name__)

DEFAULT_PROXY_MAX = 2048

#: Thumbnail ladder long-edge tiers. Fixed by design —
#: the frontend grid's `sizes` math and the app-media variant ladders share
#: these two rungs; a configurable ladder would let one pipeline silently
#: break every card grid.
THUMBNAIL_LADDER: tuple[int, ...] = (400, 800)
DEFAULT_QUALITY = 82

#: Thumbnails are LOSSY here, unlike the document and model proxies. Measured, not
#: assumed.
#:
#: This node's thumbnails are PHOTOGRAPHS, and lossless WebP cannot exploit the
#: perceptual redundancy that is most of a photograph. On spatially-correlated
#: content at the ladder sizes:
#:
#:     setting        400px    800px    worst px err   rmse
#:     Q82 (this)      17 KB    63 KB        89        4.98
#:     Q95             43 KB   166 KB        88        3.66
#:     Q100            56 KB   219 KB        88        3.48
#:     lossless       128 KB   510 KB         0        0.00
#:
#: Two things that table settles. Lossless costs ~8x, which on the 800 tier turns a
#: 30-card grid from roughly 2 MB into 15 MB. And there is no middle setting worth
#: buying: Q82 -> Q100 costs 3.4x while the WORST pixel error does not move (89 ->
#: 88), because it sits on hard edges rather than in the quantiser's average. So the
#: choice is binary, and for a grid image used to NAVIGATE, the artefact floor is not
#: visible at 400-800 px while the page weight is.
#:
#: Set ``thumbnail_lossless: true`` per pipeline where the thumbnail is used to JUDGE
#: an asset rather than find it — there, a quantiser artefact can be mistaken for a
#: defect in the material, and 8x is the right trade. document-proxy and model-proxy
#: default the other way because on rendered text and flat-shaded geometry lossless
#: is both exact AND smaller, so it costs them nothing.
#:
#: NOTE ON THE WORD: ``lossless`` makes the ENCODE lossless. The downscale before it
#: is not and cannot be — a 400 px rendition of a 6000 px original has discarded
#: pixels by definition. What it guarantees is that the bytes served are exactly the
#: pixels that were rendered, with no quantiser between them.
DEFAULT_THUMBNAIL_LOSSLESS = False

#: libvips ``webpsave`` effort (0-6) when a pipeline DOES opt into lossless
#: thumbnails. The default (4) is tuned for interactive use; a thumbnail is encoded
#: once and served for the life of the asset, so the extra search is worth the
#: smaller object. Raising this does not change the pixels — lossless is lossless at
#: every effort — only how hard the encoder looks for a smaller representation of
#: them.
_LOSSLESS_EFFORT = 6

DEFAULT_MAX_DEEP_MEGAPIXELS = 8.9

# Camera RAW extensions routed through rawpy/LibRaw for a proper demosaic.
# libvips' tiffload superficially opens TIFF-based RAWs (CR2/NEF/DNG/...) but
# yields either the raw sensor mosaic or a small embedded preview — never a
# correctly demosaiced full-resolution image.
RAW_EXTENSIONS = {
    "3fr",  # Hasselblad
    "arw",  # Sony
    "cr2",  # Canon
    "cr3",  # Canon (CR3 requires LibRaw >= 0.21, bundled with rawpy >= 0.19)
    "crw",  # Canon (legacy)
    "dcr",  # Kodak
    "dng",  # Adobe Digital Negative
    "erf",  # Epson
    "fff",  # Hasselblad
    "iiq",  # Phase One
    "kdc",  # Kodak
    "mef",  # Mamiya
    "mos",  # Leaf
    "mrw",  # Minolta
    "nef",  # Nikon
    "nrw",  # Nikon
    "orf",  # Olympus
    "pef",  # Pentax
    "raf",  # Fujifilm
    "rw2",  # Panasonic
    "sr2",  # Sony (legacy)
    "srw",  # Samsung
    "x3f",  # Sigma
    # Additional LibRaw-supported formats (1.2.0). Deliberately excludes the
    # ambiguous ".raw" (also used for headerless dumps) and short/colliding
    # extensions. LibRaw sniffs content, so an extension that turns out not to be
    # RAW still falls back to libvips.
    "arq",  # Sony pixel-shift
    "bay",  # Casio
    "cap",  # Phase One
    "cs1",  # CaptureShop
    "dcs",  # Kodak
    "drf",  # Kodak
    "eip",  # Phase One (Capture One)
    "gpr",  # GoPro (DNG variant)
    "k25",  # Kodak DC25
    "kc2",  # Kodak
    "mdc",  # Minolta
    "pxn",  # Logitech
    "qtk",  # Apple QuickTake
    "rdc",  # Digital Foto Maker
    "rwl",  # Leica
    "rwz",  # Rawzor
    "srf",  # Sony (legacy)
    "sti",  # Sinar
}


class MissingSourceError(ValueError):
    """Raised when no source image URI can be resolved."""


class UndecodableSourceError(NodePermanentError, ValueError):
    """Every decoder rejected the source bytes (corrupt, truncated, empty or unsupported).

    Permanent: the bytes do not change between attempts, so a retry decodes the same file and
    fails the same way. The EXR, Pillow-only and PSD-then-Pillow decoders used to let their
    ``RuntimeError`` escape, which the middleware classifies as the retryable catch-all, so a
    corrupt image ran four attempts over minutes. Still a ``ValueError``, as the
    libvips-then-Pillow and DPX failures were.
    """


# ---------------------------------------------------------------------------
# libvips loader (indirected for testability)
# ---------------------------------------------------------------------------


def _load_vips() -> Any:
    """Import and return the ``pyvips`` module.

    Isolated in a function so unit tests can monkeypatch it with a fake and run
    without the native libvips library installed.
    """
    import pyvips  # noqa: PLC0415

    return pyvips


def _load_rawpy() -> Any:
    """Import and return the ``rawpy`` module (LibRaw binding).

    Isolated for the same testability reason as :func:`_load_vips`.
    """
    import rawpy  # noqa: PLC0415

    return rawpy


# ---------------------------------------------------------------------------
# S3 URI helpers + robust source resolution
# ---------------------------------------------------------------------------


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    """Parse ``s3://bucket/key`` into ``(bucket, key)``."""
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


def _derived_key(tenant_id: str, asset_id: str, representation_id: str, filename: str) -> str:
    """Tenant-first, identity-addressed Derived key (parity with ``s3-copy``)."""
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/v1/{filename}"


# ---------------------------------------------------------------------------
# Rendition generation (libvips)
# ---------------------------------------------------------------------------


def _render_webp(
    vips: Any, data: bytes, *, size: int, square: bool, quality: int, lossless: bool = False
) -> tuple[bytes, int, int]:
    """Render a WebP rendition from source bytes using libvips ``thumbnail_buffer``.

    ``thumbnail_buffer`` is shrink-on-load (fast, low memory), auto-orients via
    embedded EXIF, and handles the broad set of formats libvips supports.

    ``lossless`` selects WebP's lossless mode, in which ``Q`` is ignored — libvips
    passes it through to ``webpsave`` where it only affects the lossy quantiser.
    ``effort`` is what trades encode time for size there, so it is raised for
    lossless output: the default spends very little time and a thumbnail is encoded
    once and served indefinitely.

    Returns ``(webp_bytes, width, height)``.
    """
    kwargs: dict[str, Any] = {"height": size}
    if square:
        # Center-crop to a square of ``size`` x ``size``.
        kwargs["crop"] = "centre"
    else:
        # Bound the longest side by ``size`` and never upscale.
        kwargs["size"] = "down"
    image = vips.Image.thumbnail_buffer(data, size, **kwargs)
    webp = image.write_to_buffer(".webp", strip=True, **_webp_encode_options(quality, lossless))
    return bytes(webp), int(image.width), int(image.height)


def _webp_encode_options(quality: int, lossless: bool) -> dict[str, Any]:
    """libvips ``webpsave`` options for a lossy or lossless WebP.

    Two separate knobs, and passing the wrong one is silently accepted:
    ``Q`` drives the lossy quantiser and is IGNORED when ``lossless`` is set, while
    ``effort`` drives the compression search in both modes. So a lossless encode
    that only sets ``Q`` gets libvips' default effort and produces a needlessly
    large file, and a reader cannot tell from the call which mode is in force.
    """
    if lossless:
        return {"lossless": True, "effort": _LOSSLESS_EFFORT}
    return {"Q": quality}


def _render_thumbnail_ladder(
    render_tier: Any, *, quality: int, lossless: bool
) -> list[tuple[int, bytes, int, int]]:
    """Render the thumbnail ladder via ``render_tier(size, quality, lossless)``.

    ``render_tier`` is whichever single-rendition renderer the decode path
    already uses (``_render_webp`` fast path or ``_render_webp_from_image``),
    so the ladder inherits each path's decode behavior instead of forking it.

    Returns ``[(long_edge, webp_bytes, width, height), ...]`` ascending, where
    ``long_edge`` is the ACTUAL rendered long edge — the tier filename — so a
    source smaller than a rung never advertises a width it does not have.
    Tiers that collapse to the same long edge (source smaller than 400) are
    deduplicated, keeping one.
    """
    tiers: list[tuple[int, bytes, int, int]] = []
    seen_edges: set[int] = set()
    for rung in THUMBNAIL_LADDER:
        webp, width, height = render_tier(rung, quality, lossless)
        long_edge = max(width, height)
        if long_edge in seen_edges:
            continue
        seen_edges.add(long_edge)
        tiers.append((long_edge, webp, width, height))
    return sorted(tiers, key=lambda t: t[0])


def _render_webp_from_image(
    image: Any, *, size: int, quality: int, lossless: bool = False
) -> tuple[bytes, int, int]:
    """Render a WebP rendition from an already-decoded libvips image.

    Used for camera RAW sources, which are decoded once via rawpy and then
    rendered at both target sizes from the in-memory image (``size="down"``
    never upscales, matching :func:`_render_webp`).

    Returns ``(webp_bytes, width, height)``.
    """
    thumb = image.thumbnail_image(size, height=size, size="down")
    webp = thumb.write_to_buffer(".webp", strip=True, **_webp_encode_options(quality, lossless))
    return bytes(webp), int(thumb.width), int(thumb.height)


def _source_extension(key: str) -> str:
    """Lowercased extension of an S3 key (without the dot), or ``""``."""
    filename = key.rsplit("/", 1)[-1]
    if "." not in filename:
        return ""
    return filename.rsplit(".", 1)[-1].lower()


def _vips_from_array(vips: Any, pixels: Any) -> Any:
    """Wrap a uint8 ``(H, W, bands)`` numpy array as a libvips image.

    The interpretation is set explicitly so that a 4-band array is understood as
    sRGB + alpha (and a 1-band one as greyscale) when WebP is written.
    """
    array = pixels if pixels.ndim == 3 else pixels[:, :, None]
    height, width, bands = array.shape
    image = vips.Image.new_from_memory(array.tobytes(), width, height, bands, "uchar")
    interpretation = "b-w" if bands in (1, 2) else "srgb"
    return image.copy(interpretation=interpretation)


def _decode_backend(source_ext: str, head: bytes) -> str:
    """Choose the decode backend for a source.

    Extension picks the candidate; magic bytes get the final say so that a
    mislabelled or extensionless object still decodes (and so ambiguous ``.pic``
    is only treated as Radiance when it really is).

    Returns one of ``"exr"``, ``"radiance"``, ``"dpx"``, ``"psd"``, ``"raw"``,
    ``"pillow"`` or ``"vips"``.
    """
    # Content-based detection wins: these formats have unambiguous magic numbers
    # and no other backend can read them.
    if is_exr_bytes(head):
        return "exr"
    if is_radiance_bytes(head):
        return "radiance"
    if is_dpx_bytes(head):
        return "dpx"
    if is_psd_bytes(head):
        return "psd"

    if source_ext in EXR_EXTENSIONS:
        return "exr"
    if source_ext in RADIANCE_EXTENSIONS:
        return "radiance"
    if source_ext in DPX_EXTENSIONS:
        return "dpx"
    if source_ext in PSD_EXTENSIONS:
        return "psd"
    if source_ext in RAW_EXTENSIONS:
        return "raw"
    if source_ext in PILLOW_ONLY_EXTENSIONS:
        return "pillow"
    return "vips"


def _read_head(ctx: NodeContext, bucket: str, key: str, size: int = 16) -> bytes:
    """Range-read the first bytes of the source for magic-byte detection.

    Cheap enough to always do, and it lets an EXR be streamed straight to disk
    instead of being held in memory *and* written to ``/tmp``. A failure here is
    non-fatal — detection simply falls back to the file extension.
    """
    try:
        response = ctx.s3.client.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{size - 1}")
        return response["Body"].read()
    except Exception:  # noqa: BLE001 — extension-based routing is the fallback
        return b""


@contextlib.contextmanager
def _downloaded_to_disk(ctx: NodeContext, bucket: str, key: str, suffix: str) -> Iterator[str]:
    """Download an S3 object to a temp file and yield its path.

    The OpenEXR bindings are file-based (there is no buffer API), so EXR sources
    have to land on Lambda's ephemeral ``/tmp``. Streaming straight to disk keeps
    peak memory at roughly the decoded image rather than file + decode.
    """
    handle = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    handle.close()
    try:
        ctx.s3.client.download_file(bucket, key, handle.name)
        yield handle.name
    finally:
        with contextlib.suppress(OSError):
            os.unlink(handle.name)


def _decode_raw(vips: Any, rawpy_mod: Any, data: bytes) -> Any:
    """Demosaic camera RAW bytes into an in-memory libvips RGB image.

    ``half_size=True`` demosaics at half the sensor dimensions — a 24 MP RAW
    still yields ~3000x2000, comfortably above the 2048 px default proxy
    bound, at a quarter of the memory and time. ``use_camera_wb=True`` applies
    the as-shot white balance; LibRaw applies the orientation flip itself.
    """
    import io  # noqa: PLC0415

    with rawpy_mod.imread(io.BytesIO(data)) as raw:
        rgb = raw.postprocess(use_camera_wb=True, output_bps=8, half_size=True)
    height, width = rgb.shape[:2]
    return vips.Image.new_from_memory(rgb.tobytes(), width, height, 3, "uchar")


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Generate + persist a WebP proxy and thumbnail for the source image.

    Returns:
        NodeOutput whose ``data`` carries ``proxy`` and ``thumbnail`` managed
        components (ready for representation-register), plus ``asset_id``.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id_cfg = config.get("asset_id")
    resolved_asset_id, tenant_id = resolve_asset_identity(data, ctx)
    asset_id = (asset_id_cfg or "").strip() or resolved_asset_id
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved asset_id; provide config.asset_id or an "
            "ingest payload carrying detail.asset_id."
        )

    source_uri = resolve_source_uri(config, data, asset_id, tenant_id, ctx=ctx)
    src_bucket, src_key = _parse_s3_uri(source_uri)

    proxy_max = int(config.get("proxy_max_dimension") or DEFAULT_PROXY_MAX)
    quality = int(config.get("output_quality") or DEFAULT_QUALITY)

    # `output_quality` governs the PROXY only. Thumbnails are lossless, so the
    # quantiser has no say in what a reviewer sees in the grid. Read with an
    # explicit `is None` test rather than `or`, because `False` is a meaningful
    # value here and `config.get(...) or True` would silently ignore an opt-out.
    _lossless_cfg = config.get("thumbnail_lossless")
    thumbnail_lossless = (
        DEFAULT_THUMBNAIL_LOSSLESS if _lossless_cfg is None else bool(_lossless_cfg)
    )

    tone_map = str(config.get("tone_mapping") or DEFAULT_TONE_MAP).strip().lower()
    if tone_map not in TONE_MAPS:
        raise ValueError(f"Invalid tone_mapping {tone_map!r}; expected one of {TONE_MAPS}")
    try:
        exposure = float(config.get("exposure_stops") or 0.0)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"exposure_stops must be numeric, got {config.get('exposure_stops')!r}"
        ) from exc
    max_deep_megapixels = float(config.get("max_deep_megapixels") or DEFAULT_MAX_DEEP_MEGAPIXELS)
    max_deep_pixels = max(1, int(max_deep_megapixels * 1_000_000))
    # Second half of the deep budget: a small-but-dense deep image passes the
    # megapixel bound and still materialises every sample. flatten_deep's error tells
    # the operator to raise max_deep_samples, so it has to be a real setting.
    max_deep_samples = max(1, int(config.get("max_deep_samples") or DEFAULT_MAX_DEEP_SAMPLES))

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

    log.info(
        "image-proxy: rendering proxy + thumbnail ladder",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "proxy_max": proxy_max,
            "thumbnail_ladder": list(THUMBNAIL_LADDER),
            "tone_mapping": tone_map,
            "exposure_stops": exposure,
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 1. Pick the decode backend from the extension, confirmed by magic bytes.
    vips = _load_vips()
    source_ext = _source_extension(src_key)
    head = _read_head(ctx, src_bucket, src_key)
    backend = _decode_backend(source_ext, head)
    decode_info: dict[str, Any] = {"backend": backend, "source_extension": source_ext}

    # 2. Decode into a libvips image. HDR backends (EXR / Radiance / log-or-linear
    #    DPX) yield scene-linear floats that must be tone-mapped before the 8-bit
    #    encode; the others yield display-referred pixels already.
    decoded_image = None

    if backend == "exr":
        with _downloaded_to_disk(ctx, src_bucket, src_key, ".exr") as exr_path:
            try:
                decoded = decode_exr(
                    exr_path,
                    max_deep_pixels=max_deep_pixels,
                    max_deep_samples=max_deep_samples,
                )
            except ExrDecodeError as exc:
                raise UndecodableSourceError(
                    f"Could not decode EXR source {source_uri}: {exc}"
                ) from exc
        decode_info.update(decoded.info)
        decoded_image = _vips_from_array(
            vips,
            linear_to_srgb_u8(
                decoded.rgb,
                alpha=decoded.alpha,
                tone_map=tone_map,
                exposure=exposure,
            ),
        )
        src_bytes = b""
    else:
        src_obj = ctx.s3.client.get_object(Bucket=src_bucket, Key=src_key)
        src_bytes = src_obj["Body"].read()

        if backend == "radiance":
            try:
                radiance = decode_radiance(src_bytes)
            except RadianceDecodeError:
                # A ``.pic``/``.hdr`` that is not really Radiance still deserves a
                # shot at the generic backends.
                log.warning(
                    "image-proxy: Radiance decode failed; trying generic backends",
                    extra={"asset_id": asset_id, "source_uri": source_uri},
                )
                backend = "vips"
                decode_info["backend"] = "vips"
                decode_info["radiance_fallback"] = True
            else:
                decode_info.update(radiance.info)
                decoded_image = _vips_from_array(
                    vips,
                    linear_to_srgb_u8(radiance.rgb, tone_map=tone_map, exposure=exposure),
                )

        if backend == "dpx" and decoded_image is None:
            try:
                dpx = decode_dpx(src_bytes)
            except DpxDecodeError as exc:
                raise UndecodableSourceError(
                    f"Could not decode DPX source {source_uri}: {exc}"
                ) from exc
            decode_info.update(dpx.info)
            if dpx.is_linear:
                pixels = linear_to_srgb_u8(
                    dpx.rgb, alpha=dpx.alpha, tone_map=tone_map, exposure=exposure
                )
            else:
                # Already display-referred: scale straight to 8-bit, no tone curve.
                pixels = display_referred_u8(dpx.rgb, dpx.alpha)
            decoded_image = _vips_from_array(vips, pixels)

        if backend == "raw":
            # LibRaw first for a proper demosaic; some TIFF-flavoured files merely
            # wear a RAW extension, so libvips remains the fallback.
            try:
                decoded_image = _decode_raw(vips, _load_rawpy(), src_bytes)
            except Exception as exc:  # noqa: BLE001 — fall back to libvips below
                log.warning(
                    "image-proxy: rawpy could not decode %s source; falling back to libvips",
                    source_ext,
                    extra={
                        "asset_id": asset_id,
                        "source_uri": source_uri,
                        "error": str(exc),
                    },
                )
                decode_info["raw_fallback"] = True

        if backend == "psd" and decoded_image is None:
            # psd-tools handles PSD *and* PSB; Pillow is the fallback because it
            # can still read version-1 PSD if psd-tools chokes on a file.
            try:
                psd = decode_psd(src_bytes)
            except PsdDecodeError as exc:
                log.warning(
                    "image-proxy: psd-tools could not decode source; trying Pillow",
                    extra={
                        "asset_id": asset_id,
                        "source_uri": source_uri,
                        "error": str(exc),
                    },
                )
                decode_info["psd_fallback"] = True
                try:
                    pillow = decode_with_pillow(src_bytes)
                except PillowDecodeError as pillow_exc:
                    raise UndecodableSourceError(
                        f"No decoder could read source {source_uri} "
                        f"(psd-tools: {exc}; Pillow: {pillow_exc})"
                    ) from pillow_exc
                decode_info["backend"] = "pillow"
                decode_info.update(pillow.info)
                decoded_image = _vips_from_array(vips, pillow.pixels)
            else:
                decode_info.update(psd.info)
                decoded_image = _vips_from_array(vips, psd.pixels)

        if backend == "pillow" and decoded_image is None:
            try:
                pillow = decode_with_pillow(src_bytes)
            except PillowDecodeError as exc:
                raise UndecodableSourceError(
                    f"Could not decode source {source_uri} with Pillow: {exc}"
                ) from exc
            decode_info.update(pillow.info)
            decoded_image = _vips_from_array(vips, pillow.pixels)

    # 3. Render the renditions: one proxy + the thumbnail ladder, all from
    #    the same decode.
    if decoded_image is not None:
        proxy_bytes, proxy_w, proxy_h = _render_webp_from_image(
            decoded_image, size=proxy_max, quality=quality
        )
        thumb_tiers = _render_thumbnail_ladder(
            lambda size, q, ll: _render_webp_from_image(
                decoded_image, size=size, quality=q, lossless=ll
            ),
            quality=quality,
            lossless=thumbnail_lossless,
        )
    else:
        # libvips shrink-on-load fast path. If libvips cannot open the source at
        # all, Pillow gets the last word before the node fails — the wheel's
        # loader set is lean, so this catches formats not on the routing list.
        try:
            proxy_bytes, proxy_w, proxy_h = _render_webp(
                vips, src_bytes, size=proxy_max, square=False, quality=quality
            )
            thumb_tiers = _render_thumbnail_ladder(
                lambda size, q, ll: _render_webp(
                    vips, src_bytes, size=size, square=False, quality=q, lossless=ll
                ),
                quality=quality,
                lossless=thumbnail_lossless,
            )
        except Exception as vips_exc:  # noqa: BLE001 — try Pillow before failing
            log.warning(
                "image-proxy: libvips could not decode source; trying Pillow",
                extra={
                    "asset_id": asset_id,
                    "source_uri": source_uri,
                    "error": str(vips_exc),
                },
            )
            try:
                pillow = decode_with_pillow(src_bytes)
            except PillowDecodeError as pillow_exc:
                raise UndecodableSourceError(
                    f"No decoder could read source {source_uri} "
                    f"(libvips: {vips_exc}; Pillow: {pillow_exc})"
                ) from pillow_exc
            decode_info["backend"] = "pillow"
            decode_info["vips_fallback"] = True
            decode_info.update(pillow.info)
            fallback_image = _vips_from_array(vips, pillow.pixels)
            proxy_bytes, proxy_w, proxy_h = _render_webp_from_image(
                fallback_image, size=proxy_max, quality=quality
            )
            thumb_tiers = _render_thumbnail_ladder(
                lambda size, q, ll: _render_webp_from_image(
                    fallback_image, size=size, quality=q, lossless=ll
                ),
                quality=quality,
                lossless=thumbnail_lossless,
            )

    # 4. Publish: stage each rendition in THIS step's folder, then copy to the
    #    Derived bucket (managed origin, tenant-scoped keys). The staged copies
    #    are what make these outputs inspectable in step evidence after the
    #    run; they expire with the 90-day execution lifecycle.
    #
    #    All ladder tiers share ONE representation id: they are the same
    #    rendition at different resolutions, and the frontend's srcset
    #    extractor walks every managed location of the thumbnail-purpose
    #    representation, keyed by the `{width}.webp` filename.
    proxy_rep = f"rep-{uuid.uuid4().hex[:8]}"
    thumb_rep = f"rep-{uuid.uuid4().hex[:8]}"
    proxy_key = _derived_key(tenant_id, asset_id, proxy_rep, "proxy.webp")

    proxy_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name="proxy.webp",
        body=proxy_bytes,
        content_type="image/webp",
        destination_uri=f"s3://{derived_bucket}/{proxy_key}",
    )

    thumb_components: list[dict[str, Any]] = []
    thumb_tier_facts: list[dict[str, Any]] = []
    for long_edge, tier_bytes, tier_w, tier_h in thumb_tiers:
        tier_name = f"{long_edge}.webp"
        tier_key = _derived_key(tenant_id, asset_id, thumb_rep, tier_name)
        tier_uri = ctx.s3.publish_managed_bytes(
            instance_id=ctx.instance_id,
            name=tier_name,
            body=tier_bytes,
            content_type="image/webp",
            destination_uri=f"s3://{derived_bucket}/{tier_key}",
        )
        thumb_components.append(
            {
                "kind": "image",
                "format": "webp",
                # The role IS the component identity: a component id derives from
                # (representation_id, role), so declaring one per tier is what makes a
                # re-run upsert each rung instead of duplicating the ladder. The
                # discriminator is the long edge, so `variant.400` and `variant.800`
                # are distinct components of one image_set representation.
                #
                # Required, not optional: only a single_file representation carrying
                # exactly one component may omit a role — every other structure
                # refuses rather than guessing. Emitting none meant the ladder could
                # not be registered at all.
                "role": f"variant.{long_edge}",
                "locations": [derived_location(tier_uri, bucket=derived_bucket)],
            }
        )
        thumb_tier_facts.append(
            {
                "long_edge": long_edge,
                "width": tier_w,
                "height": tier_h,
                "size_bytes": len(tier_bytes),
            }
        )

    # Largest tier's facts double as the representation-level dimensions so
    # existing consumers of `technical.width/height` keep meaning "the best
    # thumbnail we have".
    best = thumb_tier_facts[-1]

    proxy_component = {
        "uri": proxy_uri,
        "bucket": derived_bucket,
        "key": proxy_key,
        "origin": "managed",
        "components": [
            {
                "kind": "image",
                "format": "webp",
                "locations": [derived_location(proxy_uri, bucket=derived_bucket)],
            }
        ],
        "technical": {
            "mediaType": "image",
            "format": "webp",
            "width": proxy_w,
            "height": proxy_h,
            "size_bytes": len(proxy_bytes),
        },
    }
    thumbnail_output = {
        # Convenience uri = the largest tier (informational; registration and
        # the frontend consume `components`).
        "uri": f"s3://{derived_bucket}/{thumb_components[-1]['locations'][0]['key']}",
        "bucket": derived_bucket,
        "origin": "managed",
        "components": thumb_components,
        "technical": {
            "mediaType": "image",
            "format": "webp",
            "width": best["width"],
            "height": best["height"],
            "size_bytes": best["size_bytes"],
            "ladder": thumb_tier_facts,
        },
    }

    log.info(
        "IMAGE_PROXY_COMPLETED",
        extra={
            "journal_event": "IMAGE_PROXY_COMPLETED",
            "asset_id": asset_id,
            "proxy_uri": proxy_uri,
            "thumbnail_tiers": [t["long_edge"] for t in thumb_tier_facts],
            "decode_backend": decode_info.get("backend"),
            "exr_multipart": decode_info.get("exr_multipart"),
            "exr_deep": decode_info.get("exr_deep"),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # Forward the resolved source URI for composability in linear chains.
            "source_uri": source_uri,
            # Which backend read the source and what it found (multi-part/deep EXR,
            # DPX header facts, ...). Kept beside the components rather than inside
            # their `technical` so representation-register's contract is untouched.
            "source_decode": decode_info,
            "proxy": proxy_component,
            "thumbnail": thumbnail_output,
        }
    )
