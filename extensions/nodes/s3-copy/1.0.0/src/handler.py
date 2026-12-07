"""Main handler for the s3-copy pipeline node (1.2.0 — object + prefix modes).

1.2.0 adds object-mode shaping knobs so non-proxy artifacts (the full-length
audio stem first) can be copied without masquerading as ``proxy.mp4``:
``destFilename`` (destination filename), ``componentKind`` (``video`` |
``audio`` | ``image``), ``componentFormat``, and ``technicalRef`` (which upstream
field to forward as ``technical``). All default to 1.1.0 behavior.

``componentKind``/``componentFormat`` are INFERRED from ``contentType`` when not
set explicitly, and are rejected when they contradict either ``contentType`` or
the ``destFilename`` extension. Before that, the knobs defaulted to ``video``/
``mp4`` unconditionally, so a caller that declared ``contentType: image/jpeg``
and left the rest alone — the video pipeline's poster frame — registered a JPEG
as ``kind=video, format=mp4`` at a key named ``proxy.mp4``. It rendered, because
Content-Type was right; everything keying on extension or format did not.

Copies an upstream S3 object (typically the MediaConvert transcode output that
lands in the connector bucket) into the **managed Derived bucket** and emits a
ready-to-register managed component for the downstream ``representation-register``
(derive) node.

1.1.0 adds **prefix mode** (``copyMode: "prefix"``): every object under the
source prefix is copied to the Derived destination with its key RELATIVE to
the source prefix preserved. This is what moves a MediaConvert frame sequence
plus its generated WebVTT scrub index into the managed plane in one step —
the VTT's prefix-relative cue URLs stay resolvable at the destination, and
the synthesized component list is VTT-first so the resolver's primary
component (``components[0]``) is the playable track.

Why this node exists
--------------------
In the always-transcode Default Video Pipeline the ``viewing_proxy`` must be a
managed-origin representation in the Derived bucket (served via CloudFront).
``mediaconvert-proxy-finalize`` now only validates the job and emits the
transcode output location + technical metadata; this node performs the
connector → Derived copy and produces the ``origin="managed"`` component that
``representation-register`` registers.

Output contract
---------------
The node returns ``NodeOutput`` whose ``data`` contains:

* ``copied`` — the destination managed location plus a ready-to-register
  component::

      {
        "uri": "s3://<derived>/<key>",
        "bucket": "<derived>",
        "key": "<key>",
        "origin": "managed",
        "components": [
          {"kind": "video", "format": "mp4",
           "locations": [{"rootId": "managed:derived", "key": "<key>"}]}
        ]
      }

* ``technical`` — the upstream technical-metadata dict, forwarded verbatim so
  the immediately-downstream derive node can reference
  ``{{nodes.<this>.output.technical}}`` (a node only receives its single
  immediate predecessor's output, so finalize's ``technical`` is passed through
  here rather than read directly at the register node).
"""

from __future__ import annotations

import logging
import os
import re
import sys
import uuid
from typing import Any

# Add src to path for sibling module imports
sys.path.insert(0, os.path.dirname(__file__))

# Add node_middleware layer to path if not already available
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
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import node_handler, NodeContext, NodeInput, NodeOutput  # noqa: E402
from medialake_node_core.locations import derived_location  # noqa: E402

__all__ = ["handler", "MissingSourceError"]

logger = logging.getLogger(__name__)

# Journal event names
JOURNAL_COPY_COMPLETED = "S3_COPY_COMPLETED"

DEFAULT_CONTENT_TYPE = "video/mp4"

COPY_MODE_OBJECT = "object"
COPY_MODE_PREFIX = "prefix"

# Parallel server-side copies for prefix mode (a 1 fps frame sequence for a
# 10-minute video is ~600 small objects; serial copies would dominate runtime).
PREFIX_COPY_WORKERS = 8

# Per-extension Content-Types for prefix mode (frame images + VTT tracks).
_EXTENSION_CONTENT_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "vtt": "text/vtt",
    "json": "application/json",
}

