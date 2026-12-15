"""register-renditions 1.0.0 — make reframed renditions durable and known.

``mediaconvert-submit`` 2.4.0 writes reframed social renditions into the pipeline
working bucket and, on its completion leg, reports them as ``outputs[]`` without
registering anything. This node is the registration step the pipeline author
places after it:

1. copy each rendition into the managed Derived bucket (the working bucket
   expires objects; the Derived bucket is where served media lives), at the same
   tenant-first, identity-addressed key layout ``s3-copy`` and
   ``mediaconvert-proxy-finalize`` use;
2. register it — as a ``proxy/reframe`` representation of the parent asset
   (``save_as: representation``) or as a new asset of its own linked
   ``DERIVED_FROM`` the parent (``save_as: new_asset``).

The output is the list downstream steps need to address what was made:
``representations[] {asset_id, representation_id, version, aspect_ratio, uri}``.

Idempotency: the representation id is derived from the node run id and the
output index, and the Derived key from ``(asset, rep id, v1)``, so a retried step
copies to the same key and the asset service reaffirms the same representation.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})
DEFAULT_PURPOSE = "proxy/reframe"
SAVE_AS_REPRESENTATION = "representation"
SAVE_AS_NEW_ASSET = "new_asset"
_SAVE_AS = {SAVE_AS_REPRESENTATION, SAVE_AS_NEW_ASSET}
_PURPOSE_RE = re.compile(r"^[a-z]+/[a-z_]+$")
_S3_URI_RE = re.compile(r"^s3://([^/]+)/(.+)$")

JOURNAL_RENDITION_COPIED = "RENDITION_COPIED"
JOURNAL_RENDITION_REGISTERED = "RENDITION_REGISTERED"
JOURNAL_DERIVED_ASSET_CREATED = "DERIVED_ASSET_CREATED"


# ---------------------------------------------------------------------------
# Helpers (pure)
# ---------------------------------------------------------------------------


def parse_s3_uri(uri: str) -> tuple[str, str]:
    match = _S3_URI_RE.match(uri or "")
    if not match:
        raise NodePermanentError(f"Not an s3:// URI: {uri!r}")
    return match.group(1), match.group(2)


def rendition_representation_id(node_run_id: str, index: int) -> str:
    """Deterministic per (node run, output index) so a retry registers the same rep."""
    digest = hashlib.sha256(f"{node_run_id}:{index}".encode()).hexdigest()[:12]
    return f"rep-rf-{digest}"


def derived_object_key(
    tenant_id: str,
    asset_id: str,
    representation_id: str,
    filename: str,
    version: int = 1,
) -> str:
    """Tenant-first identity-addressed Derived key (mirrors ``KeyLayouts.derived_proxy_key``)."""
    return (
        f"tenant/{tenant_id}/assets/{asset_id}"
        f"/representations/{representation_id}/v{version}/{filename}"
    )


def rendition_filename(output: dict[str, Any]) -> str:
    """``reframe_9x16.mp4`` — the ratio in the name so a listing reads without metadata."""
    ratio = str(output.get("aspect_ratio") or "reframed").replace(".", "_")
    container = str(output.get("container") or "MP4").lower()
    ext = "mp4" if container == "mp4" else container
    return f"reframe_{ratio}.{ext}"


def ratio_label(key: str) -> str:
    """``9x16`` → ``9:16`` for titles."""
    return key.replace("x", ":") if key else ""


def _clip_window(clip: Any) -> dict[str, int] | None:
    """``{startMs, endMs}`` from the completion's ``clip`` block, or ``None``.

    mediaconvert-submit 2.3+ reports the window it cut the input to when the run's
    subject was a segment. Without it on the representation, a 2-second clip and
    the whole-asset rendition read exactly the same in the Files rail.
    """
    if not isinstance(clip, dict):
        return None
    start, end = clip.get("start_ms"), clip.get("end_ms")
    if not isinstance(start, int) or not isinstance(end, int) or end <= start:
        return None
    return {"startMs": start, "endMs": end}


def rendition_technical(output: dict[str, Any], clip: Any = None) -> dict[str, Any]:
    """Technical metadata for a reframed rendition.

    camelCase like every other representation ``technical`` block; ``reframe`` is the
    sub-document the Files rail reads the ratio from and later crop-plan support reads the crop plan
    back from.
    """
    framing = output.get("framing") or {}
    technical: dict[str, Any] = {
        "codec": output.get("codec", ""),
        "container": output.get("container", "MP4"),
        "width": output.get("width"),
        "height": output.get("height"),
        "aspectRatio": output.get("aspect_ratio", ""),
        "rateControl": output.get("rate_control", ""),
        "maxBitrateKbps": output.get("max_bitrate_kbps"),
        "reframe": {
            "aspectRatio": output.get("aspect_ratio", ""),
            "resolution": output.get("resolution", ""),
            "framing": framing,
            "framingLabel": output.get("framing_label", ""),
            "crop": output.get("crop"),
            "source": _framing_source(framing),
            **({"clip": window} if (window := _clip_window(clip)) else {}),
        },
    }
    return {k: v for k, v in technical.items() if v not in (None, "")}


def _framing_source(framing: dict[str, Any]) -> str:
    kind = framing.get("kind", "")
    if kind == "crop_plan":
        return str(framing.get("source") or "manual")
    if kind == "smart_crop":
        return "inference"
    if kind == "anchored_crop":
        return "anchor"
    return "center" if kind else ""


def _parse_outputs(data: dict[str, Any]) -> list[dict[str, Any]]:
    outputs = data.get("outputs")
    if outputs is None:
        return []
    if not isinstance(outputs, list):
        raise NodePermanentError("Upstream 'outputs' must be a list of reframed renditions")
    reframed = [
        o
        for o in outputs
        if isinstance(o, dict) and o.get("kind", "reframed_video") == "reframed_video"
    ]
    for o in reframed:
        if not o.get("uri"):
            raise NodePermanentError(f"Reframed output without a uri: {o!r}")
    return reframed


def _config_value(config: dict[str, Any], key: str, default: Any) -> Any:
    value = config.get(key)
    return default if value in (None, "") else value


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Copy each reframed rendition to the Derived bucket and register it."""
    log = ctx.logger if ctx.logger else logger
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    data = inputs.data or {}

    save_as = str(_config_value(config, "save_as", SAVE_AS_REPRESENTATION))
    if save_as not in _SAVE_AS:
        raise NodePermanentError(f"save_as must be one of {sorted(_SAVE_AS)}, got {save_as!r}")
    purpose = str(_config_value(config, "purpose", DEFAULT_PURPOSE))
    if not _PURPOSE_RE.match(purpose):
        raise NodePermanentError(f"purpose must be spelled type/subtype, got {purpose!r}")

    asset_id = (
        _config_value(config, "asset_id", None)
        or data.get("source_asset_id")
        or data.get("asset_id")
        or data.get("assetId")
    )
    if not asset_id:
        raise NodePermanentError(
            "Cannot register renditions without the parent asset: the upstream payload "
            "carries no source_asset_id/asset_id and config.asset_id is empty."
        )
    source_rep_id = _config_value(config, "source_representation_id", None) or data.get(
        "source_representation_id"
    )

    outputs = _parse_outputs(data)
    if not outputs:
        log.info(
            "No reframed renditions to register",
            extra={"asset_id": asset_id, "execution_id": ctx.execution_id},
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                "save_as": save_as,
                "purpose": purpose,
                "representations": [],
                "representation_count": 0,
            }
        )

    derived_bucket = ctx.derived_bucket or os.environ.get("DERIVED_BUCKET", "")
    if not derived_bucket:
        raise NodePermanentError(
            "DERIVED_BUCKET is not configured on the node (ctx.derived_bucket empty)."
        )
    if ctx.assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")

    registered: list[dict[str, Any]] = []
    for output in outputs:
        index = int(output.get("index", len(registered)))
        if save_as == SAVE_AS_REPRESENTATION:
            registered.append(
                _register_as_representation(
                    ctx,
                    log,
                    output=output,
                    index=index,
                    asset_id=str(asset_id),
                    source_rep_id=source_rep_id,
                    purpose=purpose,
                    derived_bucket=derived_bucket,
                    clip=data.get("clip"),
                )
            )
        else:
            registered.append(
                _register_as_new_asset(
                    ctx,
                    log,
                    output=output,
                    index=index,
                    parent_asset_id=str(asset_id),
                    source_rep_id=source_rep_id,
                    purpose=purpose,
                    derived_bucket=derived_bucket,
                    parent_title=_config_value(config, "parent_title", None)
                    or data.get("asset_title")
                    or "",
                    clip=data.get("clip"),
                )
            )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "save_as": save_as,
            "purpose": purpose,
            "representations": registered,
            "representation_count": len(registered),
        }
    )


