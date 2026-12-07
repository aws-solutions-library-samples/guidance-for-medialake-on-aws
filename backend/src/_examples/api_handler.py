"""Assets API Lambda handler example with full CRUD and sub-resources.

This example demonstrates the complete API Lambda pattern for Media Lake:
- One Lambda per root resource (/assets)
- Proxy integration handles all sub-routes
- Pydantic validation for all requests/responses
- Query parameters, path parameters, request bodies
- Sub-resources and actions
- AWS Powertools integration
"""

import os
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import (
    APIGatewayRestResolver,
    Response,
    content_types,
)
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    NotFoundError,
)
from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.logging import correlation_paths
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.parser import ValidationError
from aws_lambda_powertools.utilities.typing import LambdaContext
from pydantic import BaseModel, Field, field_validator, model_validator

# =============================================================================
# Configuration
# =============================================================================

RESOURCE_NAME = "assets"

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=True)

TABLE_NAME = os.environ.get("TABLE_NAME", "")
BUCKET_NAME = os.environ.get("BUCKET_NAME", "")
# Naming inputs must never carry hardcoded fallbacks — a missing value fails
# fast at cold start instead of flowing into resource names. In real handlers
# use shared_utilities.config_utils.get_env("ENVIRONMENT", required=True).
ENVIRONMENT = os.environ["ENVIRONMENT"]


# =============================================================================
# Enums
# =============================================================================


class AssetType(StrEnum):
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    DOCUMENT = "document"


class AssetStatus(StrEnum):
    UPLOADING = "uploading"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    ARCHIVED = "archived"


# =============================================================================
# Pydantic Models - Requests
# =============================================================================


class CreateAssetRequest(BaseModel):
    """Request model for creating an asset."""

    name: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Asset display name",
        examples=["vacation-photo.jpg"],
    )
    asset_type: AssetType = Field(
        ...,
        description="Type of asset",
    )
    description: str | None = Field(
        default=None,
        max_length=2000,
        description="Optional description",
    )
    tags: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="Tags for categorization",
    )
    collection_ids: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Collections to add asset to",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Custom metadata",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("Name cannot be empty or whitespace")
        return v.strip()

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v: list[str]) -> list[str]:
        validated = []
        for tag in v:
            tag = tag.strip().lower()
            if len(tag) > 50:
                raise ValueError(f"Tag too long: {tag[:20]}...")
            if tag:
                validated.append(tag)
        return list(set(validated))

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, v: dict) -> dict:
        if len(v) > 100:
            raise ValueError("Maximum 100 metadata fields")
        return v


class UpdateAssetRequest(BaseModel):
    """Request model for partial asset update."""

    name: str | None = Field(default=None, min_length=1, max_length=500)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = Field(default=None, max_length=50)
    metadata: dict[str, Any] | None = Field(default=None)
    status: AssetStatus | None = Field(default=None)

    @model_validator(mode="after")
    def check_at_least_one_field(self) -> "UpdateAssetRequest":
        if all(
            v is None for v in [self.name, self.description, self.tags, self.metadata, self.status]
        ):
            raise ValueError("At least one field must be provided for update")
        return self


class AddTagsRequest(BaseModel):
    """Request model for adding tags."""

    tags: list[str] = Field(..., min_length=1, max_length=20)


class BatchDeleteRequest(BaseModel):
    """Request model for batch delete."""

    ids: list[str] = Field(..., min_length=1, max_length=100)
    hard_delete: bool = Field(default=False)


class SearchRequest(BaseModel):
    """Request model for search."""

    query: str = Field(..., min_length=1, max_length=500)
    asset_types: list[AssetType] | None = None
    tags: list[str] | None = None
    status: AssetStatus | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


# =============================================================================
# Pydantic Models - Responses
# =============================================================================


class AssetResponse(BaseModel):
    """Response model for an asset."""

    id: str
    name: str
    asset_type: AssetType
    status: AssetStatus
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    thumbnail_url: str | None = None
    download_url: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    file_size: int | None = None
    mime_type: str | None = None
    created_at: str
    updated_at: str
    created_by: str | None = None


class AssetListResponse(BaseModel):
    """Paginated list of assets."""

    items: list[AssetResponse]
    next_cursor: str | None = None
    total: int | None = None
    has_more: bool = False


class VersionResponse(BaseModel):
    """Response for asset version."""

    version_id: str
    asset_id: str
    version_number: int
    created_at: str
    created_by: str | None = None
    file_size: int | None = None
    is_current: bool = False