# Extensions that count as frame images when inferring the frame_sequence
# component's format in prefix mode.
_IMAGE_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "webp"})

# ``{{nodes.<instanceOrAlias>.output.<dot.path>}}`` — a reference to an upstream
# node's output field. The framework's preflight only resolves ``{{assets.*}}``
# and ``{{secrets.*}}``; node-output references are resolved here against
# ``inputs.data`` (the immediate upstream node's output).
_NODE_OUTPUT_RE = re.compile(r"^\{\{\s*nodes\.[^.]+\.output\.(?P<path>[^}]+?)\s*\}\}$")


class MissingSourceError(ValueError):
    """Raised when no source URI can be resolved for the copy."""


def _resolve_node_output_ref(value: Any, inputs: NodeInput) -> Any:
    """Resolve a ``{{nodes.*.output.<path>}}`` reference from ``inputs.data``.

    Non-string values and non-matching strings are returned unchanged. A
    matching reference whose dot-path is absent in ``inputs.data`` resolves to
    ``None``.
    """
    if not isinstance(value, str):
        return value
    match = _NODE_OUTPUT_RE.match(value)
    if not match:
        return value
    cursor: Any = inputs.data
    for segment in match.group("path").strip().split("."):
        if isinstance(cursor, dict) and segment in cursor:
            cursor = cursor[segment]
        else:
            return None
    return cursor


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    """Parse an ``s3://bucket/key`` URI into a ``(bucket, key)`` tuple.

    Raises:
        ValueError: If the URI is not a well-formed ``s3://`` URI.
    """
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        raise ValueError(f"Invalid S3 URI: {s3_uri!r}")
    path = s3_uri[len("s3://") :]
    if "/" not in path:
        raise ValueError(f"Invalid S3 URI (no key): {s3_uri!r}")
    slash_idx = path.index("/")
    bucket = path[:slash_idx]
    key = path[slash_idx + 1 :]
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI (empty bucket or key): {s3_uri!r}")
    return bucket, key


def _parse_s3_prefix(s3_uri: str) -> tuple[str, str]:
    """Parse an ``s3://bucket/prefix/`` URI into ``(bucket, prefix)``.

    The prefix is normalized to end with ``/`` so relative-key math is exact.
    """
    bucket, key = _parse_s3_uri(s3_uri)
    return bucket, key if key.endswith("/") else key + "/"


def _content_type_for_key(key: str, fallback: str) -> str:
    """Infer the Content-Type for a copied object from its extension."""
    filename = key.rsplit("/", 1)[-1]
    if "." not in filename:
        return fallback
    ext = filename.rsplit(".", 1)[-1].lower()
    return _EXTENSION_CONTENT_TYPES.get(ext, fallback)


def _derived_base_prefix(
    tenant_id: str, asset_id: str, representation_id: str, version: int = 1
) -> str:
    """Tenant-first identity-addressed Derived prefix for a multi-object copy."""
    return f"tenant/{tenant_id}/assets/{asset_id}/representations/{representation_id}/v{version}/"


def _list_source_keys(ctx: NodeContext, bucket: str, prefix: str) -> list[str]:
    """List every object key under the source prefix (paginated, sorted).

    Uses the raw boto3 client (``list_objects_v2`` paginator) because the
    source prefix is another node's working area, not this node's
    execution-prefix-guarded space — the same precedent as generate-webvtt's
    frame listing. Directory markers are excluded.
    """
    paginator = ctx.s3.client.get_paginator("list_objects_v2")
    keys: list[str] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []) or []:
            key = obj.get("Key", "")
            if key and key != prefix and not key.endswith("/"):
                keys.append(key)
    keys.sort()
    return keys


