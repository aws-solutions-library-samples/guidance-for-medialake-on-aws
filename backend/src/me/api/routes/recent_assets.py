"""GET/POST /me/recent-assets — per-user recently touched assets.

Backs the "My Recent Assets" dashboard widget. The frontend fires
``POST /me/recent-assets`` when a user opens (or edits) an asset; the record
carries a small denormalized snapshot (name + assetType) so the widget can
render without per-item lookups. The list is a per-user ring buffer capped at
``MeRepository.MAX_RECENT_ASSETS`` — re-touching an asset refreshes its entry
in place rather than duplicating it.
"""

import os

from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import MetricUnit
from domain.events import RecentAssetsCleared
from handler import app, tracer
from repository import MeRepository

from models import RecordRecentAssetRequest
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.request_context import require_tenant_id

# Environment variables
_TABLE_NAME = os.environ.get("ME_TABLE_NAME", "")

# Initialize repository
_repository = MeRepository(_TABLE_NAME)


@app.get("/me/recent-assets")
@tracer.capture_method
def get_recent_assets(
    page_size: int = Query(
        default=20, ge=1, le=50, alias="pageSize", description="Items to return"
    ),
):
    """Get the user's recently touched assets, newest first."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info("Getting recent assets", extra={"user_id": user_id, "page_size": page_size})
    metrics.add_metric(name="GetRecentAssets", unit=MetricUnit.Count, value=1)

    recent = _repository.get_recent_assets(tenant_id, user_id, limit=page_size)

    # The list is a capped ring buffer (max 50) — never more than one page.
    return paginated_response(
        items=recent,
        next_cursor=None,
        has_more=False,
        page_size=page_size,
    )


@app.post("/me/recent-assets")
@tracer.capture_method
def record_recent_asset():
    """Record an asset touch (view/edit) for the recent-assets list."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    request = parse_request_body(app, RecordRecentAssetRequest)

    logger.info(
        "Recording recent asset",
        extra={"user_id": user_id, "asset_id": request.assetId, "action": request.action},
    )
    metrics.add_metric(name="RecordRecentAsset", unit=MetricUnit.Count, value=1)

    record = _repository.record_recent_asset(
        tenant_id,
        user_id,
        asset_id=request.assetId,
        action=request.action,
        name=request.name,
        asset_type=request.assetType,
    )

    return json_response(record, status_code=201)


@app.delete("/me/recent-assets")
@tracer.capture_method
def clear_recent_assets():
    """Clear the user's entire recent-assets view history (privacy)."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    removed = _repository.clear_recent_assets(tenant_id, user_id)

    logger.info("Recent assets cleared", extra={"user_id": user_id, "removed": removed})
    metrics.add_metric(name="RecentAssetsCleared", unit=MetricUnit.Count, value=1)

    if removed:
        publish_event(
            RecentAssetsCleared(user_id=user_id, tenant_id=tenant_id, removed_count=removed)
        )

    return no_content_response()


@app.delete("/me/recent-assets/<asset_id>")
@tracer.capture_method
def remove_recent_asset(asset_id: str):
    """Remove a single recent-asset record.

    Idempotent (204 whether or not a record existed) — the widget fires this
    fire-and-forget to prune entries whose asset no longer exists, so a
    concurrent prune must not surface as an error.
    """
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    deleted = _repository.remove_recent_asset(tenant_id, user_id, asset_id)

    logger.info(
        "Recent asset removed",
        extra={"user_id": user_id, "asset_id": asset_id, "existed": deleted},
    )
    metrics.add_metric(name="RemoveRecentAsset", unit=MetricUnit.Count, value=1)

    return no_content_response()