class BatchOperationResponse(BaseModel):
    """Response for batch operations."""

    successful: int
    failed: int
    errors: list[dict[str, Any]] = Field(default_factory=list)


class SearchResponse(BaseModel):
    """Search results response."""

    query: str
    total_hits: int
    items: list[AssetResponse]
    took_ms: int


# =============================================================================
# Helper Functions
# =============================================================================


def get_tenant_id() -> str:
    """Extract tenant ID from request context."""
    authorizer = app.current_event.request_context.authorizer
    if authorizer and "claims" in authorizer:
        return authorizer["claims"].get("custom:tenant_id", "default")
    return app.current_event.get_header_value("X-Tenant-Id") or "default"


def get_user_id() -> str:
    """Extract user ID from request context."""
    authorizer = app.current_event.request_context.authorizer
    if authorizer and "claims" in authorizer:
        return authorizer["claims"].get("sub", "anonymous")
    return "anonymous"


def validate_uuid(value: str, field_name: str = "id") -> UUID:
    """Validate and parse UUID."""
    try:
        return UUID(value)
    except ValueError as e:
        raise BadRequestError(f"Invalid {field_name} format. Expected UUID.") from e


def parse_request_body(model: type[BaseModel]) -> BaseModel:
    """Parse and validate request body with Pydantic."""
    try:
        body = app.current_event.json_body or {}
        return model.model_validate(body)
    except ValidationError as e:
        errors = e.errors()
        first = errors[0] if errors else {}
        field = ".".join(str(loc) for loc in first.get("loc", []))
        message = first.get("msg", "Validation failed")
        raise BadRequestError(f"{field}: {message}" if field else message) from None


def json_response(data: BaseModel, status_code: int = 200) -> Response:
    """Create JSON response from Pydantic model."""
    return Response(
        status_code=status_code,
        content_type=content_types.APPLICATION_JSON,
        body=data.model_dump_json(exclude_none=True),
    )


# =============================================================================
# Routes - Collection (GET /assets, POST /assets)
# =============================================================================


@app.get(f"/{RESOURCE_NAME}")
@tracer.capture_method
def list_assets(
    limit: int = Query(default=20, ge=1, le=100, description="Items per page"),
    cursor: str | None = Query(default=None, description="Pagination cursor"),  # noqa: ARG001
    asset_type: str | None = Query(default=None, alias="type", description="Filter by type"),
    status: str | None = Query(default=None, description="Filter by status"),
    tag: str | None = Query(default=None, description="Filter by tag"),  # noqa: ARG001
    collection_id: str | None = Query(default=None, description="Filter by collection"),  # noqa: ARG001
    sort_by: str = Query(default="created_at", description="Sort field"),  # noqa: ARG001
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),  # noqa: ARG001
) -> dict[str, Any]:
    """List assets with pagination and filtering.

    Query Parameters:
        limit: Number of items (1-100, default 20)
        cursor: Pagination cursor for next page
        type: Filter by asset type (image, video, audio, document)
        status: Filter by status (uploading, processing, ready, failed, archived)
        tag: Filter by tag
        collection_id: Filter by collection membership
        sort_by: Sort field (created_at, updated_at, name)
        sort_order: Sort order (asc, desc)

    Returns:
        Paginated list of assets
    """
    tenant_id = get_tenant_id()

    logger.info(
        "Listing assets",
        extra={
            "tenant_id": tenant_id,
            "limit": limit,
            "asset_type": asset_type,
            "status": status,
        },
    )

    tracer.put_annotation("tenant_id", tenant_id)
    metrics.add_metric(name="ListAssets", unit=MetricUnit.Count, value=1)

    # TODO: Query database
    # assets = repository.list_assets(tenant_id=tenant_id, limit=limit, ...)

    # Simulated response
    items = [
        AssetResponse(
            id=str(uuid4()),
            name="Sample Asset",
            asset_type=AssetType.IMAGE,
            status=AssetStatus.READY,
            tags=["sample"],
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
        )
    ]

    return AssetListResponse(
        items=items,
        next_cursor=None,
        total=len(items),
        has_more=False,
    ).model_dump()