def _copy_prefix_objects(
    ctx: NodeContext,
    *,
    src_bucket: str,
    src_prefix: str,
    keys: list[str],
    derived_bucket: str,
    dst_base: str,
    fallback_content_type: str,
) -> list[str]:
    """Server-side copy every key to the Derived base, preserving relative keys.

    Returns the destination keys (same order as ``keys``). Any copy failure
    propagates — a partial frame set must fail the node, not register.
    """
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    def _copy_one(key: str) -> str:
        rel = key[len(src_prefix) :]
        dst_key = dst_base + rel
        ctx.s3.client.copy(
            {"Bucket": src_bucket, "Key": key},
            derived_bucket,
            dst_key,
            ExtraArgs={"ContentType": _content_type_for_key(key, fallback_content_type)},
        )
        return dst_key

    with ThreadPoolExecutor(max_workers=PREFIX_COPY_WORKERS) as pool:
        return list(pool.map(_copy_one, keys))


def _prefix_components(
    dst_keys: list[str], derived_bucket: str, dst_base: str
) -> list[dict[str, Any]]:
    """Synthesize the ready-to-register managed components for a prefix copy.

    VTT-first: the resolver returns ``components[0]`` for a
    ``frame_sequence`` representation, and the playable artifact is the
    WebVTT scrub index (whose relative cue URLs resolve against its own
    location); the frame set rides along as the second component.
    """
    dst_prefix_uri = f"s3://{derived_bucket}/{dst_base}"
    vtt_key = next((k for k in dst_keys if k.lower().endswith(".vtt")), None)

    # Only actual image keys inform the frame format — a stray sidecar (e.g. a
    # .json manifest riding along in the prefix) must not become the "format".
    frame_keys = [
        k for k in dst_keys if k != vtt_key and k.rsplit(".", 1)[-1].lower() in _IMAGE_EXTENSIONS
    ]
    frame_format = "jpeg"
    if frame_keys:
        first = frame_keys[0].rsplit(".", 1)
        if len(first) == 2:
            frame_format = {"jpg": "jpeg"}.get(first[-1].lower(), first[-1].lower())

    components: list[dict[str, Any]] = []
    if vtt_key:
        components.append(
            {
                "kind": "webvtt",
                "format": "vtt",
                # ComponentSlot.INDEX — "the addressing track of a sequence or sheet,
                # cue-to-frame mapping", which is exactly what a scrub VTT is. This
                # said "thumbnails", which is not a slot in the vocabulary at all, so
                # the Asset Service answered 400 and (until register_representation
                # started checking status) the node reported success anyway.
                #
                # It also makes the VTT-first intent below actually work: the resolver
                # picks a primary component by PRIMARY_SLOT_ORDER, which for
                # FRAME_SEQUENCE is (INDEX,) — so the playable track wins by MODEL
                # rather than by list position.
                "role": "index",
                "locations": [
                    derived_location(f"s3://{derived_bucket}/{vtt_key}", bucket=derived_bucket)
                ],
            }
        )
    components.append(
        {
            "kind": "frame_sequence",
            "format": frame_format,
            # ComponentSlot.FRAMES — "the frame sequence itself, carried as a
            # descriptor rather than enumerated". Was "media", also not a slot.
            "role": "frames",
            "locations": [derived_location(dst_prefix_uri, bucket=derived_bucket)],
        }
    )
    return components


#: Destination filename characters (defensive: the filename lands in an S3
#: key inside the tenant-scoped identity-addressed layout — no separators).
_DEST_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

#: Component kinds this node can emit for a single-object copy.
#:
#: ``image`` was added after the Default Video Pipeline's poster frame — a JPEG —
#: was found registered as ``kind=video, format=mp4`` at a key named ``proxy.mp4``.
#: There was no honest way to declare it: the kind it needed did not exist, so the
#: template inherited the video-shaped defaults and the component described bytes
#: that were not there.
_COMPONENT_KINDS = frozenset({"video", "audio", "image"})

#: Content-Type top-level type -> the component kind that describes those bytes.
#: Anything not listed (``application/*``, ``text/*``) is "cannot conclude", not
#: "wrong" — this table is used to infer and to contradict, so a gap here must be
#: silent rather than fatal.
_CONTENT_TYPE_KINDS = {"video": "video", "audio": "audio", "image": "image"}

