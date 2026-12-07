"""Source resolution for the mediaconvert-submit 2.3.0 node.

Resolves the input video S3 URI for the transcode job. Three ways, tried in
this order regardless of ``input.source_mode``:

1. **A location on the upstream payload** — ``source_uri`` / ``s3_uri`` /
   ``uri`` / ``bucket``+``key``. This is how ``default-video-pipeline`` feeds
   this node: ``source-media-info`` has already resolved and probed the original
   and emits its URI, so re-resolving here would be a second round trip to the
   same answer. Only consulted in ``upstream`` mode.
2. **The middleware-resolved SUBJECT** (``ctx.subject``) — the representation
   the Asset Service picked for this run against the node's declared
   ``consumes.accepts``. This is the path a manual/scheduled/event trigger takes:
   the trigger envelope names the asset and carries NO location, deliberately
   (``backend/src/pipelines/api/routes/trigger_pipeline.py`` rejects ``uri`` /
   ``s3_uri`` on trigger input — "name the asset with 'assetId' and let the
   platform resolve its bytes").
3. **A direct resolve for an explicit asset id** that is not the run's subject
   (config ``asset_id``, or an ``asset_id`` / ``assetId`` on the upstream data).

Why (2) exists at all: before it, ``source_mode: upstream`` behind a trigger
raised "Cannot resolve source from upstream data ... Available fields:
['schema', 'subject', 'subjects', 'params', 'origin', 'assetId']", because the
standardized trigger envelope is a REFERENCE, not a location. Every
manual-trigger-fed pipeline in the catalog (shot-detection,
face-appearances-video, person-identity, person-identity-review) failed on this
node. ``asset_service`` mode was no better: it read snake_case ``asset_id``
(absent from the envelope) and, when it did find one, synthesized
``s3://{content_bucket}/tenants/{tenant}/assets/{asset_id}`` — a path with no
representation and no file extension, which is not where an ingested original
lives.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from config_model import InputConfig
    from node_middleware import NodeContext, NodeInput

__all__ = [
    "DEFAULT_ACCEPTS",
    "ResolvedSource",
    "resolve_source",
]

#: What this node reads when nothing more specific is asked for. Mirrored in the
#: manifest as ``consumes.accepts`` so the middleware pre-resolves the same
#: representation; this constant drives the fallback resolve for an explicit
#: asset id that is not the run's subject.
DEFAULT_ACCEPTS = ("source/original",)

#: Legacy ``input.asset_rendition`` values → representation purposes. 1.x let an
#: author name a "rendition"; the Asset Service resolves by purpose.
_RENDITION_PURPOSES: dict[str, tuple[str, ...]] = {
    "original": ("source/original",),
    "source": ("source/original",),
    "proxy": ("proxy/viewing", "source/original"),
    "mezzanine": ("master/mezzanine", "source/original"),
}


@dataclass
class ResolvedSource:
    """Parsed S3 source location for the input video.

    Attributes:
        s3_uri: Full S3 URI (``s3://bucket/key``).
        bucket: Bucket name extracted from the URI.
        key: Object key extracted from the URI.
        folder: Directory portion of the key (before the last ``/``).
        filename: Filename portion of the key (after the last ``/``).
        asset_id: The asset the bytes belong to, when known. Carried so the
            submit leg can stamp ``source_asset_id`` on the job handle — the
            completion leg refuses to register representations without it.
    """

    s3_uri: str
    bucket: str
    key: str
    folder: str
    filename: str
    asset_id: str = ""


def resolve_source(
    ctx: NodeContext, inputs: NodeInput, input_config: InputConfig
) -> ResolvedSource:
    """Resolve the source video S3 URI based on ``input.source_mode``.

    Args:
        ctx: Node execution context. Supplies the middleware-resolved
            ``subject`` and the ``assets`` accessor.
        inputs: Node input payload containing upstream data.
        input_config: The validated ``input`` config block.

    Returns:
        A :class:`ResolvedSource` with all fields populated.

    Raises:
        ValueError: If the source cannot be resolved. The message names every
            avenue that was tried, because "no source" has three distinct
            causes (nothing upstream, no subject on the run, no representation
            matching the accepts) and they need different fixes.
    """
    accepts = _accepts_for(input_config)
    asset_id = _target_asset_id(ctx, inputs)

    if input_config.source_mode == "upstream":
        upstream_uri = _upstream_uri(inputs)
        if upstream_uri:
            return _build(upstream_uri, asset_id)

    subject_uri = _subject_uri(ctx, asset_id)
    if subject_uri:
        return _build(subject_uri, _subject_asset_id(ctx) or asset_id)

    resolved_uri = _resolve_by_asset_id(ctx, asset_id, accepts)
    if resolved_uri:
        return _build(resolved_uri, asset_id)

    raise ValueError(_unresolved_message(inputs, input_config, asset_id, accepts))


def _build(s3_uri: str, asset_id: str) -> ResolvedSource:
    bucket, key, folder, filename = _parse_s3_uri(s3_uri)
    return ResolvedSource(
        s3_uri=s3_uri,
        bucket=bucket,
        key=key,
        folder=folder,
        filename=filename,
        asset_id=asset_id or "",
    )


def _accepts_for(input_config: InputConfig) -> list[str]:
    """Representation purposes to ask the Asset Service for.

    A value containing ``/`` is already a purpose and is passed through, so an
    author can target ``proxy/editing`` without this table growing.
    """
    rendition = (input_config.asset_rendition or "original").strip()
    if "/" in rendition:
        return [rendition]
    return list(_RENDITION_PURPOSES.get(rendition.lower(), DEFAULT_ACCEPTS))


def _target_asset_id(ctx: NodeContext, inputs: NodeInput) -> str:
    """The asset whose bytes this job transcodes.

    Both spellings are read off the upstream data: node outputs are snake_case
    (``source-media-info`` emits ``asset_id``) while the trigger envelope is
    camelCase (``assetId``). The run's subject is the last word, not the first,
    so an explicit upstream asset id still wins — a pipeline that transcodes a
    derived asset produced mid-run is not transcoding its trigger subject.
    """
    data = inputs.data or {}
    config = ctx.config or {}
    for source in (data, config):
        for field in ("asset_id", "assetId"):
            value = source.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return _subject_asset_id(ctx)


def _subject_asset_id(ctx: NodeContext) -> str:
    subject = getattr(ctx, "subject", None)
    subject_asset_id = getattr(subject, "asset_id", None)
    if isinstance(subject_asset_id, str) and subject_asset_id:
        return subject_asset_id
    ids = getattr(ctx, "subject_asset_ids", None) or []
    return str(ids[0]) if ids else ""


def _upstream_uri(inputs: NodeInput) -> str:
    """A location an upstream node emitted, or ``""``.

    ``source-media-info`` emits ``source_uri``; the other spellings are carried
    for hand-built graphs. Returns empty rather than raising: a missing location
    is not an error here any more, it just means the subject is the source.
    """
    data = inputs.data or {}

    for field in ("source_uri", "s3_uri", "uri"):
        value = data.get(field)
        if isinstance(value, str) and value.startswith("s3://"):
            return value

    bucket = data.get("bucket")
    key = data.get("key")
    if isinstance(bucket, str) and isinstance(key, str) and bucket and key:
        return f"s3://{bucket}/{key.lstrip('/')}"

    return ""


def _subject_uri(ctx: NodeContext, asset_id: str) -> str:
    """The primary component URI of the middleware-resolved subject, or ``""``.

    Only used when the subject IS the asset being transcoded. When config named
    a different asset, falling back to the subject would transcode the wrong
    bytes and report success — so that case goes to :func:`_resolve_by_asset_id`
    instead.
    """
    subject = getattr(ctx, "subject", None)
    if subject is None:
        return ""
    subject_asset_id = getattr(subject, "asset_id", "")
    if asset_id and subject_asset_id and subject_asset_id != asset_id:
        return ""
    try:
        uri = subject.primary().uri
    except Exception:  # noqa: BLE001 - no entry point / no components
        return ""
    return uri if isinstance(uri, str) and uri.startswith("s3://") else ""


def _resolve_by_asset_id(ctx: NodeContext, asset_id: str, accepts: list[str]) -> str:
    """Resolve ``asset_id`` through the Asset Service, or return ``""``.

    Deliberately a resolve and not a constructed key: the previous
    implementation synthesized ``s3://{bucket}/tenants/{t}/assets/{id}``, which
    skips authorization, storage-status and representation selection, and points
    at an object that does not exist for an asset ingested through a connector.
    """
    accessor = getattr(ctx, "assets", None)
    if accessor is None or not asset_id:
        return ""
    resolved = accessor.resolve_subject(asset_id, accepts=list(accepts))
    uri = resolved.primary().uri
    return uri if isinstance(uri, str) and uri.startswith("s3://") else ""


def _unresolved_message(
    inputs: NodeInput,
    input_config: InputConfig,
    asset_id: str,
    accepts: list[str],
) -> str:
    data = inputs.data or {}
    return (
        "Cannot resolve the source video. Tried, in order: "
        f"(1) a location on the upstream payload "
        f"{'(skipped: source_mode is asset_service)' if input_config.source_mode != 'upstream' else ''}"
        f" — expected 'source_uri', 's3_uri', 'uri' or 'bucket'+'key', got fields "
        f"{sorted(data.keys())}; "
        "(2) this run's subject asset resolved by the middleware — "
        f"{'no subject on this execution' if not asset_id else f'subject/asset {asset_id!r}'}; "
        f"(3) a direct Asset Service resolve for asset {asset_id!r} against "
        f"accepts={accepts}. "
        "A trigger envelope carries an asset REFERENCE and no location by design, so "
        "either the pipeline's trigger supplied no asset, or the asset has no "
        f"representation matching {accepts}. Register the source representation, or "
        "feed this node from a node that emits a location (source-media-info)."
    )


def _parse_s3_uri(uri: str) -> tuple[str, str, str, str]:
    """Parse an S3 URI into ``(bucket, key, folder, filename)``."""
    parsed = urlparse(uri)
    if parsed.scheme != "s3":
        msg = f"Not a valid S3 URI (expected 's3://' scheme): {uri!r}"
        raise ValueError(msg)

    bucket = parsed.netloc
    if not bucket:
        msg = f"S3 URI is missing bucket name: {uri!r}"
        raise ValueError(msg)

    key = parsed.path.lstrip("/")
    if not key:
        msg = f"S3 URI is missing object key: {uri!r}"
        raise ValueError(msg)

    if "/" in key:
        folder, filename = key.rsplit("/", 1)
    else:
        folder = ""
        filename = key

    return bucket, key, folder, filename