@app.post(f"/{RESOURCE_NAME}")
@tracer.capture_method
def create_asset() -> Response:
    """Create a new asset.

    Request Body:
        name: Asset name (required)
        asset_type: Type (image, video, audio, document)
        description: Optional description
        tags: List of tags
        collection_ids: Collections to add to
        metadata: Custom metadata

    Returns:
        Created asset with 201 status
    """
    tenant_id = get_tenant_id()
    user_id = get_user_id()
    request = parse_request_body(CreateAssetRequest)

    logger.info(
        "Creating asset",
        extra={
            "tenant_id": tenant_id,
            # `asset_name`, not `name`: `name` is a reserved LogRecord attribute and
            # `logging` raises KeyError rather than dropping it. This file is read as
            # the pattern to copy, so the mistake propagates.
            "asset_name": request.name,
            "asset_type": request.asset_type.value,
        },
    )

    metrics.add_metric(name="CreateAsset", unit=MetricUnit.Count, value=1)
    metrics.add_dimension(name="AssetType", value=request.asset_type.value)

    # TODO: Save to database
    new_id = str(uuid4())
    tracer.put_annotation("created_asset_id", new_id)

    response = AssetResponse(
        id=new_id,
        name=request.name,
        asset_type=request.asset_type,
        status=AssetStatus.UPLOADING,
        description=request.description,
        tags=request.tags,
        metadata=request.metadata,
        created_at=datetime.now(UTC).isoformat(),
        updated_at=datetime.now(UTC).isoformat(),
        created_by=user_id,
    )

    return json_response(response, status_code=201)


# =============================================================================
# Routes - Single Resource (/assets/{id})
# =============================================================================


@app.get(f"/{RESOURCE_NAME}/<asset_id>")
@tracer.capture_method
def get_asset(asset_id: str) -> dict[str, Any]:
    """Get a single asset by ID.

    Path Parameters:
        asset_id: Asset UUID

    Returns:
        Asset details
    """
    tenant_id = get_tenant_id()
    validated_id = validate_uuid(asset_id, "asset_id")

    logger.info(
        "Getting asset",
        extra={"tenant_id": tenant_id, "asset_id": str(validated_id)},
    )

    tracer.put_annotation("asset_id", str(validated_id))
    metrics.add_metric(name="GetAsset", unit=MetricUnit.Count, value=1)

    # TODO: Fetch from database
    # asset = repository.get_asset(tenant_id, validated_id)
    # if not asset:
    #     raise NotFoundError(f"Asset {asset_id} not found")

    # Simulated - check for "not found" test case
    if asset_id == "00000000-0000-0000-0000-000000000000":
        raise NotFoundError(f"Asset {asset_id} not found")

    return AssetResponse(
        id=str(validated_id),
        name="Sample Asset",
        asset_type=AssetType.IMAGE,
        status=AssetStatus.READY,
        created_at=datetime.now(UTC).isoformat(),
        updated_at=datetime.now(UTC).isoformat(),
    ).model_dump()


@app.put(f"/{RESOURCE_NAME}/<asset_id>")
@tracer.capture_method
def replace_asset(asset_id: str) -> dict[str, Any]:
    """Replace an asset (full update).

    Path Parameters:
        asset_id: Asset UUID

    Request Body:
        Complete asset data (all required fields)

    Returns:
        Updated asset
    """
    tenant_id = get_tenant_id()
    validated_id = validate_uuid(asset_id, "asset_id")
    request = parse_request_body(CreateAssetRequest)

    logger.info(
        "Replacing asset",
        extra={"tenant_id": tenant_id, "asset_id": str(validated_id)},
    )

    tracer.put_annotation("asset_id", str(validated_id))
    metrics.add_metric(name="ReplaceAsset", unit=MetricUnit.Count, value=1)

    return AssetResponse(
        id=str(validated_id),
        name=request.name,
        asset_type=request.asset_type,
        status=AssetStatus.READY,
        description=request.description,
        tags=request.tags,
        metadata=request.metadata,
        created_at=datetime.now(UTC).isoformat(),
        updated_at=datetime.now(UTC).isoformat(),
    ).model_dump()