def _copy_to_derived(
    ctx: NodeContext,
    log,
    *,
    output: dict[str, Any],
    derived_bucket: str,
    dst_key: str,
) -> str:
    src_bucket, src_key = parse_s3_uri(str(output["uri"]))
    content_type = str(output.get("content_type") or "video/mp4")
    dst_uri = f"s3://{derived_bucket}/{dst_key}"
    try:
        ctx.s3.client.copy(
            {"Bucket": src_bucket, "Key": src_key},
            derived_bucket,
            dst_key,
            ExtraArgs={"ContentType": content_type},
        )
    except Exception as exc:  # noqa: BLE001 — classified below
        code = ""
        response = getattr(exc, "response", None)
        if isinstance(response, dict):
            code = str((response.get("Error") or {}).get("Code", ""))
        if code in {"NoSuchKey", "404", "NotFound", "AccessDenied", "403"}:
            raise NodePermanentError(
                f"Cannot copy rendition {output['uri']!r} to the Derived bucket: {code or exc}"
            ) from exc
        raise NodeTransientError(f"Copy of {output['uri']!r} failed: {exc}") from exc
    log.info(
        JOURNAL_RENDITION_COPIED,
        extra={
            "journal_event": JOURNAL_RENDITION_COPIED,
            "source_uri": output["uri"],
            "dst_uri": dst_uri,
            "aspect_ratio": output.get("aspect_ratio"),
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return dst_uri


def _size_bytes(ctx: NodeContext, bucket: str, key: str) -> int | None:
    try:
        head = ctx.s3.client.head_object(Bucket=bucket, Key=key)
    except Exception:  # noqa: BLE001 — size is informational
        return None
    size = head.get("ContentLength")
    return int(size) if isinstance(size, int | float) else None


def _register_as_representation(
    ctx: NodeContext,
    log,
    *,
    output: dict[str, Any],
    index: int,
    asset_id: str,
    source_rep_id: str | None,
    purpose: str,
    derived_bucket: str,
    clip: Any = None,
) -> dict[str, Any]:
    rep_id = rendition_representation_id(ctx.node_run_id or ctx.execution_id, index)
    dst_key = derived_object_key(ctx.tenant_id, asset_id, rep_id, rendition_filename(output))
    dst_uri = _copy_to_derived(
        ctx, log, output=output, derived_bucket=derived_bucket, dst_key=dst_key
    )
    size = _size_bytes(ctx, derived_bucket, dst_key)
    technical = rendition_technical(output, clip)
    components = [
        {
            "kind": "video",
            "format": str(output.get("container") or "MP4").lower(),
            "role": "primary",
            "locations": [ctx.assets.location(dst_uri)],
        }
    ]
    result = ctx.assets.register_representation(
        asset_id,
        purposes=[purpose],
        structure="single_file",
        technical=technical,
        derived_from={"representationId": source_rep_id} if source_rep_id else None,
        components=components,
        representation_id=rep_id,
        size_bytes=size,
    )
    registered_id = result.get("representation_id") or result.get("representationId") or rep_id
    version_id = result.get("version_id")
    log.info(
        JOURNAL_RENDITION_REGISTERED,
        extra={
            "journal_event": JOURNAL_RENDITION_REGISTERED,
            "asset_id": asset_id,
            "representation_id": registered_id,
            "purpose": purpose,
            "aspect_ratio": output.get("aspect_ratio"),
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return {
        "asset_id": asset_id,
        "representation_id": registered_id,
        "version_id": version_id,
        "purposes": [purpose],
        "aspect_ratio": output.get("aspect_ratio", ""),
        "framing_label": output.get("framing_label", ""),
        "width": output.get("width"),
        "height": output.get("height"),
        "uri": dst_uri,
        "size_bytes": size,
        "save_as": SAVE_AS_REPRESENTATION,
    }


def _asset_service_url() -> str:
    url = os.environ.get("ASSET_SERVICE_URL", "")
    if not url:
        raise NodePermanentError("ASSET_SERVICE_URL is not configured on the node.")
    return url.rstrip("/")


def _post(ctx: NodeContext, path: str, body: dict[str, Any], action: str) -> dict[str, Any]:
    http = getattr(ctx, "http", None)
    if http is None:
        raise NodePermanentError("Service HTTP client is not configured on the node context.")
    response = http.post(f"{_asset_service_url()}{path}", json=body)
    status = getattr(response, "status_code", 0)
    if not 200 <= status < 300:
        try:
            detail = (response.json().get("error") or {}).get("message", "")
        except Exception:  # noqa: BLE001
            detail = ""
        msg = f"{action} failed with status {status}. {detail}".strip()
        if 400 <= status < 500 and status != 429:
            raise NodePermanentError(msg)
        raise NodeTransientError(msg)
    payload = response.json() or {}
    return payload.get("data") or payload


def _register_as_new_asset(
    ctx: NodeContext,
    log,
    *,
    output: dict[str, Any],
    index: int,
    parent_asset_id: str,
    source_rep_id: str | None,
    purpose: str,
    derived_bucket: str,
    parent_title: str,
    clip: Any = None,
) -> dict[str, Any]:
    """Register the rendition as its own asset and link it DERIVED_FROM the parent.

    The new asset's id is minted by the asset service, so the Derived key is
    addressed under the PARENT asset (where the bytes conceptually come from) with
    a representation id derived from the run; the new asset's source/original
    representation points at that managed object.
    """
    rep_id = rendition_representation_id(ctx.node_run_id or ctx.execution_id, index)
    dst_key = derived_object_key(ctx.tenant_id, parent_asset_id, rep_id, rendition_filename(output))
    dst_uri = _copy_to_derived(
        ctx, log, output=output, derived_bucket=derived_bucket, dst_key=dst_key
    )
    size = _size_bytes(ctx, derived_bucket, dst_key)
    ratio = str(output.get("aspect_ratio") or "")
    title = (
        f"{parent_title} — {ratio_label(ratio)}".strip(" —")
        if parent_title
        else (f"Reframed {ratio_label(ratio)}".strip())
    )
    body: dict[str, Any] = {
        "source": "pipeline",
        "storageLocation": ctx.assets.location(dst_uri),
        "classification": {
            "mediaType": "video",
            "format": str(output.get("container") or "MP4").lower(),
            "grouping": "standalone",
        },
        "title": title,
        "tags": ["reframe", ratio],
        "size": size,
        "contentType": str(output.get("content_type") or "video/mp4"),
        "producedBy": {
            "kind": "node_run",
            "pipelineRunId": ctx.execution_id,
            "nodeRunId": ctx.node_run_id,
        },
        # Already a derivative of registered content: never a duplicate of anything.
        "dedupStrategy": "independent_copy",
    }
    created = _post(ctx, "/v1/assets", body, "Asset registration")
    new_asset_id = created.get("assetId") or created.get("asset_id")
    if not new_asset_id:
        raise NodePermanentError(f"Asset registration returned no assetId: {created!r}")
    new_rep_id = created.get("representationId") or created.get("representation_id") or ""

    _post(
        ctx,
        f"/v1/assets/{new_asset_id}/relationships",
        {
            "targetAssetId": parent_asset_id,
            "type": "DERIVED_FROM",
            "metadata": {
                "derivation": "reframe",
                "purpose": purpose,
                "aspectRatio": ratio,
                "framing": output.get("framing_label", ""),
                **({"sourceRepresentationId": source_rep_id} if source_rep_id else {}),
                "technical": rendition_technical(output, clip).get("reframe", {}),
            },
        },
        "DERIVED_FROM relationship",
    )
    log.info(
        JOURNAL_DERIVED_ASSET_CREATED,
        extra={
            "journal_event": JOURNAL_DERIVED_ASSET_CREATED,
            "parent_asset_id": parent_asset_id,
            "asset_id": new_asset_id,
            "aspect_ratio": ratio,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return {
        "asset_id": new_asset_id,
        "parent_asset_id": parent_asset_id,
        "representation_id": new_rep_id,
        "version_id": created.get("versionId") or created.get("version_id"),
        "purposes": ["source/original"],
        "aspect_ratio": ratio,
        "framing_label": output.get("framing_label", ""),
        "width": output.get("width"),
        "height": output.get("height"),
        "uri": dst_uri,
        "size_bytes": size,
        "title": title,
        "save_as": SAVE_AS_NEW_ASSET,
    }
