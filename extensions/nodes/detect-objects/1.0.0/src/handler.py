"""detect-objects 1.0.0: find objects or labels in asset images with a platform vision model.

A spend step (each vision call is billed), so the guards come first:

* The cap is the tenant's ``pipelines.maxVisionItemsPerStep``; ``max_images`` can only lower
  it. It is checked on the picked images before the first vision call, dry run included.
* Images are picked with the shared target settings (``resolve_targets``) under
  ``scope: representations``; with no pick in the settings or on the item, the asset's
  ``proxy/viewing`` representation. ``scope: asset`` is a setup error: the node looks at
  picked images, never at "every file".
* The image URI is the first ``s3://`` location of the chosen representation
  (``primary_s3_location``), or a root-addressed location turned into one
  (``StorageRoots.uri_of``). The route accepts only the tenant's Derived ``tenant/{t}/assets/``
  and pipeline ``executions/{t}/`` prefixes, so an image with no ``s3://`` location or one
  outside them is ``refused`` per image and never sent.
* Images go 8 per call (the route's maximum, fixed in code: Q32).

A 4xx from the route (a model that is not an internal-lambda vision model, a bad request)
fails the step with the route's message: every batch would get the same answer. Other errors
(throttling, 5xx) propagate for the runtime's retry.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.locations import MANAGED_DERIVED, MANAGED_PIPELINE_DATA  # noqa: E402
from medialake_node_core.models import VISION_MAX_IMAGES, ModelInvocationError  # noqa: E402
from medialake_node_core.rep_reuse import primary_s3_location  # noqa: E402
from medialake_node_core.targets import (  # noqa: E402
    SCOPE_REPRESENTATIONS,
    resolve_targets,
    to_items,
)
from medialake_node_core.tenant_settings import item_cap, read_pipeline_guards  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})
DEFAULT_PURPOSES = ("proxy/viewing",)

NO_S3_LOCATION = "NO_S3_LOCATION"
OUTSIDE_PREFIX = "IMAGE_OUTSIDE_ALLOWED_PREFIX"
NOT_SENT_ROUTE_ERROR = "NOT_SENT_ROUTE_ERROR"
REP_NOT_FOUND = "REPRESENTATION_NOT_FOUND"
NO_RESULT = "NO_RESULT"


class _CachedAssets:
    """``ctx.assets`` with ``list_representations`` read once per asset."""

    def __init__(self, assets: Any) -> None:
        self._assets = assets
        self._cache: dict[str, list[dict[str, Any]]] = {}

    def list_representations(self, asset_id: str) -> list[dict[str, Any]]:
        if asset_id not in self._cache:
            self._cache[asset_id] = self._assets.list_representations(asset_id)
        return self._cache[asset_id]


def _rep_id(rep: dict[str, Any]) -> str:
    return str(rep.get("representationId") or rep.get("representation_id") or "")


def _image_uri(rep: dict[str, Any], roots: Any) -> str:
    """The first ``s3://`` location, else the first root-addressed one the roots know."""
    uri, _, _ = primary_s3_location(rep)
    if uri:
        return uri
    for component in rep.get("components") or []:
        if not isinstance(component, dict):
            continue
        for location in component.get("locations") or []:
            if isinstance(location, dict) and roots is not None:
                found = roots.uri_of(location) or ""
                if found.startswith("s3://"):
                    return found
    return ""


def _allowed_prefixes(roots: Any, tenant_id: str) -> list[str]:
    """The two prefixes the vision route reads (``visionImagePrefixes`` in ``vision.ts``)."""
    buckets = getattr(roots, "buckets", None) or {}
    out = []
    if buckets.get(MANAGED_DERIVED):
        out.append(f"s3://{buckets[MANAGED_DERIVED]}/tenant/{tenant_id}/assets/")
    if buckets.get(MANAGED_PIPELINE_DATA):
        out.append(f"s3://{buckets[MANAGED_PIPELINE_DATA]}/executions/{tenant_id}/")
    return out


def _under(uri: str, prefixes: list[str]) -> bool:
    # The route's rule (assertImagesAllowed): beyond the prefix, and not a folder.
    return any(uri.startswith(p) and len(uri) > len(p) for p in prefixes) and not uri.endswith("/")


def _refused(asset_id: str, rep_id: str, code: str, reason: str) -> dict[str, Any]:
    return {"asset_id": asset_id, "representation_id": rep_id, "code": code, "reason": reason}


def _int_option(config: dict[str, Any], name: str, low: int, high: int) -> int | None:
    value = config.get(name)
    if value in (None, ""):
        return None
    try:
        number = int(value)
        if isinstance(value, bool) or number != float(value):
            raise ValueError
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be a whole number from {low} to {high}.") from None
    if not low <= number <= high:
        raise NodePermanentError(f"{name} must be from {low} to {high}; got {number}.")
    return number


def _threshold(config: dict[str, Any]) -> float | None:
    value = config.get("threshold")
    if value in (None, ""):
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
    except (TypeError, ValueError):
        raise NodePermanentError("threshold must be a number from 0 to 1.") from None
    if not 0 <= number <= 1:
        raise NodePermanentError(f"threshold must be from 0 to 1; got {number}.")
    return number


def _labels(row: dict[str, Any]) -> list[dict[str, Any]]:
    """``detections`` (with boxes) or ``labels``, as ``{label, score, box?}``."""
    raw = row.get("detections")
    if not isinstance(raw, list):
        raw = row.get("labels") if isinstance(row.get("labels"), list) else []
    out = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {"label": item.get("label"), "score": item.get("score")}
        if isinstance(item.get("box"), dict):
            entry["box"] = item["box"]
        out.append(entry)
    return out


