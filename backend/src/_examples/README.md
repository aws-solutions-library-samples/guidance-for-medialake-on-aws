# Lambda Handler Examples

This directory contains reference implementations for Media Lake Lambda handlers.

## Overview

Media Lake uses **one Lambda per root resource** for API endpoints with proxy integration:

```
API Gateway REST API
├── /assets         → assets-api Lambda (all /assets/*)
├── /collections    → collections-api Lambda
├── /users          → users-api Lambda
└── /workflows      → workflows-api Lambda
```

## Handler Patterns

| Pattern | File | Profile | Description |
|---------|------|---------|-------------|
| **API (Proxy)** | `api_handler.py` | `API` | REST API with all CRUD + sub-resources |
| **SQS Batch** | `sqs_processor.py` | `BACKGROUND` | Batch processing with partial failures |
| **S3 Event** | `s3_processor.py` | `BACKGROUND` | File upload processing |
| **EventBridge** | `eventbridge_handler.py` | `API` | Scheduled + event-driven |
| **DynamoDB Stream** | `dynamodb_stream_handler.py` | `BACKGROUND` | CDC / change data capture |
| **Step Functions** | `step_functions_handler.py` | `HEAVY` | Workflow orchestration tasks |

## API Lambda Pattern (api_handler.py)

The primary pattern for REST API endpoints.

### Route Structure

```python
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.openapi.params import Query

app = APIGatewayRestResolver(enable_validation=True)


# Collection routes
@app.get("/assets")
def list_assets(
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
    status: str | None = Query(default=None),
): ...


@app.post("/assets")
def create_asset(): ...


# Single resource routes
@app.get("/assets/<asset_id>")
def get_asset(asset_id: str): ...


@app.patch("/assets/<asset_id>")
def update_asset(asset_id: str): ...


@app.delete("/assets/<asset_id>")
def delete_asset(asset_id: str): ...


# Sub-resources
@app.get("/assets/<asset_id>/versions")
def list_versions(asset_id: str): ...


@app.get("/assets/<asset_id>/versions/<version_id>")
def get_version(asset_id: str, version_id: str): ...


# Actions
@app.post("/assets/<asset_id>/publish")
def publish_asset(asset_id: str): ...


# Batch operations
@app.post("/assets/batch/delete")
def batch_delete(): ...


# Search
@app.post("/assets/search")
def search_assets(): ...
```

### Query Parameters

Use `Query()` from Powertools for automatic validation:

```python
from aws_lambda_powertools.event_handler.openapi.params import Query


@app.get("/assets")
def list_assets(
    # Required with validation
    limit: int = Query(default=20, ge=1, le=100),
    # Optional parameters
    cursor: str | None = Query(default=None),
    status: str | None = Query(default=None),
    # With alias (use 'type' in URL, 'asset_type' in code)
    asset_type: str | None = Query(default=None, alias="type"),
    # With pattern validation
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),
):
    # Parameters are automatically validated
    ...
```

### Path Parameters

Path parameters are extracted from the URL pattern:

```python
@app.get("/assets/<asset_id>")
def get_asset(asset_id: str):
    # Validate UUID format
    validated_id = validate_uuid(asset_id, "asset_id")
    ...


@app.get("/assets/<asset_id>/versions/<version_id>")
def get_version(asset_id: str, version_id: str):
    # Multiple path parameters
    ...
```

### Request Body Validation

Always use Pydantic models for request bodies:

```python
from pydantic import BaseModel, Field, field_validator


class CreateAssetRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=500)
    asset_type: AssetType = Field(...)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v: list[str]) -> list[str]:
        return list(set(tag.lower().strip() for tag in v if tag))


@app.post("/assets")
def create_asset():
    request = parse_request_body(CreateAssetRequest)
    # request.name, request.asset_type, etc. are validated
    ...
```

### Response Models

Use Pydantic models for type-safe responses:

```python
class AssetResponse(BaseModel):
    id: str
    name: str
    asset_type: AssetType
    status: AssetStatus
    created_at: str
    updated_at: str


class AssetListResponse(BaseModel):
    items: list[AssetResponse]
    next_cursor: str | None = None
    total: int | None = None
    has_more: bool = False


@app.get("/assets")
def list_assets() -> dict[str, Any]:
    # Return model as dict
    return AssetListResponse(
        items=items,
        next_cursor=next_cursor,
        has_more=bool(next_cursor),
    ).model_dump()
```

### Error Handling

Use Powertools exceptions for automatic HTTP status codes:

```python
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,  # 400
    UnauthorizedError,  # 401
    NotFoundError,  # 404
    ServiceError,  # 500
)


@app.get("/assets/<asset_id>")
def get_asset(asset_id: str):
    # Validate UUID format
    try:
        validated_id = UUID(asset_id)
    except ValueError:
        raise BadRequestError("Invalid asset_id format")

    # Check existence
    asset = repository.get(validated_id)
    if not asset:
        raise NotFoundError(f"Asset {asset_id} not found")

    return asset
```

### Validation Error Handling

Convert Pydantic errors to BadRequestError:

```python
def parse_request_body(model: type[BaseModel]) -> BaseModel:
    try:
        body = app.current_event.json_body or {}
        return model.model_validate(body)
    except ValidationError as e:
        errors = e.errors()
        first = errors[0] if errors else {}
        field = ".".join(str(loc) for loc in first.get("loc", []))
        message = first.get("msg", "Validation failed")
        raise BadRequestError(f"{field}: {message}" if field else message)
```