#: Extension -> the kinds those bytes can PLAUSIBLY be, for cross-checking
#: ``destFilename`` against ``componentKind``.
#:
#: Deliberately plausible-sets rather than a single kind, because MP4 and friends
#: are containers: the full-length audio stem is a legitimately audio-only
#: ``stem.mp4``, and a stricter table would reject it. What this catches is the
#: impossible combination — ``image`` bytes at a ``.mp4`` key — not the merely
#: unusual one.
_EXTENSION_PLAUSIBLE_KINDS: dict[str, frozenset[str]] = {
    "mp4": frozenset({"video", "audio"}),
    "m4v": frozenset({"video", "audio"}),
    "mov": frozenset({"video", "audio"}),
    "mkv": frozenset({"video", "audio"}),
    "webm": frozenset({"video", "audio"}),
    "ts": frozenset({"video", "audio"}),
    "m4a": frozenset({"audio"}),
    "mp3": frozenset({"audio"}),
    "wav": frozenset({"audio"}),
    "flac": frozenset({"audio"}),
    "aac": frozenset({"audio"}),
    "jpg": frozenset({"image"}),
    "jpeg": frozenset({"image"}),
    "png": frozenset({"image"}),
    "webp": frozenset({"image"}),
    "gif": frozenset({"image"}),
    "tif": frozenset({"image"}),
    "tiff": frozenset({"image"}),
}


#: Content-Type -> (destination extension, component format).
#:
#: One curated table rather than two derivations, because extension and format are
#: different vocabularies that must not be allowed to disagree: a JPEG is ``.jpg`` on
#: disk but ``jpeg`` as a format, and ``audio/mpeg`` is ``mp3`` in both places rather
#: than the ``mpeg`` its subtype would suggest. ``video/mp4`` maps to ``mp4``/``mp4``,
#: so every pre-existing caller keeps the exact key and format it had.
_CONTENT_TYPE_IDENTITY: dict[str, tuple[str, str]] = {
    "video/mp4": ("mp4", "mp4"),
    "video/quicktime": ("mov", "mov"),
    "video/webm": ("webm", "webm"),
    "video/x-matroska": ("mkv", "mkv"),
    "audio/mp4": ("m4a", "m4a"),
    "audio/mpeg": ("mp3", "mp3"),
    "audio/wav": ("wav", "wav"),
    "audio/flac": ("flac", "flac"),
    "image/jpeg": ("jpg", "jpeg"),
    "image/png": ("png", "png"),
    "image/webp": ("webp", "webp"),
    "image/gif": ("gif", "gif"),
    "image/tiff": ("tif", "tiff"),
}


def _normalized_content_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def _subtype_of(content_type: str) -> str | None:
    """Bare subtype of a Content-Type: ``image/svg+xml`` -> ``svg``, or None."""
    if "/" not in content_type:
        return None
    subtype = content_type.split("/", 1)[1].split("+", 1)[0]
    if subtype.startswith("vnd."):
        subtype = subtype.split(".", 1)[-1]
    elif subtype.startswith("x-"):
        subtype = subtype[2:]
    return {"jpg": "jpeg"}.get(subtype, subtype) or None


def _format_from_content_type(content_type: str) -> str | None:
    """The component format implied by a Content-Type, or None."""
    normalized = _normalized_content_type(content_type)
    known = _CONTENT_TYPE_IDENTITY.get(normalized)
    return known[1] if known else _subtype_of(normalized)


def _default_dest_filename(content_type: str) -> str:
    """Default destination filename for a Content-Type: ``proxy.<ext>``.

    The old default was the literal ``"proxy.mp4"`` regardless of what was being
    copied, which is how a JPEG poster frame came to live at a ``.mp4`` key. Deriving
    the extension from the caller's declared Content-Type keeps ``video/mp4`` at
    ``proxy.mp4`` — every existing caller is unchanged — while an image lands
    somewhere a consumer can read correctly even if the template never names it.

    A template SHOULD still set ``destFilename`` explicitly: ``proxy.jpg`` is
    accurate but says nothing about the frame being a poster.
    """
    normalized = _normalized_content_type(content_type)
    known = _CONTENT_TYPE_IDENTITY.get(normalized)
    ext = known[0] if known else _subtype_of(normalized)
    candidate = f"proxy.{ext}" if ext else "proxy.mp4"
    return candidate if _DEST_FILENAME_RE.match(candidate) else "proxy.mp4"


