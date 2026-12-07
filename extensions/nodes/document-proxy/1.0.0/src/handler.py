"""Document proxy pipeline node (PDF via pypdfium2 + Pillow).

Renders the **first page** of a source PDF into two standardized WebP
renditions:

* **preview** — longest side bounded by ``preview_max_dimension`` (aspect
  preserved) — the visual proxy for the asset detail screen.
* **thumbnail** — square, ``thumbnail_dimension`` px, cropped from the **top**
  of the page (horizontally centered) — for search cards.

Both are written to the managed **Derived bucket** with tenant-scoped,
identity-addressed keys (mirroring ``image-proxy``) and emitted as
ready-to-register managed components under ``output.preview`` /
``output.thumbnail`` for the downstream ``representation-register`` (derive)
nodes.

Source resolution: config ``source_uri`` (the author naming specific bytes, as on
every sibling proxy node) → an upstream ``data.pdf.uri`` → the run's resolved
SUBJECT (from the Asset Service).

The upstream ``data.pdf.uri`` step is this node's one addition to the shared
convention: it is the PDF ``office-to-pdf`` just produced, an execution-scoped
intermediate that nothing registers and no asset reference can name, so the office
pipeline chains ``office-to-pdf → document-proxy`` with no configuration. It sits
BELOW the explicit override, or an author setting ``source_uri`` to redirect an
office chain would be silently ignored.

Reading a location off the ingest payload is gone, as is the fabricated
canonical-bucket fallback.

pdfium + Pillow are provided by the container image (``pypdfium2`` bundles a
static libpdfium); rendering is indirected via :func:`_render_renditions` so
unit tests can inject fakes without the native libraries present.
"""

from __future__ import annotations

import logging
import os
import sys
import uuid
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

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from medialake_node_core.locations import derived_location  # noqa: E402

__all__ = ["handler", "MissingSourceError", "resolve_source_uri", "thumb_crop_box"]

logger = logging.getLogger(__name__)

DEFAULT_PREVIEW_MAX = 2048
DEFAULT_THUMB_DIM = 512
DEFAULT_QUALITY = 82
DEFAULT_RENDER_DPI = 144

#: Thumbnails are encoded LOSSLESSLY; the preview (the viewing proxy) is not.
#:
#: A thumbnail is what a reviewer judges the document by in the grid, so a
#: quantiser artefact there is indistinguishable from a defect in the page itself.
#: On rendered text and line art — which is most of what this node produces — lossy
#: WebP is also visibly the wrong tool: it rings around glyph edges, exactly where
#: legibility lives. The 2048 px preview stays lossy on purpose; lossless at that
#: size buys nothing a reader can use.
#:
#: This makes the ENCODE lossless. The downscale and the square crop before it are
#: not, and cannot be.
DEFAULT_THUMBNAIL_LOSSLESS = True

#: Pillow WebP ``method`` (0-6): compression effort, not fidelity. Under
#: ``lossless=True`` Pillow's ``quality`` argument ALSO means effort rather than
#: fidelity, which is a trap worth naming — passing the lossy default of 82 there
#: would silently ask for a cheaper search, not a better image. Setting ``method``
#: explicitly and omitting ``quality`` keeps the two ideas apart.
_LOSSLESS_METHOD = 6


class MissingSourceError(ValueError):
    """Raised when no source PDF URI can be resolved."""


# ---------------------------------------------------------------------------
# Rendering (indirected for testability)
# ---------------------------------------------------------------------------


def thumb_crop_box(width: int, height: int, thumb_dim: int) -> tuple[int, int, int, int]:
    """Crop box for the square thumbnail within a cover-fit resized page.

    *width*/*height* are the dimensions after cover-fit resizing (the short
    side already equals ``thumb_dim``). The crop is **top-anchored** and
    horizontally centered: documents read top-down, so page 1's identifying
    content (title, letterhead — sometimes the only ink on the page) lives at
    the top. A vertically centered crop discarded the top ~11% of a portrait
    Letter/A4 page, which deleted that content entirely and produced blank
    white thumbnails for sparse documents.
    """
    left = (width - thumb_dim) // 2
    return (left, 0, left + thumb_dim, thumb_dim)