@app.patch(f"/{RESOURCE_NAME}/<asset_id>")
@tracer.capture_method
def update_asset(asset_id: str) -> dict[str, Any]:
    """Update an asset (partial update).

    Path Parameters:
        asset_id: Asset UUID

    Request Body:
        Partial asset data (only fields to update)

    Returns:
        Updated asset
    """
    tenant_id = get_tenant_id()
    validated_id = validate_uuid(asset_id, "asset_id")
    request = parse_request_body(UpdateAssetRequest)

    logger.info(
        "Updating asset",
        extra={
            "tenant_id": tenant_id,
            "asset_id": str(validated_id),
            "fields": [k for k, v in request.model_dump().items() if v is not None],
        },
    )

    tracer.put_annotation("asset_id", str(validated_id))
    metrics.add_metric(name="UpdateAsset", unit=MetricUnit.Count, value=1)

    return AssetResponse(
        id=str(validated_id),
        name=request.name or "Original Name",
        asset_type=AssetType.IMAGE,
        status=request.status or AssetStatus.READY,
        description=request.description,
        tags=request.tags or [],
        metadata=request.metadata or {},
        created_at=datetime.now(UTC).isoformat(),
        updated_at=datetime.now(UTC).isoformat(),
    ).model_dump()


@app.delete(f"/{RESOURCE_NAME}/<asset_id>")
@tracer.capture_method
def delete_asset(asset_id: str) -> Response:
    """Delete an asset.

    Path Parameters:
        asset_id: Asset UUID

    Returns:
        204 No Content
    """
    tenant_id = get_tenant_id()
    validated_id = validate_uuid(asset_id, "asset_id")

    logger.info(
        "Deleting asset",
        extra={"tenant_id": tenant_id, "asset_id": str(validated_id)},
    )

    tracer.put_annotation("deleted_asset_id", str(validated_id))
    metrics.add_metric(name="DeleteAsset", unit=MetricUnit.Count, value=1)

    return Response(status_code=204, content_type=content_types.APPLICATION_JSON, body="")


# =============================================================================
# Routes - Sub-Resources (/assets/{id}/versions, /assets/{id}/tags)
# =============================================================================


@app.get(f"/{RESOURCE_NAME}/<asset_id>/versions")
@tracer.capture_method
def list_asset_versions(
    asset_id: str,
    limit: int = Query(default=20, ge=1, le=100),  # noqa: ARG001
) -> dict[str, Any]:
    """List versions of an asset.

    Path Parameters:
        asset_id: Asset UUID

    Query Parameters:
        limit: Number of versions to return

    Returns:
        List of versions
    """
    tenant_id = get_tenant_id()
    validated_id = validate_uuid(asset_id, "asset_id")

    logger.info(
        "Listing asset versions",
        extra={"tenant_id": tenant_id, "asset_id": str(validated_id)},
    )

    metrics.add_metric(name="ListAssetVersions", unit=MetricUnit.Count, value=1)

    return {
        "asset_id": str(validated_id),
        "versions": [
            VersionResponse(
                version_id=str(uuid4()),
                asset_id=str(validated_id),
                version_number=1,
                created_at=datetime.now(UTC).isoformat(),
                is_current=True,
            ).model_dump()
        ],
        "total": 1,
    }


@app.get(f"/{RESOURCE_NAME}/<asset_id>/versions/<version_id>")
@tracer.capture_method
def get_asset_version(asset_id: str, version_id: str) -> dict[str, Any]:
    """Get a specific version of an asset.

    Path Parameters:
        asset_id: Asset UUID
        version_id: Version UUID

    Returns:
        Version details
    """
    validated_asset_id = validate_uuid(asset_id, "asset_id")
    validated_version_id = validate_uuid(version_id, "version_id")

    logger.info(
        "Getting asset version",
        extra={
            "asset_id": str(validated_asset_id),
            "version_id": str(validated_version_id),
        },
    )

    return VersionResponse(
        version_id=str(validated_version_id),
        asset_id=str(validated_asset_id),
        version_number=1,
        created_at=datetime.now(UTC).isoformat(),
        is_current=True,
    ).model_dump()


@app.post(f"/{RESOURCE_NAME}/<asset_id>/tags")
@tracer.capture_method
def add_asset_tags(asset_id: str) -> dict[str, Any]:
    """Add tags to an asset.

    Path Parameters:
        asset_id: Asset UUID

    Request Body:
        tags: List of tags to add

    Returns:
        Updated asset with tags
    """
    _ = get_tenant_id()  # Reserved for multi-tenant filtering
    validated_id = validate_uuid(asset_id, "asset_id")
    request = parse_request_body(AddTagsRequest)

    logger.info(
        "Adding tags to asset",
        extra={
            "asset_id": str(validated_id),
            "tags": request.tags,
        },
    )

    metrics.add_metric(name="AddAssetTags", unit=MetricUnit.Count, value=1)

    return {
        "id": str(validated_id),
        "tags": request.tags,
    }


