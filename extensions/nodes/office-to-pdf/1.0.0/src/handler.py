"""Office-to-PDF pipeline node (LibreOffice headless).

Converts a source office document (DOC/DOCX, XLS/XLSX, PPT/PPTX, ODT/ODS/ODP,
RTF, ...) to **PDF** via ``soffice --headless --convert-to pdf``.

The PDF is written to the managed **Derived bucket** with a tenant-scoped,
identity-addressed key (mirroring ``image-proxy``) and emitted as a
ready-to-register managed component under ``output.pdf`` for the downstream
``representation-register`` (derive) node. ``document-proxy`` chains after this
node automatically (it consumes ``output.pdf.uri`` as its source).

Source resolution: config ``source_uri`` (an explicit override, typically an
execution-scoped intermediate an upstream node wrote) → the run's resolved SUBJECT,
which the middleware obtained from the Asset Service against this node's declared
``consumes.accepts``. Reading a location off the upstream payload is GONE, as is the
fabricated canonical-bucket path. A URI on an event is a cached authorization and
storage decision: it goes stale, it encodes a storage class that may since have
become Glacier, and it is only present at all when the trigger happened to be an
ingest — which is why two pipelines differing only in their trigger behaved
differently. The subject is a reference; the location is derived from it at use.

LibreOffice is provided by the container image; the conversion subprocess is
indirected via :func:`_run_soffice` so unit tests can inject a fake without the
binary present.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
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

__all__ = ["handler", "MissingSourceError", "resolve_source_uri"]

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 480

# Formats LibreOffice converts reliably in headless mode.
SUPPORTED_EXTENSIONS = {
    "doc",
    "docx",
    "xls",
    "xlsx",
    "ppt",
    "pptx",
    "odt",
    "ods",
    "odp",
    "rtf",
    "txt",
    "csv",
}


class MissingSourceError(ValueError):
    """Raised when no source document URI can be resolved."""


# ---------------------------------------------------------------------------
# LibreOffice invocation (indirected for testability)
# ---------------------------------------------------------------------------


def _run_soffice(args: list[str], *, timeout: int) -> subprocess.CompletedProcess:
    """Run soffice (indirected so unit tests can inject a fake)."""
    return subprocess.run(  # noqa: S603
        args, capture_output=True, text=True, check=False, timeout=timeout
    )


def _convert_to_pdf(src_path: str, out_dir: str, *, timeout: int) -> str:
    """Convert *src_path* to PDF under *out_dir*; return the PDF path.

    Raises:
        RuntimeError: When soffice exits non-zero or produces no PDF.
    """
    args = [
        "soffice",
        "--headless",
        "--norestore",
        "--nolockcheck",
        "--nodefault",
        "--convert-to",
        "pdf",
        "--outdir",
        out_dir,
        src_path,
    ]
    result = _run_soffice(args, timeout=timeout)
    if result.returncode != 0:
        tail = ((result.stderr or "") + (result.stdout or ""))[-2000:]
        raise RuntimeError(f"LibreOffice conversion failed (exit {result.returncode}): {tail}")

    stem = os.path.splitext(os.path.basename(src_path))[0]
    pdf_path = os.path.join(out_dir, f"{stem}.pdf")
    if not os.path.isfile(pdf_path):
        produced = os.listdir(out_dir)
        raise RuntimeError(
            f"LibreOffice reported success but produced no PDF at {pdf_path} "
            f"(outdir contents: {produced})."
        )
    return pdf_path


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
    """Resolve the source office document ``s3://`` URI.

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
    """Tenant-first, identity-addressed Derived key (parity with ``image-proxy``)."""
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/v1/{filename}"


def _source_extension(key: str) -> str:
    filename = key.rsplit("/", 1)[-1]
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Convert the source office document to PDF and persist it.

    Returns:
        NodeOutput whose ``data`` carries a ``pdf`` managed component (ready
        for representation-register and for chaining into document-proxy),
        plus ``asset_id`` and the forwarded ``source_uri``.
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
    ext = _source_extension(src_key)
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"Unsupported office source format .{ext or '?'}. Supported: "
            f"{', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )

    timeout = int(config.get("conversion_timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured (ctx.derived_bucket empty)")

    log.info(
        "office-to-pdf: converting via LibreOffice headless",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "source_format": ext,
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    with tempfile.TemporaryDirectory(prefix="office-to-pdf-") as workdir:
        # 1. Fetch source bytes to local disk (soffice needs a real file).
        src_path = os.path.join(workdir, f"source.{ext}")
        ctx.s3.client.download_file(src_bucket, src_key, src_path)

        # 2. Convert to PDF.
        out_dir = os.path.join(workdir, "out")
        os.makedirs(out_dir, exist_ok=True)
        pdf_path = _convert_to_pdf(src_path, out_dir, timeout=timeout)
        with open(pdf_path, "rb") as f:
            pdf_bytes = f.read()

    # 3. Publish the PDF: stage it in THIS step's folder, then copy it to the
    #    Derived bucket (managed origin, tenant key). The staged copy is what
    #    makes the output inspectable in step evidence after the run; it
    #    expires with the 90-day execution lifecycle.
    pdf_rep = f"rep-{uuid.uuid4().hex[:8]}"
    pdf_key = _derived_key(tenant_id, asset_id, pdf_rep, "document.pdf")
    pdf_uri = ctx.s3.publish_managed_bytes(
        instance_id=ctx.instance_id,
        name="document.pdf",
        body=pdf_bytes,
        content_type="application/pdf",
        destination_uri=f"s3://{derived_bucket}/{pdf_key}",
    )

    pdf_component = {
        "uri": pdf_uri,
        "bucket": derived_bucket,
        "key": pdf_key,
        "origin": "managed",
        "components": [
            {
                "kind": "document",
                "format": "pdf",
                "locations": [derived_location(pdf_uri, bucket=derived_bucket)],
            }
        ],
        "technical": {
            "mediaType": "document",
            "format": "pdf",
            "source_format": ext,
            "size_bytes": len(pdf_bytes),
        },
    }

    log.info(
        "OFFICE_TO_PDF_COMPLETED",
        extra={
            "journal_event": "OFFICE_TO_PDF_COMPLETED",
            "asset_id": asset_id,
            "pdf_uri": pdf_uri,
            "source_format": ext,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # Forward the resolved source URI for composability in linear chains.
            "source_uri": source_uri,
            "pdf": pdf_component,
        }
    )