def _render_renditions(
    pdf_bytes: bytes,
    *,
    preview_max: int,
    thumb_dim: int,
    quality: int,
    dpi: int,
    thumbnail_lossless: bool = DEFAULT_THUMBNAIL_LOSSLESS,
) -> tuple[bytes, int, int, bytes, int]:
    """Render page 1 of *pdf_bytes* to (preview_webp, w, h, thumb_webp, page_count).

    Isolated in one function so unit tests can monkeypatch it and run without
    pypdfium2 / Pillow installed.
    """
    import io  # noqa: PLC0415

    import pypdfium2 as pdfium  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        page_count = len(doc)
        if page_count == 0:
            raise ValueError("PDF has no pages.")
        page = doc[0]
        try:
            image = page.render(scale=dpi / 72.0).to_pil().convert("RGB")
        finally:
            page.close()
    finally:
        doc.close()

    # Preview — bound the longest side, never upscale.
    preview = image.copy()
    preview.thumbnail((preview_max, preview_max), Image.LANCZOS)
    preview_buf = io.BytesIO()
    preview.save(preview_buf, format="WEBP", quality=quality)

    # Thumbnail — cover-fit then top-anchored square crop (see thumb_crop_box).
    ratio = max(thumb_dim / image.width, thumb_dim / image.height)
    resized = image.resize(
        (max(1, round(image.width * ratio)), max(1, round(image.height * ratio))),
        Image.LANCZOS,
    )
    thumb = resized.crop(thumb_crop_box(resized.width, resized.height, thumb_dim))
    thumb_buf = io.BytesIO()
    if thumbnail_lossless:
        thumb.save(thumb_buf, format="WEBP", lossless=True, method=_LOSSLESS_METHOD)
    else:
        thumb.save(thumb_buf, format="WEBP", quality=quality)

    return (
        preview_buf.getvalue(),
        preview.width,
        preview.height,
        thumb_buf.getvalue(),
        page_count,
    )


