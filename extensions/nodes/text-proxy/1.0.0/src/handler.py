"""Text proxy pipeline node (verbatim text proxy + rendered WebP thumbnail).

Publishes a plain-text source (txt, markdown, csv, html, xml, json, captions)
as a viewable asset:

* **proxy** — the source bytes copied VERBATIM to the managed Derived bucket.
  Text needs no transcoding: the proxy IS the document, and the asset-detail
  text viewer fetches and renders it (markdown formatted, JSON pretty-printed,
  CSV as a table). Copied rather than served from the connector location
  because only managed bytes ride the ``/media/proxy/*`` CloudFront behavior —
  a connector original is never served to viewers.
* **thumbnail** — a square WebP rendering of the first lines of the document
  (top-anchored, like ``document-proxy``'s page-one crop: text reads top-down,
  so the identifying content lives at the top) — for search cards.

Both are emitted as ready-to-register managed components under
``output.proxy`` / ``output.thumbnail`` for the downstream
``representation-register`` (derive) nodes.

Source resolution: config ``source_uri`` (the author naming specific bytes, as
on every sibling proxy node) → the run's resolved SUBJECT (from the Asset
Service). There is no upstream-intermediate step here (unlike
``document-proxy``'s ``data.pdf.uri``): no shipped node produces an
execution-scoped text intermediate for this node to consume.

Binary bytes are refused rather than proxied: a mis-classified object rendered
as text is mojibake presented as the asset's content, which is worse than an
honest failure. The guard is a null-byte / non-printable-ratio check on the
head of the object, not a full decode — the copy itself is byte-verbatim.

Pillow (thumbnail encode) is provided by the container image; rendering is
indirected via :func:`_render_thumbnail` so unit tests can inject fakes
without the native libraries present.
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

__all__ = [
    "handler",
    "MissingSourceError",
    "NotTextError",
    "SourceTooLargeError",
    "resolve_source_uri",
    "normalized_format",
    "looks_binary",
]

logger = logging.getLogger(__name__)

DEFAULT_THUMB_DIM = 512
DEFAULT_THUMB_LINES = 28
#: Refuse sources above this size (bytes). A viewing proxy is fetched whole by
#: the browser text viewer, so "large" here means "unusable in the UI", not a
#: storage concern. 25 MiB of text is ~5 million words — beyond it the honest
#: answer is the fallback download card, not a proxy.
DEFAULT_MAX_SOURCE_BYTES = 25 * 1024 * 1024

#: Thumbnails are encoded LOSSLESSLY — same reasoning as ``document-proxy``:
#: the rendition is rendered text and line art, exactly where lossy WebP rings,
#: and a quantiser artefact in a grid card is indistinguishable from a defect
#: in the asset itself.
_LOSSLESS_METHOD = 6

#: Head sample inspected by the binary guard.
_SNIFF_BYTES = 8192
#: Above this ratio of non-printable bytes in the sample, the object is not
#: text. Conservative: real prose in any UTF-8 language sits far below it.
_BINARY_RATIO = 0.30

#: Normalized format → served Content-Type. The format axis is open
#: vocabulary; anything unrecognised serves as text/plain, which every
#: consumer here can render.
#:
#: SECURITY: markup formats (html, xml, ttml, dfxp) are deliberately served as
#: ``text/plain``, NOT their native types. Proxy objects are served from the
#: ``/media/proxy/*`` behavior on the SAME CloudFront origin as the SPA — a
#: tenant-supplied ``evil.html`` stored as ``text/html`` (or an XML type, which
#: browsers will execute embedded XHTML script from) would execute on the app
#: origin with the media-session cookie present: stored XSS. The asset-detail
#: viewer renders these formats as SOURCE anyway, so nothing is lost; a direct
#: fetch of the proxy URL shows inert text instead of a document the browser
#: interprets.
_CONTENT_TYPES = {
    "txt": "text/plain; charset=utf-8",
    "text": "text/plain; charset=utf-8",
    "plain": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "markdown": "text/markdown; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "html": "text/plain; charset=utf-8",
    "xml": "text/plain; charset=utf-8",
    "json": "application/json",
    "jsonl": "application/x-ndjson",
    "ndjson": "application/x-ndjson",
    "vtt": "text/vtt; charset=utf-8",
    "srt": "application/x-subrip",
    "ttml": "text/plain; charset=utf-8",
    "dfxp": "text/plain; charset=utf-8",
    "scc": "text/plain; charset=utf-8",
    "smi": "text/plain; charset=utf-8",
    # 3.2.0 subtitle formats. itt is a TTML (XML) profile -> inert like ttml/dfxp.
    "itt": "text/plain; charset=utf-8",
    "sbv": "text/plain; charset=utf-8",
    "lrc": "text/plain; charset=utf-8",
    "ass": "text/plain; charset=utf-8",
    "ssa": "text/plain; charset=utf-8",
    "sub": "text/plain; charset=utf-8",
}

#: Wire-format aliases → the canonical format the frontend viewer routes on.
#: The connector's format axis is the MIME subtype TAIL when content detection
#: resolved one ("plain", "markdown"), and the file extension when it did not
#: ("txt", "md") — both spellings arrive in practice, so both normalize.
_FORMAT_ALIASES = {
    "plain": "txt",
    "text": "txt",
    "markdown": "md",
    "x-markdown": "md",
    "ndjson": "jsonl",
}


class MissingSourceError(ValueError):
    """Raised when no source text URI can be resolved."""


class NotTextError(ValueError):
    """Raised when the source bytes fail the binary guard."""


class SourceTooLargeError(ValueError):
    """Raised when the source exceeds the configured size ceiling."""


# ---------------------------------------------------------------------------
# Format + binary detection
# ---------------------------------------------------------------------------


def normalized_format(config: dict[str, Any], source_uri: str) -> str:
    """The canonical text format for the proxy component.

    Priority: explicit config ``format`` → the source key's extension →
    ``"txt"``. Normalized through :data:`_FORMAT_ALIASES` so the registered
    component carries the spelling the frontend viewer routes on (``md``, not
    ``markdown``; ``txt``, not ``plain``).
    """
    configured = str(config.get("format") or "").strip().lower()
    # An unresolved template variable ("{{nodes...}}") must not become part of
    # the Derived key / component format — fall through to the extension.
    if configured and "{{" not in configured:
        return _FORMAT_ALIASES.get(configured, configured)
    filename = source_uri.rsplit("/", 1)[-1]
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext:
        return _FORMAT_ALIASES.get(ext, ext)
    return "txt"


def looks_binary(sample: bytes) -> bool:
    """Whether *sample* (the head of the object) is binary rather than text.

    A NUL byte is decisive — no text encoding this node serves produces one.
    Otherwise count bytes outside the printable-or-whitespace range; real text
    in any UTF-8 language sits far below :data:`_BINARY_RATIO` because UTF-8
    continuation bytes are ≥ 0x80 and those are allowed.
    """
    if not sample:
        return False
    if b"\x00" in sample:
        return True
    suspect = sum(1 for b in sample if b < 0x09 or (0x0E <= b < 0x20) or b == 0x7F)
    return (suspect / len(sample)) > _BINARY_RATIO


def _decode_for_render(raw: bytes) -> str:
    """Decode *raw* for the thumbnail render only — the proxy copy is verbatim.

    UTF-8 (BOM tolerated) first; latin-1 as the total fallback so the render
    never fails on a legacy encoding the binary guard already accepted.
    """
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


# ---------------------------------------------------------------------------
# Thumbnail rendering (indirected for testability)
# ---------------------------------------------------------------------------


def _render_thumbnail(text: str, *, thumb_dim: int, max_lines: int) -> bytes:
    """Render the first *max_lines* of *text* onto a square WebP thumbnail.

    Isolated in one function so unit tests can monkeypatch it and run without
    Pillow installed. Drawn at 2x and downscaled for crisp glyph edges.
    """
    import io  # noqa: PLC0415

    from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415

    scale = 2
    canvas = thumb_dim * scale
    margin = 24 * scale
    font_size = 13 * scale

    font = None
    for candidate in (
        "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono.ttf",
        "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ):
        try:
            font = ImageFont.truetype(candidate, font_size)
            break
        except OSError:
            continue
    if font is None:
        # Pillow ≥ 10.1 embeds a scalable default face; size keeps the layout.
        font = ImageFont.load_default(size=font_size)

    image = Image.new("RGB", (canvas, canvas), "#ffffff")
    draw = ImageDraw.Draw(image)

    line_height = int(font_size * 1.45)
    y = margin
    for line in text.splitlines()[:max_lines]:
        if y > canvas - margin:
            break
        # Tabs render as spaces; the thumbnail is a look, not an editor.
        draw.text((margin, y), line.replace("\t", "    ")[:220], fill="#1f2430", font=font)
        y += line_height

    image = image.resize((thumb_dim, thumb_dim), Image.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="WEBP", lossless=True, method=_LOSSLESS_METHOD)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# S3 URI helpers + source resolution (parity with document-proxy)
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

    Same contract as ``document-proxy``: last resort behind config and payload,
    and only a SINGLE subject is used — several means the run fans out and this
    node cannot know which one it is for.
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


#: What this node reads. Mirrored in the manifest as ``consumes.accepts``.
SOURCE_ACCEPTS = ("source/original",)


def resolve_source_uri(
    config: dict[str, Any],
    asset_id: str | None,
    tenant_id: str,
    *,
    ctx: Any = None,
) -> str:
    """Resolve the source text ``s3://`` URI.

    Priority (the shared sibling-proxy convention, minus the upstream
    intermediate ``document-proxy`` alone needs):

    1. An explicit config ``source_uri`` — the author pointing at specific bytes.
    2. The middleware-resolved SUBJECT (``ctx.subject``), selected by the Asset
       Service against this node's declared ``accepts``.
    3. A direct resolve for an explicit config ``asset_id`` that is not the
       run's subject.

    Deliberately does NOT read a location off the upstream payload — a URI on
    an event is a cached authorization and storage decision that goes stale
    (see ``document-proxy``'s docstring for the full account).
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
        "explicit 'source_uri' was configured. This node does not read a location off the "
        "upstream payload. Register the source representation, or set 'source_uri' explicitly."
    )