def _kind_from_content_type(content_type: str) -> str | None:
    """The component kind implied by a Content-Type, or None if it implies none."""
    top = content_type.split("/", 1)[0].strip().lower()
    return _CONTENT_TYPE_KINDS.get(top)


def _extension_of(filename: str) -> str | None:
    """Lowercased extension of a bare filename, or None when it has none."""
    if "." not in filename:
        return None
    return filename.rsplit(".", 1)[-1].lower() or None


def _resolve_component_identity(
    config: dict[str, Any], content_type: str, dest_filename: str
) -> tuple[str, str]:
    """Decide the ``kind``/``format`` a copied object is registered as.

    Explicit ``componentKind``/``componentFormat`` win; what is not set is inferred
    from ``contentType``, which is the caller's own statement about the bytes. That
    ordering is the actual fix for the poster-frame defect: a template that declares
    ``contentType: image/jpeg`` and nothing else now registers an image, where before
    it silently inherited ``video``/``mp4``.

    Whatever the source, the result is then checked for self-contradiction against
    both the Content-Type and the destination extension, so a component can no longer
    claim to be something its own bytes and key say it is not.
    """
    implied_kind = _kind_from_content_type(content_type)

    kind = config.get("componentKind") or implied_kind or "video"
    if kind not in _COMPONENT_KINDS:
        raise ValueError(
            f"Invalid componentKind {kind!r}; expected one of {sorted(_COMPONENT_KINDS)}."
        )

    # Contradiction 1: the caller's own Content-Type describes a different medium.
    if implied_kind is not None and kind != implied_kind:
        raise ValueError(
            f"componentKind {kind!r} contradicts contentType {content_type!r}, which "
            f"describes {implied_kind!r} bytes. A component must describe what was "
            "actually copied — set componentKind to "
            f"{implied_kind!r}, or correct contentType if the bytes are not "
            f"{implied_kind}."
        )

    # Contradiction 2: the destination key says these bytes cannot be that kind.
    ext = _extension_of(dest_filename)
    plausible = _EXTENSION_PLAUSIBLE_KINDS.get(ext or "")
    if plausible is not None and kind not in plausible:
        raise ValueError(
            f"componentKind {kind!r} contradicts destFilename {dest_filename!r}: a "
            f"{ext!r} object cannot be {kind!r} (expected one of {sorted(plausible)}). "
            "Set destFilename to a name whose extension matches the bytes — a JPEG "
            "poster stored as '.mp4' renders only because Content-Type saves it, and "
            "every consumer that keys on extension or format gets it wrong."
        )

    fmt = config.get("componentFormat") or _format_from_content_type(content_type) or "mp4"
    return kind, fmt