# ---------------------------------------------------------------------------
# S3 URI helpers + robust source resolution (parity with image-proxy)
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
    """Resolve the source PDF ``s3://`` URI.

    Priority:

    1. An explicit config ``source_uri`` — the author pointing at specific bytes.
       Outranks the upstream PDF so an override actually overrides.
    2. An upstream ``data.pdf.uri`` — the PDF ``office-to-pdf`` just produced, so
       ``office-to-pdf → document-proxy`` chains with no configuration. That PDF is
       an execution-scoped intermediate the Asset Service knows nothing about.
    3. The middleware-resolved SUBJECT (``ctx.subject``), selected by the Asset
       Service against this node's declared ``accepts``.
    4. A direct resolve for an explicit config ``asset_id`` that is not the run's
       subject.

    What is deliberately NOT here any more: reading a location off the upstream
    payload (``detail.uri`` / ``location.uri`` / ``s3_uri`` / ``bucket``+``key``).
    A URI on an event is a cached authorization and storage decision — it goes
    stale, it encodes a storage class that may since have become Glacier, and it is
    only present at all when the trigger happened to be an ingest. Two pipelines
    differing only in their trigger behaved differently for exactly that reason.
    The subject is a reference; the location is derived from it, here, now.
    """
    # An upstream office-to-pdf handed us the PDF it just rendered. This is an
    # execution-scoped INTERMEDIATE, not an asset representation — nothing has
    # registered it and nothing will — so the Asset Service cannot resolve it and a
    # named upstream field is the only way to reach it.
    #
    # It is a SINGLE named field from a known producer, which is the distinction
    # that matters: naming `data.pdf.uri` says "the PDF the previous step made".
    # The chain this replaced also probed detail.uri / location.uri / s3_uri /
    # bucket+key, which said "any location-shaped thing on the payload" — and that
    # is what silently read the wrong object when the trigger shape changed.
    # An explicit config source_uri outranks everything, including the upstream PDF:
    # it is the author naming specific bytes, and it is the precedence every sibling
    # proxy node uses. Ordering the upstream field first made this node the lone
    # exception, so an author who set source_uri to override an office chain was
    # silently ignored.
    configured = config.get("source_uri")
    if isinstance(configured, str) and configured.strip():
        if not configured.startswith("s3://"):
            raise ValueError(f"Configured source_uri must be an s3:// URI: {configured}")
        return configured

    upstream_pdf = data.get("pdf")
    if isinstance(upstream_pdf, dict):
        pdf_uri = upstream_pdf.get("uri")
        if isinstance(pdf_uri, str) and pdf_uri.startswith("s3://"):
            return pdf_uri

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
    """Tenant-first, identity-addressed Derived key (parity with ``image-proxy``)."""
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/v1/{filename}"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Render + persist a first-page preview and thumbnail for the source PDF.

    Returns:
        NodeOutput whose ``data`` carries ``preview`` and ``thumbnail`` managed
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

    preview_max = int(config.get("preview_max_dimension") or DEFAULT_PREVIEW_MAX)
    thumb_dim = int(config.get("thumbnail_dimension") or DEFAULT_THUMB_DIM)
    quality = int(config.get("output_quality") or DEFAULT_QUALITY)
    dpi = int(config.get("render_dpi") or DEFAULT_RENDER_DPI)

    # `output_quality` governs the PREVIEW only; the thumbnail is lossless. Read with
    # an explicit `is None` test, because `False` is a meaningful value here and
    # `config.get(...) or True` would silently ignore an opt-out.
    _lossless_cfg = config.get("thumbnail_lossless")
    thumbnail_lossless = (
        DEFAULT_THUMBNAIL_LOSSLESS if _lossless_cfg is None else bool(_lossless_cfg)
    )

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

    log.info(
        "document-proxy: rendering first-page preview + thumbnail",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "preview_max": preview_max,
            "thumbnail_dim": thumb_dim,
            "render_dpi": dpi,
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 1. Fetch source bytes.
    src_obj = ctx.s3.client.get_object(Bucket=src_bucket, Key=src_key)
    src_bytes = src_obj["Body"].read()

    # 2. Render page 1 into both renditions.
    preview_bytes, preview_w, preview_h, thumb_bytes, page_count = _render_renditions(
        src_bytes,
        preview_max=preview_max,
        thumb_dim=thumb_dim,
        quality=quality,
        dpi=dpi,
        thumbnail_lossless=thumbnail_lossless,
    )

    # 3. Publish both: stage each in THIS step's folder, then copy to the
    #    Derived bucket (managed origin, tenant-scoped keys). The staged copies
    #    are what make these outputs inspectable in step evidence after the
    #    run; they expire with the 90-day execution lifecycle.
    preview_rep = f"rep-{uuid.uuid4().hex[:8]}"
    thumb_rep = f"rep-{uuid.uuid4().hex[:8]}"
    preview_key = _derived_key(tenant_id, asset_id, preview_rep, "preview.webp")
    thumb_key = _derived_key(tenant_id, asset_id, thumb_rep, "thumbnail.webp")

    preview_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name="preview.webp",
        body=preview_bytes,
        content_type="image/webp",
        destination_uri=f"s3://{derived_bucket}/{preview_key}",
    )
    thumb_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name="thumbnail.webp",
        body=thumb_bytes,
        content_type="image/webp",
        destination_uri=f"s3://{derived_bucket}/{thumb_key}",
    )

    def _component(uri: str, key: str, width: int, height: int, size_bytes: int) -> dict[str, Any]:
        return {
            "uri": uri,
            "bucket": derived_bucket,
            "key": key,
            "origin": "managed",
            "components": [
                {
                    "kind": "image",
                    "format": "webp",
                    "locations": [derived_location(uri, bucket=derived_bucket)],
                }
            ],
            "technical": {
                "mediaType": "image",
                "format": "webp",
                "width": width,
                "height": height,
                "size_bytes": size_bytes,
                "page_count": page_count,
            },
        }

    log.info(
        "DOCUMENT_PROXY_COMPLETED",
        extra={
            "journal_event": "DOCUMENT_PROXY_COMPLETED",
            "asset_id": asset_id,
            "preview_uri": preview_uri,
            "thumbnail_uri": thumb_uri,
            "page_count": page_count,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # Forward the resolved source URI for composability in linear chains.
            "source_uri": source_uri,
            "page_count": page_count,
            "preview": _component(
                preview_uri, preview_key, preview_w, preview_h, len(preview_bytes)
            ),
            "thumbnail": _component(thumb_uri, thumb_key, thumb_dim, thumb_dim, len(thumb_bytes)),
        }
    )