@app.delete(f"/{RESOURCE_NAME}/<asset_id>/tags/<tag>")
@tracer.capture_method
def remove_asset_tag(asset_id: str, tag: str) -> Response:
    """Remove a tag from an asset.

    Path Parameters:
        asset_id: Asset UUID
        tag: Tag to remove

    Returns:
        204 No Content
    """
    validated_id = validate_uuid(asset_id, "asset_id")

    logger.info(
        "Removing tag from asset",
        extra={"asset_id": str(validated_id), "tag": tag},
    )

    metrics.add_metric(name="RemoveAssetTag", unit=MetricUnit.Count, value=1)

    return Response(status_code=204, body="")


# =============================================================================
# Routes - Actions (/assets/{id}/publish, /assets/{id}/archive)
# =============================================================================


@app.post(f"/{RESOURCE_NAME}/<asset_id>/publish")
@tracer.capture_method
def publish_asset(asset_id: str) -> dict[str, Any]:
    """Publish an asset (change status to ready).

    Path Parameters:
        asset_id: Asset UUID

    Returns:
        Updated asset with published status
    """
    tenant_id = get_tenant_id()
    validated_id = validate_uuid(asset_id, "asset_id")

    logger.info(
        "Publishing asset",
        extra={"tenant_id": tenant_id, "asset_id": str(validated_id)},
    )

    metrics.add_metric(name="PublishAsset", unit=MetricUnit.Count, value=1)

    return {
        "id": str(validated_id),
        "status": AssetStatus.READY.value,
        "published_at": datetime.now(UTC).isoformat(),
    }


@app.post(f"/{RESOURCE_NAME}/<asset_id>/archive")
@tracer.capture_method
def archive_asset(asset_id: str) -> dict[str, Any]:
    """Archive an asset.

    Path Parameters:
        asset_id: Asset UUID

    Returns:
        Updated asset with archived status
    """
    tenant_id = get_tenant_id()
    validated_id = validate_uuid(asset_id, "asset_id")

    logger.info(
        "Archiving asset",
        extra={"tenant_id": tenant_id, "asset_id": str(validated_id)},
    )

    metrics.add_metric(name="ArchiveAsset", unit=MetricUnit.Count, value=1)

    return {
        "id": str(validated_id),
        "status": AssetStatus.ARCHIVED.value,
        "archived_at": datetime.now(UTC).isoformat(),
    }


@app.post(f"/{RESOURCE_NAME}/<asset_id>/restore")
@tracer.capture_method
def restore_asset(asset_id: str) -> dict[str, Any]:
    """Restore an archived asset.

    Path Parameters:
        asset_id: Asset UUID

    Returns:
        Updated asset with ready status
    """
    tenant_id = get_tenant_id()
    validated_id = validate_uuid(asset_id, "asset_id")

    logger.info(
        "Restoring asset",
        extra={"tenant_id": tenant_id, "asset_id": str(validated_id)},
    )

    metrics.add_metric(name="RestoreAsset", unit=MetricUnit.Count, value=1)

    return {
        "id": str(validated_id),
        "status": AssetStatus.READY.value,
        "restored_at": datetime.now(UTC).isoformat(),
    }


# =============================================================================
# Routes - Batch Operations (/assets/batch/*)
# =============================================================================


@app.post(f"/{RESOURCE_NAME}/batch/delete")
@tracer.capture_method
def batch_delete_assets() -> dict[str, Any]:
    """Batch delete multiple assets.

    Request Body:
        ids: List of asset UUIDs (max 100)
        hard_delete: Whether to permanently delete (default: false)

    Returns:
        Batch operation result
    """
    tenant_id = get_tenant_id()
    request = parse_request_body(BatchDeleteRequest)

    logger.info(
        "Batch deleting assets",
        extra={
            "tenant_id": tenant_id,
            "count": len(request.ids),
            "hard_delete": request.hard_delete,
        },
    )

    metrics.add_metric(name="BatchDeleteAssets", unit=MetricUnit.Count, value=len(request.ids))

    # Validate all IDs
    for id_str in request.ids:
        validate_uuid(id_str, "id")

    return BatchOperationResponse(
        successful=len(request.ids),
        failed=0,
        errors=[],
    ).model_dump()


