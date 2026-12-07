"""Asset reclassification pipeline node.

Corrects an asset's closed ``mediaType`` after ingest via
``PATCH /v1/assets/{assetId}/classification``.

Why this exists: the connector classifies at ingest from magic bytes with a
filename-extension fallback, so an extensionless object, an octet-stream upload or a
mislabelled file lands as ``other`` — and ``other`` matches no default pipeline, so
the asset gets no proxy, no thumbnail and no metadata. Because ``asset_type`` was
written once at registration, that outcome used to be permanent.

This node lets a pipeline that has actually inspected the content (a probe, or a
model asked to judge a rendered preview) write the verdict back. The value can be a
literal or read from an upstream node's output via ``mediaTypeSourcePath``, which is
what makes "render, judge, then apply" expressible as a pipeline.

Two safety properties worth knowing:

* ``onlyIfCurrentlyOther`` (on by default) is enforced **server-side** via the
  request's ``onlyIf`` guard, so a broad triage pipeline cannot silently retype
  assets the connector already identified confidently — and the check cannot race
  against a concurrent write the way a client-side comparison would.
* ``failOnInvalid`` is **off** by default: an inconclusive judgement reports
  ``skipped`` rather than failing the run, because a triage pass over a large
  library should not abort on one indecisive asset.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

# Add src to path for sibling module imports (parity with other Python nodes).
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside Lambda (unit tests /
# local runs). In the deployed artifact the layer is already importable.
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

__all__ = ["handler", "MEDIA_TYPES", "resolve_media_type", "dig"]

logger = logging.getLogger(__name__)

# The closed mediaType vocabulary the Asset Service accepts. Kept here so an
# unresolvable judgement is rejected before the HTTP call rather than surfacing as
# an opaque 422.
MEDIA_TYPES = frozenset(
    {
        "video",
        "audio",
        "image",
        "timed_text",
        "document",
        "project",
        "model",
        "data",
        "archive",
        "other",
    }
)


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def dig(data: dict[str, Any], path: str) -> Any:
    """Read a dot-path out of a nested payload, or ``None`` if absent.

    Mirrors the ``sourcePath`` convention used by ``update-asset-metadata`` so node
    authors get the same behaviour across asset-operations nodes.
    """
    if not path:
        return None
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str | None:
    """Resolve the target asset id from config, then the upstream ingest payload."""
    configured = config.get("assetId") or config.get("asset_id")
    if isinstance(configured, str) and configured.strip() and "{{" not in configured:
        return configured.strip()

    detail = _as_record(data.get("detail"))
    for candidate in (
        detail.get("asset_id"),
        detail.get("assetId"),
        data.get("asset_id"),
        data.get("assetId"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def resolve_media_type(config: dict[str, Any], data: dict[str, Any]) -> tuple[str | None, str]:
    """Resolve the target media type.

    A source path wins over the literal, so an upstream probe or model-judgement
    node can decide while the literal stays available as a static default.

    Returns:
        ``(media_type, origin)`` where ``origin`` is ``"source_path"``,
        ``"config"`` or ``"unresolved"``. ``media_type`` is ``None`` when nothing
        resolved or the value is not in the closed vocabulary.
    """
    source_path = str(config.get("mediaTypeSourcePath") or "").strip()
    if source_path:
        value = dig(data, source_path)
        if isinstance(value, str) and value.strip().lower() in MEDIA_TYPES:
            return value.strip().lower(), "source_path"
        if value is not None:
            # Resolved to something, but not a legal media type — do not silently
            # fall back to the literal, or a bad verdict would be masked.
            return None, "unresolved"

    literal = str(config.get("mediaType") or "").strip().lower()
    if literal in MEDIA_TYPES:
        return literal, "config"
    return None, "unresolved"


def _resolve_optional_text(config: dict[str, Any], data: dict[str, Any], *, literal_key: str, path_key: str) -> str | None:
    """Prefer a dot-path value, falling back to the configured literal."""
    source_path = str(config.get(path_key) or "").strip()
    if source_path:
        value = dig(data, source_path)
        if isinstance(value, str) and value.strip():
            return value.strip()
    literal = config.get(literal_key)
    if isinstance(literal, str) and literal.strip():
        return literal.strip()
    return None


def _resolve_confidence(config: dict[str, Any], data: dict[str, Any]) -> float | None:
    """Read a 0-1 confidence score from the configured dot-path, if any."""
    source_path = str(config.get("confidenceSourcePath") or "").strip()
    if not source_path:
        return None
    value = dig(data, source_path)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    score = float(value)
    if not 0.0 <= score <= 1.0:
        return None
    return score


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Apply a corrected mediaType to the asset.

    Returns:
        NodeOutput whose ``data`` carries ``asset_id``, ``media_type``,
        ``previous_media_type``, ``changed`` and ``skipped``.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id = resolve_asset_id(config, data)
    if not asset_id:
        raise ValueError(
            "Missing or unresolved asset_id; set config.assetId or provide an "
            "ingest payload carrying detail.asset_id."
        )

    fail_on_invalid = bool(config.get("failOnInvalid", False))
    media_type, origin = resolve_media_type(config, data)

    if media_type is None:
        message = (
            "Could not resolve a valid mediaType. Set config.mediaType, or point "
            "config.mediaTypeSourcePath at an upstream value that is one of "
            f"{sorted(MEDIA_TYPES)}."
        )
        if fail_on_invalid:
            raise ValueError(message)
        log.warning(
            "asset-reclassify: skipping — no valid mediaType resolved",
            extra={
                "asset_id": asset_id,
                "reason": message,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "asset_id": asset_id,
                "media_type": None,
                "previous_media_type": None,
                "changed": False,
                "skipped": True,
                "skipped_reason": message,
            }
        )

    # Enforced server-side so it cannot race a concurrent write.
    only_if = ["other"] if bool(config.get("onlyIfCurrentlyOther", True)) else None

    reason = _resolve_optional_text(
        config, data, literal_key="reason", path_key="reasonSourcePath"
    )
    confidence = _resolve_confidence(config, data)

    log.info(
        "asset-reclassify: applying corrected mediaType",
        extra={
            "asset_id": asset_id,
            "media_type": media_type,
            "media_type_origin": origin,
            "only_if": only_if,
            "confidence": confidence,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    result = ctx.assets.reclassify_asset(
        asset_id=asset_id,
        media_type=media_type,
        reason=reason,
        confidence=confidence,
        only_if=only_if,
    )

    log.info(
        "ASSET_RECLASSIFIED",
        extra={
            "journal_event": "ASSET_RECLASSIFIED",
            "asset_id": asset_id,
            "before": result.get("previous_media_type"),
            "after": result.get("media_type"),
            "changed": result.get("changed"),
            "skipped": result.get("skipped"),
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": result.get("asset_id", asset_id),
            "media_type": result.get("media_type", media_type),
            "previous_media_type": result.get("previous_media_type", ""),
            "changed": bool(result.get("changed", False)),
            "skipped": bool(result.get("skipped", False)),
            "skipped_reason": result.get("skipped_reason", ""),
            "media_type_origin": origin,
        }
    )
