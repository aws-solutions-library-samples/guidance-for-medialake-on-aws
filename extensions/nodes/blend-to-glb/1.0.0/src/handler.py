"""Blend-to-GLB pipeline node (headless Blender).

Converts a source Blender scene (``.blend``) to **GLB** (binary glTF 2.0) via
``blender --background --python export_glb.py`` and writes the result as an
execution-scoped **intermediate artifact** (not a Derived-bucket rendition):
the downstream ``model-proxy`` node consumes it (``output.source_uri``),
normalizes it, and produces the registered viewing_proxy GLB + thumbnail —
exactly like the office-to-pdf → document-proxy chain.

Source resolution: config ``source_uri`` (an explicit override, typically an
execution-scoped intermediate an upstream node wrote) → the run's resolved SUBJECT,
which the middleware obtained from the Asset Service against this node's declared
``consumes.accepts``. Reading a location off the upstream payload is GONE, as is the
fabricated canonical-bucket path. A URI on an event is a cached authorization and
storage decision: it goes stale, it encodes a storage class that may since have
become Glacier, and it is only present at all when the trigger happened to be an
ingest — which is why two pipelines differing only in their trigger behaved
differently. The subject is a reference; the location is derived from it at use.

Blender is provided by the container image (GPL binary, invoked as a separate
subprocess — see the Dockerfile licensing note); the conversion subprocess is
indirected via :func:`_run_blender` so unit tests can inject a fake without
the binary present.
"""

from __future__ import annotations

import logging
import os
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

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler", "MissingSourceError", "resolve_source_uri"]

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 720

#: Path of the Blender-side export script, shipped alongside this handler.
_EXPORT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "export_glb.py")


class MissingSourceError(ValueError):
    """Raised when no source .blend URI can be resolved."""


# ---------------------------------------------------------------------------
# Blender invocation (indirected for testability)
# ---------------------------------------------------------------------------


def _run_blender(args: list[str], *, timeout: int) -> subprocess.CompletedProcess:
    """Run blender (indirected so unit tests can inject a fake)."""
    return subprocess.run(  # noqa: S603
        args, capture_output=True, text=True, check=False, timeout=timeout
    )


def _convert_to_glb(src_path: str, out_path: str, *, timeout: int) -> None:
    """Convert *src_path* (.blend) to a GLB at *out_path*.

    Raises:
        RuntimeError: When blender exits non-zero or produces no GLB.
    """
    args = [
        "blender",
        "--background",
        "--factory-startup",  # ignore user prefs/addons — deterministic export
        src_path,
        "--python",
        _EXPORT_SCRIPT,
        "--",
        out_path,
    ]
    result = _run_blender(args, timeout=timeout)
    if result.returncode != 0:
        tail = ((result.stderr or "") + (result.stdout or ""))[-2000:]
        raise RuntimeError(f"Blender conversion failed (exit {result.returncode}): {tail}")
    if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        tail = ((result.stderr or "") + (result.stdout or ""))[-2000:]
        raise RuntimeError(f"Blender reported success but produced no GLB at {out_path}: {tail}")


# ---------------------------------------------------------------------------
# S3 URI helpers + robust source resolution (parity with office-to-pdf)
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
    """Resolve the source .blend scene ``s3://`` URI.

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


def _source_extension(key: str) -> str:
    filename = key.rsplit("/", 1)[-1]
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Convert the source .blend to GLB and persist it as an execution artifact.

    Returns:
        NodeOutput whose ``data`` forwards ``asset_id`` plus ``source_uri``
        pointing at the converted GLB — the exact contract the downstream
        ``model-proxy`` node resolves its source from (it then produces and
        registers the normalized viewing_proxy GLB + thumbnail).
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
    if ext != "blend":
        raise ValueError(
            f"Unsupported source format .{ext or '?'} — blend-to-glb converts "
            f"Blender .blend scenes only."
        )

    timeout = int(config.get("conversion_timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)

    log.info(
        "blend-to-glb: converting via headless Blender",
        extra={
            "asset_id": asset_id,
            "source_uri": source_uri,
            "tenant_id": tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    with tempfile.TemporaryDirectory(prefix="blend-to-glb-") as workdir:
        # 1. Fetch source bytes to local disk (blender needs a real file).
        src_path = os.path.join(workdir, "source.blend")
        ctx.s3.client.download_file(src_bucket, src_key, src_path)

        # 2. Convert to GLB via headless Blender.
        out_path = os.path.join(workdir, "model.glb")
        _convert_to_glb(src_path, out_path, timeout=timeout)
        with open(out_path, "rb") as f:
            glb_bytes = f.read()

    # 3. Persist as an execution-scoped intermediate artifact (NOT a Derived
    #    rendition — model-proxy downstream produces the registered proxy).
    glb_uri = ctx.s3.node_artifact_uri(ctx.instance_id, "converted.glb")
    ctx.s3.put_bytes(glb_uri, glb_bytes, "model/gltf-binary")

    log.info(
        "BLEND_TO_GLB_COMPLETED",
        extra={
            "journal_event": "BLEND_TO_GLB_COMPLETED",
            "asset_id": asset_id,
            "glb_uri": glb_uri,
            "glb_size_bytes": len(glb_bytes),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            # The converted GLB — downstream model-proxy resolves this as its
            # source (data.source_uri) and takes it from there.
            "source_uri": glb_uri,
            # The original .blend for traceability / other consumers.
            "blend_source_uri": source_uri,
            "glb": {
                "uri": glb_uri,
                "size_bytes": len(glb_bytes),
                "format": "glb",
            },
        }
    )