## Decorator Stack

All handlers should use this decorator stack:

```python
@logger.inject_lambda_context(
    correlation_id_path=correlation_paths.API_GATEWAY_REST,
    log_event=True,
)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    return app.resolve(event, context)
```

## Observability

### Structured Logging

```python
logger.info(
    "Creating asset",
    extra={
        "tenant_id": tenant_id,
        "name": request.name,
        "asset_type": request.asset_type.value,
    },
)
```

### X-Ray Tracing

```python
@tracer.capture_method
def get_asset(asset_id: str):
    tracer.put_annotation("asset_id", asset_id)
    tracer.put_annotation("tenant_id", tenant_id)
    ...
```

### CloudWatch Metrics

```python
from aws_lambda_powertools.metrics import MetricUnit

metrics.add_metric(name="CreateAsset", unit=MetricUnit.Count, value=1)
metrics.add_dimension(name="AssetType", value=request.asset_type.value)
```

## CDK Integration

### ApiLambdaConstruct

```python
from cdk_constructs import ApiLambdaConstruct, ApiLambdaProps

assets_api = ApiLambdaConstruct(
    self,
    "AssetsApi",
    props=ApiLambdaProps(
        function_name="assets-api",
        entry="lambdas/api/assets",
        environment="dev",
        resource_path="assets",
        rest_api=api,
        authorizer=cognito_authorizer,
    ),
)
```

### Multiple Resources

```python
from cdk_constructs import create_api_lambdas, RestApiStackProps

lambdas = create_api_lambdas(
    self,
    api,
    RestApiStackProps(
        environment="dev",
        api_name="media-lake",
        resources={
            "assets": "lambdas/api/assets",
            "collections": "lambdas/api/collections",
            "users": "lambdas/api/users",
        },
        authorizer=cognito_authorizer,
    ),
)
```

## Testing

### Unit Tests

```python
from tests.unit.lambdas.conftest import EventGenerator, MockLambdaContext


def test_list_assets():
    event = EventGenerator.api_gateway_rest(
        method="GET",
        path="/assets",
        query_parameters={"limit": "10", "status": "ready"},
    )
    context = MockLambdaContext()

    response = lambda_handler(event, context)

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert "items" in body


def test_create_asset():
    event = EventGenerator.api_gateway_rest(
        method="POST",
        path="/assets",
        body={
            "name": "test.jpg",
            "asset_type": "image",
        },
    )

    response = lambda_handler(event, MockLambdaContext())

    assert response["statusCode"] == 201


def test_create_asset_validation_error():
    event = EventGenerator.api_gateway_rest(
        method="POST",
        path="/assets",
        body={"name": ""},  # Empty name should fail
    )

    response = lambda_handler(event, MockLambdaContext())

    assert response["statusCode"] == 400
```

### Local Testing

```bash
# Start SAM local API
make local-api

# Test endpoints
curl http://localhost:3000/assets
curl -X POST http://localhost:3000/assets -d '{"name":"test","asset_type":"image"}'
```

## Common Patterns

### Pagination

```python
@app.get("/assets")
def list_assets(
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
):
    items, next_cursor = repository.list(limit=limit, cursor=cursor)
    return {
        "items": [item.model_dump() for item in items],
        "next_cursor": next_cursor,
        "has_more": next_cursor is not None,
    }
```

### Tenant Isolation

```python
def get_tenant_id() -> str:
    """Extract tenant from JWT claims."""
    authorizer = app.current_event.request_context.authorizer
    if authorizer and "claims" in authorizer:
        return authorizer["claims"].get("custom:tenant_id", "default")
    return app.current_event.get_header_value("X-Tenant-Id") or "default"
```

### Presigned URLs

```python
@app.get("/assets/<asset_id>/upload-url")
def get_upload_url(asset_id: str):
    content_type = app.current_event.get_query_string_value(
        "content_type", "application/octet-stream"
    )

    url = s3_client.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": BUCKET_NAME,
            "Key": f"uploads/{asset_id}",
            "ContentType": content_type,
        },
        ExpiresIn=3600,
    )

    return {"upload_url": url, "expires_in": 3600}
```

### Batch Operations

```python
class BatchDeleteRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1, max_length=100)


@app.post("/assets/batch/delete")
def batch_delete():
    request = parse_request_body(BatchDeleteRequest)

    successful = 0
    failed = 0
    errors = []

    for id_str in request.ids:
        try:
            validated_id = validate_uuid(id_str)
            repository.delete(validated_id)
            successful += 1
        except Exception as e:
            failed += 1
            errors.append({"id": id_str, "error": str(e)})

    return {
        "successful": successful,
        "failed": failed,
        "errors": errors,
    }
```

## Profile Selection

| Use Case | Profile | Memory | Timeout |
|----------|---------|--------|---------|
| REST API endpoints | `API` | 256 MB | 35s |
| API with parallel calls | `API_PARALLEL` | 1769 MB | 35s |
| SQS/S3 processing | `BACKGROUND` | 1024 MB | 5 min |
| ML/Video processing | `HEAVY` | 4096 MB | 15 min |
