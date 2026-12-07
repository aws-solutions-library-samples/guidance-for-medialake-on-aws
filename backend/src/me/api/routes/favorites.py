"""GET/POST /me/favorites, DELETE /me/favorites/<item_type>/<item_id> — Favorites routes."""

import os

from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import MetricUnit
from domain.events import FavoriteAdded, FavoriteRemoved
from handler import app, tracer
from repository import MeRepository

from models import CreateFavoriteRequest
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError, ValidationError
from shared_utilities.request_context import require_tenant_id

# Environment variables
_TABLE_NAME = os.environ.get("ME_TABLE_NAME", "")

# Initialize repository
_repository = MeRepository(_TABLE_NAME)


@app.get("/me/favorites")
@tracer.capture_method
def get_favorites(
    item_type: str | None = Query(
        default=None, alias="itemType", description="Filter by item type"
    ),
    page_size: int = Query(
        default=50, ge=1, le=100, alias="pageSize", description="Items per page"
    ),
    cursor: str | None = Query(default=None, description="Pagination cursor"),
    item_ids: list[str] | None = Query(
        default=None,
        alias="itemIds",
        description=(
            "Item ids, comma-separated or repeated (at most 100; needs itemType). "
            "Answers which of them are favorites, unpaginated."
        ),
    ),
):
    """Get user favorites, or which of the given items are favorites."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info(
        "Getting favorites",
        extra={"user_id": user_id, "item_type": item_type, "page_size": page_size},
    )
    metrics.add_metric(name="GetFavorites", unit=MetricUnit.Count, value=1)

    if item_ids is not None:
        if not item_type:
            raise ValidationError("itemIds needs itemType", field="itemType")
        if cursor:
            raise ValidationError("itemIds is not paginated", field="cursor")
        ids = [part.strip() for value in item_ids for part in value.split(",") if part.strip()]
        found = _repository.get_favorites_for_items(tenant_id, user_id, item_type, ids)
        return paginated_response(
            items=found, next_cursor=None, has_more=False, page_size=len(found)
        )

    favorites, next_cursor = _repository.get_favorites(
        tenant_id,
        user_id,
        item_type=item_type,
        limit=page_size,
        cursor=cursor,
    )

    return paginated_response(
        items=favorites,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
    )


@app.post("/me/favorites")
@tracer.capture_method
def add_favorite():
    """Add a favorite."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info("Adding favorite", extra={"user_id": user_id})
    metrics.add_metric(name="AddFavorite", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, CreateFavoriteRequest)

    try:
        favorite = _repository.add_favorite(
            tenant_id,
            user_id,
            item_id=request.itemId,
            item_type=request.itemType,
            metadata=request.metadata.model_dump() if request.metadata else None,
        )

        publish_event(
            FavoriteAdded(
                user_id=user_id,
                tenant_id=tenant_id,
                item_id=request.itemId,
                item_type=request.itemType,
            )
        )

        return json_response(favorite, status_code=201)

    except ValueError as e:
        if "DUPLICATE_FAVORITE" in str(e):
            return error_response(
                409, "DUPLICATE_FAVORITE", "This item is already in your favorites."
            )
        raise


@app.delete("/me/favorites/<item_type>/<item_id>")
@tracer.capture_method
def remove_favorite(item_type: str, item_id: str):
    """Remove a favorite."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info(
        "Removing favorite",
        extra={"user_id": user_id, "item_type": item_type, "item_id": item_id},
    )
    metrics.add_metric(name="RemoveFavorite", unit=MetricUnit.Count, value=1)

    deleted = _repository.remove_favorite(tenant_id, user_id, item_id, item_type)

    if not deleted:
        raise NotFoundError("Favorite not found")

    publish_event(
        FavoriteRemoved(user_id=user_id, tenant_id=tenant_id, item_id=item_id, item_type=item_type)
    )

    return no_content_response()