def _derived_key(tenant_id: str, asset_id: str, representation_id: str, filename: str) -> str:
    """Tenant-first, identity-addressed Derived key (parity with ``image-proxy``)."""
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/v1/{filename}"


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Copy the source text as a managed proxy and render a WebP thumbnail.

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

    source_uri = resolve_source_uri(config, asset_id, tenant_id, ctx=ctx)
    src_bucket, src_key = _parse_s3_uri(source_uri)

    thumb_dim = int(config.get("thumbnail_dimension") or DEFAULT_THUMB_DIM)
    thumb_lines = int(config.get("thumbnail_lines") or DEFAULT_THUMB_LINES)
    max_bytes = int(config.get("max_source_bytes") or DEFAULT_MAX_SOURCE_BYTES)
    fmt = normalized_format(config, source_uri)
    content_type = _CONTENT_TYPES.get(fmt, "text/plain; charset=utf-8")

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

    log.info(
        "text-proxy: publishing text proxy + thumbnail",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "format": fmt,
            "thumbnail_dim": thumb_dim,
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 1. Fetch source bytes, size-guarded BEFORE the read: a text proxy the
    #    browser cannot reasonably fetch whole is not a proxy, and streaming
    #    gigabytes into a Lambda to find that out is the expensive way.
    head = ctx.s3.client.head_object(Bucket=src_bucket, Key=src_key)
    size_bytes = int(head.get("ContentLength") or 0)
    if size_bytes > max_bytes:
        raise SourceTooLargeError(
            f"Source is {size_bytes} bytes; the ceiling for a text viewing proxy is "
            f"{max_bytes}. Raise 'max_source_bytes' only if the viewer can hold it."
        )

    src_obj = ctx.s3.client.get_object(Bucket=src_bucket, Key=src_key)
    src_bytes = src_obj["Body"].read()

    # 2. Binary guard — refuse to present mojibake as the asset's content.
    if looks_binary(src_bytes[:_SNIFF_BYTES]):
        raise NotTextError(
            f"Source {source_uri} does not look like text (binary guard). "
            "A mis-classified object rendered as text is worse than an honest failure."
        )

    # 3. Thumbnail render (decode is render-only; the proxy copy is verbatim).
    text = _decode_for_render(src_bytes)
    line_count = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    thumb_bytes = _render_thumbnail(text, thumb_dim=thumb_dim, max_lines=thumb_lines)

    # 4. Publish both: stage in THIS step's folder, then copy to the Derived
    #    bucket (managed origin, tenant-scoped keys) — the shared essence
    #    publication path (see publish_managed_bytes).
    proxy_rep = f"rep-{uuid.uuid4().hex[:8]}"
    thumb_rep = f"rep-{uuid.uuid4().hex[:8]}"
    proxy_key = _derived_key(tenant_id, asset_id, proxy_rep, f"proxy.{fmt}")
    thumb_key = _derived_key(tenant_id, asset_id, thumb_rep, "thumbnail.webp")

    proxy_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name=f"proxy.{fmt}",
        body=src_bytes,
        content_type=content_type,
        destination_uri=f"s3://{derived_bucket}/{proxy_key}",
    )
    thumb_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name="thumbnail.webp",
        body=thumb_bytes,
        content_type="image/webp",
        destination_uri=f"s3://{derived_bucket}/{thumb_key}",
    )

    proxy_component = {
        "uri": proxy_uri,
        "bucket": derived_bucket,
        "key": proxy_key,
        "origin": "managed",
        "components": [
            {
                "kind": "text",
                "format": fmt,
                "locations": [derived_location(proxy_uri, bucket=derived_bucket)],
            }
        ],
        "technical": {
            "mediaType": "document",
            "format": fmt,
            "size_bytes": len(src_bytes),
            "line_count": line_count,
        },
    }
    thumbnail_component = {
        "uri": thumb_uri,
        "bucket": derived_bucket,
        "key": thumb_key,
        "origin": "managed",
        "components": [
            {
                "kind": "image",
                "format": "webp",
                "locations": [derived_location(thumb_uri, bucket=derived_bucket)],
            }
        ],
        "technical": {
            "mediaType": "image",
            "format": "webp",
            "width": thumb_dim,
            "height": thumb_dim,
            "size_bytes": len(thumb_bytes),
        },
    }

    log.info(
        "TEXT_PROXY_COMPLETED",
        extra={
            "journal_event": "TEXT_PROXY_COMPLETED",
            "asset_id": asset_id,
            "proxy_uri": proxy_uri,
            "thumbnail_uri": thumb_uri,
            "format": fmt,
            "line_count": line_count,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # Forward the resolved source URI for composability in linear chains.
            "source_uri": source_uri,
            "format": fmt,
            "line_count": line_count,
            "proxy": proxy_component,
            "thumbnail": thumbnail_component,
        }
    )