def _derived_object_key(
    tenant_id: str,
    asset_id: str,
    representation_id: str,
    filename: str = "proxy.mp4",
    version: int = 1,
) -> str:
    """Tenant-first identity-addressed Derived key for a copied object.

    Mirrors ``infra.constants.S3.KeyLayouts.derived_proxy_key`` (the node cannot
    import the CDK constants) and the matching builder in
    ``mediaconvert-proxy-finalize``. Tenant-first so the Derived bucket's
    write isolation, the ``/media/*/tenant/{t}/*`` signed-cookie scope,
    and the ``MediaOriginRewrite`` CloudFront function all line up.

    1.2.0: the filename is configurable (``destFilename``) so non-proxy
    artifacts — the full-length audio stem first — land under their own
    name instead of masquerading as ``proxy.mp4``.
    """
    return (
        f"tenant/{tenant_id}/assets/{asset_id}"
        f"/representations/{representation_id}/v{version}/{filename}"
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Copy the upstream object to the Derived bucket; emit a managed component.

    Flow:
        1. Resolve ``sourceUri`` (literal or ``{{nodes.*.output.*}}`` ref) and
           ``assetId`` from config.
        2. Compute the identity-addressed Derived key (generate a rep id if
           ``representationId`` is absent).
        3. Server-side copy source → ``ctx.derived_bucket`` at the Derived key.
        4. Return the ``copied`` managed location/component, plus a passthrough
           of the upstream ``technical`` for the downstream derive node.

    Args:
        ctx: Node execution context with pipeline identity and helpers.
        inputs: Node input payload from the immediate upstream node.

    Returns:
        NodeOutput whose ``data`` contains ``copied`` and ``technical``.

    Raises:
        MissingSourceError: If no source URI can be resolved.
        ValueError: If ``assetId`` is missing or the Derived bucket is absent.
    """
    log = ctx.logger if ctx.logger else logger
    config = ctx.config

    # 1. Resolve assetId (literal or node-output ref).
    asset_id = _resolve_node_output_ref(config.get("assetId"), inputs)
    if not asset_id or (isinstance(asset_id, str) and "{{" in asset_id):
        raise ValueError(
            "Missing or unresolved required config field 'assetId' "
            f"(got {config.get('assetId')!r})."
        )

    # 1b. Resolve sourceUri (literal or node-output ref).
    source_uri = _resolve_node_output_ref(config.get("sourceUri"), inputs)
    if not source_uri or (isinstance(source_uri, str) and "{{" in source_uri):
        raise MissingSourceError(
            "Missing or unresolved required config field 'sourceUri' "
            f"(got {config.get('sourceUri')!r}). Provide an s3://bucket/key URI "
            "or a {{nodes.<id>.output.<path>}} reference resolvable from the "
            "upstream node output."
        )

    content_type = config.get("contentType") or DEFAULT_CONTENT_TYPE
    copy_mode = config.get("copyMode") or COPY_MODE_OBJECT
    if copy_mode not in (COPY_MODE_OBJECT, COPY_MODE_PREFIX):
        raise ValueError(
            f"Invalid copyMode {copy_mode!r}; expected "
            f"'{COPY_MODE_OBJECT}' or '{COPY_MODE_PREFIX}'."
        )

    # 1.2.0 — object-mode shaping knobs (all defaulted to 1.1.0 behavior).
    dest_filename = config.get("destFilename") or _default_dest_filename(content_type)
    if not _DEST_FILENAME_RE.match(dest_filename):
        raise ValueError(
            f"Invalid destFilename {dest_filename!r}; expected a bare filename "
            "(letters, digits, dot, dash, underscore; no path separators)."
        )
    component_kind, component_format = _resolve_component_identity(
        config, content_type, dest_filename
    )

    # 2. Compute the Derived destination.
    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise ValueError("DERIVED_BUCKET not configured on the node (ctx.derived_bucket empty)")
    representation_id = config.get("representationId") or f"rep-{uuid.uuid4().hex[:8]}"

    if copy_mode == COPY_MODE_PREFIX:
        return _handle_prefix_copy(
            ctx,
            inputs,
            log,
            asset_id=asset_id,
            source_uri=source_uri,
            derived_bucket=derived_bucket,
            representation_id=representation_id,
            fallback_content_type=content_type,
        )

    src_bucket, src_key = _parse_s3_uri(source_uri)
    dst_key = _derived_object_key(
        ctx.tenant_id, asset_id, representation_id, filename=dest_filename, version=1
    )
    dst_uri = f"s3://{derived_bucket}/{dst_key}"

    log.info(
        "s3-copy: copying upstream object to Derived bucket",
        extra={
            "asset_id": asset_id,
            "representation_id": representation_id,
            "source_uri": source_uri,
            "dst_uri": dst_uri,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # 3. Server-side copy (boto3 managed copy → auto-multipart for large objects).
    # Uses the raw boto3 client because the destination is the Derived bucket (a
    # legitimate managed-plane write, tenant-scoped by the key) rather than the
    # execution-prefix-guarded helpers.
    ctx.s3.client.copy(
        {"Bucket": src_bucket, "Key": src_key},
        derived_bucket,
        dst_key,
        ExtraArgs={"ContentType": content_type},
    )

    # 4. Build the ready-to-register managed component.
    copied = {
        "uri": dst_uri,
        "bucket": derived_bucket,
        "key": dst_key,
        "origin": "managed",
        "components": [
            {
                "kind": component_kind,
                "format": component_format,
                "locations": [derived_location(dst_uri, bucket=derived_bucket)],
            }
        ],
    }

    log.info(
        JOURNAL_COPY_COMPLETED,
        extra={
            "journal_event": JOURNAL_COPY_COMPLETED,
            "asset_id": asset_id,
            "representation_id": representation_id,
            "dst_uri": dst_uri,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # Forward the upstream technical metadata + the asset id at the top level so
    # the immediately-downstream derive node can reference
    # ``{{nodes.<this>.output.technical}}`` and ``{{nodes.<this>.output.asset_id}}``
    # (a node only sees its single immediate predecessor's output, so the
    # source-media-info / finalize outputs are not directly reachable there).
    # 1.2.0: ``technicalRef`` selects WHICH upstream field to forward (e.g.
    # ``{{nodes.proxy_finalize.output.audio_technical}}`` for the audio stem —
    # the default ``technical`` is the PROXY's metadata, which would misdescribe
    # the stem as video).
    technical_ref = config.get("technicalRef")
    if technical_ref:
        technical = _resolve_node_output_ref(technical_ref, inputs)
    else:
        technical = inputs.data.get("technical") if isinstance(inputs.data, dict) else None

    return NodeOutput(
        data={
            "copied": copied,
            "technical": technical,
            "asset_id": asset_id,
        }
    )


def _handle_prefix_copy(
    ctx: NodeContext,
    inputs: NodeInput,
    log: Any,
    *,
    asset_id: str,
    source_uri: str,
    derived_bucket: str,
    representation_id: str,
    fallback_content_type: str,
) -> NodeOutput:
    """Copy every object under the source prefix to the Derived bucket.

    Relative keys are preserved under the identity-addressed destination
    prefix so a WebVTT track's prefix-relative cue URLs remain resolvable.
    """
    src_bucket, src_prefix = _parse_s3_prefix(source_uri)

    keys = _list_source_keys(ctx, src_bucket, src_prefix)
    if not keys:
        raise MissingSourceError(
            f"No objects found under s3://{src_bucket}/{src_prefix} — nothing to copy."
        )

    dst_base = _derived_base_prefix(ctx.tenant_id, asset_id, representation_id)
    dst_prefix_uri = f"s3://{derived_bucket}/{dst_base}"

    log.info(
        "s3-copy: copying prefix to Derived bucket",
        extra={
            "asset_id": asset_id,
            "representation_id": representation_id,
            "source_prefix": f"s3://{src_bucket}/{src_prefix}",
            "dst_prefix": dst_prefix_uri,
            "object_count": len(keys),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    dst_keys = _copy_prefix_objects(
        ctx,
        src_bucket=src_bucket,
        src_prefix=src_prefix,
        keys=keys,
        derived_bucket=derived_bucket,
        dst_base=dst_base,
        fallback_content_type=fallback_content_type,
    )

    components = _prefix_components(dst_keys, derived_bucket, dst_base)

    copied = {
        "uri": dst_prefix_uri,
        "bucket": derived_bucket,
        "key": dst_base,
        "origin": "managed",
        "object_count": len(dst_keys),
        "components": components,
    }

    log.info(
        JOURNAL_COPY_COMPLETED,
        extra={
            "journal_event": JOURNAL_COPY_COMPLETED,
            "asset_id": asset_id,
            "representation_id": representation_id,
            "dst_uri": dst_prefix_uri,
            "object_count": len(dst_keys),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    data = inputs.data if isinstance(inputs.data, dict) else {}
    return NodeOutput(
        data={
            "copied": copied,
            "technical": data.get("technical"),
            "asset_id": asset_id,
        }
    )