# =============================================================================
# Routes - Search (/assets/search)
# =============================================================================


@app.post(f"/{RESOURCE_NAME}/search")
@tracer.capture_method
def search_assets() -> dict[str, Any]:
    """Search assets.

    Request Body:
        query: Search query string
        asset_types: Filter by types
        tags: Filter by tags
        status: Filter by status
        limit: Results limit (1-100)
        offset: Results offset

    Returns:
        Search results with total count
    """
    tenant_id = get_tenant_id()
    request = parse_request_body(SearchRequest)

    logger.info(
        "Searching assets",
        extra={
            "tenant_id": tenant_id,
            "query": request.query,
            "limit": request.limit,
        },
    )

    metrics.add_metric(name="SearchAssets", unit=MetricUnit.Count, value=1)

    # TODO: Perform search
    return SearchResponse(
        query=request.query,
        total_hits=0,
        items=[],
        took_ms=5,
    ).model_dump()


# =============================================================================
# Routes - Upload URLs (/assets/{id}/upload-url)
# =============================================================================


@app.get(f"/{RESOURCE_NAME}/<asset_id>/upload-url")
@tracer.capture_method
def get_upload_url(asset_id: str) -> dict[str, Any]:
    """Get a presigned URL for uploading asset content.

    Path Parameters:
        asset_id: Asset UUID

    Query Parameters:
        content_type: MIME type of the file

    Returns:
        Presigned upload URL and fields
    """
    _ = get_tenant_id()  # Reserved for multi-tenant filtering
    validated_id = validate_uuid(asset_id, "asset_id")
    content_type = app.current_event.get_query_string_value(
        "content_type", "application/octet-stream"
    )

    logger.info(
        "Generating upload URL",
        extra={
            "asset_id": str(validated_id),
            "content_type": content_type,
        },
    )

    metrics.add_metric(name="GetUploadUrl", unit=MetricUnit.Count, value=1)

    # TODO: Generate presigned URL
    return {
        "asset_id": str(validated_id),
        "upload_url": f"https://{BUCKET_NAME}.s3.amazonaws.com/uploads/{validated_id}",
        "fields": {
            "Content-Type": content_type,
        },
        "expires_in": 3600,
    }


@app.get(f"/{RESOURCE_NAME}/<asset_id>/download-url")
@tracer.capture_method
def get_download_url(asset_id: str) -> dict[str, Any]:
    """Get a presigned URL for downloading asset content.

    Path Parameters:
        asset_id: Asset UUID

    Returns:
        Presigned download URL
    """
    _ = get_tenant_id()  # Reserved for multi-tenant filtering
    validated_id = validate_uuid(asset_id, "asset_id")

    logger.info(
        "Generating download URL",
        extra={"asset_id": str(validated_id)},
    )

    metrics.add_metric(name="GetDownloadUrl", unit=MetricUnit.Count, value=1)

    return {
        "asset_id": str(validated_id),
        "download_url": f"https://{BUCKET_NAME}.s3.amazonaws.com/assets/{validated_id}",
        "expires_in": 3600,
    }


# =============================================================================
# Lambda Handler
# =============================================================================


@logger.inject_lambda_context(
    correlation_id_path=correlation_paths.API_GATEWAY_REST,
    log_event=True,
)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for API Gateway proxy integration.

    Routes all requests for /assets and /assets/* to appropriate handlers.

    Supported Routes:
        GET    /assets                    - List assets
        POST   /assets                    - Create asset
        GET    /assets/{id}               - Get asset
        PUT    /assets/{id}               - Replace asset
        PATCH  /assets/{id}               - Update asset
        DELETE /assets/{id}               - Delete asset
        GET    /assets/{id}/versions      - List versions
        GET    /assets/{id}/versions/{v}  - Get version
        POST   /assets/{id}/tags          - Add tags
        DELETE /assets/{id}/tags/{tag}    - Remove tag
        POST   /assets/{id}/publish       - Publish asset
        POST   /assets/{id}/archive       - Archive asset
        POST   /assets/{id}/restore       - Restore asset
        POST   /assets/batch/delete       - Batch delete
        POST   /assets/search             - Search assets
        GET    /assets/{id}/upload-url    - Get upload URL
        GET    /assets/{id}/download-url  - Get download URL

    Args:
        event: API Gateway proxy event
        context: Lambda context

    Returns:
        API Gateway response
    """
    return app.resolve(event, context)