def _output(detections, refused, calls, task, model_id, dry_run) -> dict[str, Any]:
    return {
        "detections": detections,
        "refused": refused,
        "detections_count": len(detections),
        "refused_count": len(refused),
        "calls": calls,
        "task": task,
        "model_id": model_id,
        "dry_run": dry_run,
        "items": to_items(detections),
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Check the guards, pick and check the images, send them 8 per call, report each."""
    log = ctx.logger if ctx.logger else logger
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    ctx.config = config
    data = inputs.data or {}

    model = config.get("model")
    if not model:
        raise NodePermanentError("Pick a model: a vision model on the internal-lambda transport.")
    top_k = _int_option(config, "top_k", 1, 20)
    threshold = _threshold(config)
    scope = str(config.get("scope") or SCOPE_REPRESENTATIONS).strip().lower()
    if scope != SCOPE_REPRESENTATIONS:
        raise NodePermanentError(
            f"Detect Objects looks at picked images: scope must be 'representations', not '{scope}'."
        )
    config["scope"] = scope
    dry_run = read_flag(config, "dry_run")
    fail_on_refused = read_flag(config, "fail_on_refused")
    if ctx.assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")
    if ctx.models is None and not dry_run:
        raise NodePermanentError("Models client is not configured on the node context.")

    # The tenant cap. A failed read raises and the step fails before any call.
    limit = read_pipeline_guards(ctx.http, ctx.tenant_id).max_vision_items_per_step
    cap = item_cap(config.get("max_images"), limit)

    assets = _CachedAssets(ctx.assets)
    targets = resolve_targets(
        config, data, assets, default_scope=SCOPE_REPRESENTATIONS, default_purposes=DEFAULT_PURPOSES
    )
    images = [(t.asset_id, rep_id) for t in targets for rep_id in t.representation_ids]
    if not images:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError("Nothing to look at: no image was picked or found upstream.")
        return NodeOutput(data=_output([], [], 0, "", "", dry_run))
    if len(images) > cap:
        raise NodePermanentError(
            f"{len(images)} images is over the limit of {cap} per step (tenant limit {limit}). "
            "No model was called."
        )

    roots = getattr(ctx.assets, "storage_roots", None)
    prefixes = _allowed_prefixes(roots, ctx.tenant_id)
    if not prefixes:
        raise NodePermanentError(
            "The Derived and pipeline buckets are unknown, so no image can be checked."
        )

    refused: list[dict[str, Any]] = []
    sendable: list[tuple[str, str, str]] = []  # (asset_id, rep_id, uri)
    for asset_id, rep_id in images:
        rep = next((r for r in assets.list_representations(asset_id) if _rep_id(r) == rep_id), None)
        if rep is None:
            refused.append(_refused(asset_id, rep_id, REP_NOT_FOUND, "not on the asset"))
            continue
        uri = _image_uri(rep, roots)
        if not uri:
            refused.append(_refused(asset_id, rep_id, NO_S3_LOCATION, "no s3:// location"))
        elif not _under(uri, prefixes):
            refused.append(_refused(asset_id, rep_id, OUTSIDE_PREFIX, uri))
        else:
            sendable.append((asset_id, rep_id, uri))

    detections: list[dict[str, Any]] = []
    calls, task, model_id = 0, "", ""
    if dry_run:
        detections = [
            {
                "asset_id": a,
                "representation_id": r,
                "image": u,
                "width": 0,
                "height": 0,
                "labels": [],
            }
            for a, r, u in sendable
        ]
    for start in range(0, 0 if dry_run else len(sendable), VISION_MAX_IMAGES):
        batch = sendable[start : start + VISION_MAX_IMAGES]
        try:
            answer = ctx.models.vision(
                model, [u for _, _, u in batch], top_k=top_k, threshold=threshold
            )
        except ModelInvocationError as err:
            status = err.status_code or 0
            if 400 <= status < 500 and status != 429:
                raise NodePermanentError(
                    f"The vision route refused the call ({err.code or status}): {err}"
                ) from err
            if calls == 0:
                raise  # nothing was paid for yet: the runtime retry is safe
            # A retry would pay again for the batches already sent. List the rest as refused.
            reason = f"{err.code or status}: {err}"
            for asset_id, rep_id, _uri in sendable[start:]:
                refused.append(_refused(asset_id, rep_id, NOT_SENT_ROUTE_ERROR, reason))
            break
        calls += 1
        task = str(answer.get("task") or task)
        model_id = str(answer.get("model") or model_id)
        rows = {
            str(r.get("reference")): r for r in (answer.get("results") or []) if isinstance(r, dict)
        }
        for asset_id, rep_id, uri in batch:
            row = rows.get(uri)
            if row is None:
                refused.append(
                    _refused(asset_id, rep_id, NO_RESULT, "the model returned no result")
                )
                continue
            detections.append(
                {
                    "asset_id": asset_id,
                    "representation_id": rep_id,
                    "image": uri,
                    "width": row.get("width") or 0,
                    "height": row.get("height") or 0,
                    "labels": _labels(row),
                }
            )

    log.info(
        "OBJECTS_DETECTED",
        extra={
            "journal_event": "OBJECTS_DETECTED",
            "images": len(images),
            "detections_count": len(detections),
            "refused_count": len(refused),
            "calls": calls,
            "dry_run": dry_run,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    if refused and fail_on_refused:
        codes = sorted({str(r["code"]) for r in refused})
        raise NodePermanentError(
            f"{len(refused)} of {len(images)} images were refused ({', '.join(codes)}); "
            f"{len(detections)} have results."
        )
    return NodeOutput(data=_output(detections, refused, calls, task, model_id, dry_run))
