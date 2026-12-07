"""Admin user account management routes (CRUD, enable/disable, reset password)."""

import os
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.services import UsersService
from handler import app, tracer
from infra.cognito_client import CognitoUsersClient
from infra.repositories import UserRepository
from routes._access import require_capability, require_tenant_capability

from models import CreateUserRequest, DeleteUserRequest, UpdateUserRequest
from shared_utilities import (
    error_response,
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import (
    DependencyUnavailableError,
    ForbiddenError,
    ValidationError,
)

logger = Logger(child=True)

TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")
USER_POOL_ID = os.environ.get("COGNITO_USER_POOL_ID", "")
TENANTS_TABLE_NAME = os.environ.get("TENANTS_TABLE_NAME", "")

#: The tenant capability a cross-tenant tenant listing requires. Listing every
#: tenant only serves a platform operator choosing where to create a user; a
#: tenant admin creates users in their own tenant and has no picker.
_PLATFORM_CREATE = "platform.users:create"


def _create_service(tenant_id: str) -> UsersService:
    repository = UserRepository(TABLE_NAME, tenant_id=tenant_id)
    cognito_client = CognitoUsersClient(USER_POOL_ID)
    return UsersService(repository, cognito_client)


# User-list page size. 50 is the default the UI requests; the cap stops a caller
# from turning one request into an unbounded read, and a malformed value falls
# back to the default rather than 500-ing on int().
_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 100

#: Cognito ListUsers returns at most 60 users per call; the global list cannot
#: honour a larger page.
_MAX_GLOBAL_PAGE_SIZE = 60


def _page_size(raw: str | None, *, maximum: int = _MAX_PAGE_SIZE) -> int:
    try:
        requested = int(raw) if raw else _DEFAULT_PAGE_SIZE
    except (TypeError, ValueError):
        return min(_DEFAULT_PAGE_SIZE, maximum)
    return max(1, min(requested, maximum))


def _pagination_cursor() -> str | None:
    """Read the pagination cursor.

    ``cursor`` is the one accepted name, matching the rest of the API — the shared
    ``createResourceHooks`` factory sends it and the executions, agents, api-key,
    DLQ and teams routes read it.
    """
    return app.current_event.get_query_string_value("cursor")


def _require_platform_users(action: str):
    """Gate a GLOBAL (cross-tenant) user-admin operation.

    Requires the ``platform.users:{action}`` scope via the shared
    ``permission_granted`` matcher (``ctx.has_permission``), so the platform
    carve-out is honored: a tenant admin holding a tenant ``*:*`` is DENIED —
    only ``platform.*:*`` or an explicit ``platform.users:*``/``:{action}``
    grant reaches the global surface. This is the defense-in-depth partner to
    the ``platform.users:*`` route-table mapping at the edge.
    """
    ctx = require_capability(f"platform.users:{action}")
    return ctx


def _resolve_target_tenant(ctx, requested_tenant: str | None) -> str:
    """Resolve the tenant a new user is created in.

    - No explicit tenant → the caller's token tenant (``custom:tenant_id``).
    - Explicit tenant equal to the caller's → allowed (idempotent spelling).
    - Explicit DIFFERENT tenant → cross-tenant creation, platform authority
      only (``platform.users:create``); a tenant admin is confined to their
      own tenant.

    Raises:
        ValidationError: neither the body nor the caller's token names a tenant.
        ForbiddenError: cross-tenant request without platform authority.
    """
    caller_tenant = ctx.tenant_id
    tenant_id = requested_tenant or caller_tenant
    if not tenant_id:
        raise ValidationError("No target tenant: request body and caller token both lack one")
    if tenant_id != caller_tenant and not ctx.has_permission(_PLATFORM_CREATE):
        raise ForbiddenError("Creating a user in another tenant requires platform authority")
    return tenant_id


def _tenant_status(tenant_id: str) -> str | None:
    """The tenant's lifecycle status from its CONFIG row, or None if there is none.

    Read failures propagate as DependencyUnavailableError: answering "no such
    tenant" because the read failed would tell an admin a real tenant is gone.
    """
    import boto3

    table = boto3.resource("dynamodb").Table(TENANTS_TABLE_NAME)
    try:
        response = table.get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
            ProjectionExpression="#s, tenant_id",
            ExpressionAttributeNames={"#s": "status"},
        )
    except ClientError as e:
        logger.error("Tenant lookup failed", extra={"tenant_id": tenant_id, "error": str(e)})
        raise DependencyUnavailableError("tenants") from e
    item = response.get("Item")
    if item is None:
        return None
    return str(item.get("status") or "active")


def _list_active_tenants() -> list[dict]:
    """List active tenants directly from the config DynamoDB table."""
    if not TENANTS_TABLE_NAME:
        logger.warning("TENANTS_TABLE_NAME not configured")
        return []
    import boto3

    table = boto3.resource("dynamodb").Table(TENANTS_TABLE_NAME)
    items: list[dict] = []
    # The tenants service writes snake_case attributes (``entity_type``,
    # ``tenant_id``, ``status``) — matching its own ``list_tenants`` scan.
    # ``entity_type``, ``status`` and ``name`` all need ExpressionAttributeNames.
    scan_kwargs: dict[str, Any] = {
        "FilterExpression": "#et = :et AND #s = :status",
        "ExpressionAttributeNames": {
            "#et": "entity_type",
            "#s": "status",
            "#n": "name",
            "#tid": "tenant_id",
        },
        "ExpressionAttributeValues": {":et": "TENANT", ":status": "active"},
        "ProjectionExpression": "#tid, #n",
    }
    try:
        while True:
            response = table.scan(**scan_kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return items
            scan_kwargs["ExclusiveStartKey"] = last_key
    except ClientError as e:
        # Propagate: an empty list rendered "no tenants" when the read failed.
        logger.error("Failed to list tenants", extra={"error": str(e)})
        raise DependencyUnavailableError("tenants") from e


@app.get("/users/available-tenants")
@tracer.capture_method
def list_available_tenants():
    """List active tenants for the platform create-user tenant picker.

    Platform authority only. This enumerates every tenant in the installation,
    which a tenant admin has no use for (they create users in their own tenant)
    and must not see.
    """
    require_capability(_PLATFORM_CREATE)
    items = _list_active_tenants()
    # Records store snake_case ``tenant_id``; the dropdown contract is camelCase
    # ``tenantId``. Map on the way out.
    tenants = [
        {"tenantId": t.get("tenant_id", ""), "name": t.get("name", "")}
        for t in items
        if t.get("tenant_id")
    ]
    return json_response({"tenants": tenants})


@app.post("/users")
@tracer.capture_method
def create_user():
    """Create a new user.

    Target-tenant resolution: the tenant defaults to the
    caller's token tenant (``custom:tenant_id``). An explicit body
    ``tenantId`` naming a different tenant is a cross-tenant creation —
    platform authority only (``platform.users:create``); a tenant admin is
    confined to their own tenant. The target tenant must exist and be active.
    """
    ctx = require_capability("users:create")
    request = parse_request_body(app, CreateUserRequest)
    tenant_id = _resolve_target_tenant(ctx, request.tenant_id)

    if TENANTS_TABLE_NAME:
        status = _tenant_status(tenant_id)
        if status is None:
            return error_response(400, "INVALID_TENANT", f"Tenant '{tenant_id}' does not exist")
        if status != "active":
            return error_response(
                409, "TENANT_NOT_ACTIVE", f"Tenant '{tenant_id}' is {status}; users cannot be added"
            )

    service = _create_service(tenant_id)
    try:
        result = service.create_user(
            email=request.email,
            tenant_id=tenant_id,
            admin_user_id=ctx.user_id,
            given_name=request.given_name,
            family_name=request.family_name,
            role=request.role.value,
        )
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if code == "UsernameExistsException":
            return error_response(
                409, "USER_ALREADY_EXISTS", f"User with email '{request.email}' already exists"
            )
        raise
    return json_response(
        {
            "userId": result["user_id"],
            "email": result["email"],
            "userStatus": result["user_status"],
            "enabled": result["enabled"],
            "createdAt": result["created_at"],
            "role": result["role"],
        },
        status_code=201,
    )


@app.get("/users/global")
@tracer.capture_method
def list_users_global():
    """List users across ALL tenants — platform-admin global view.

    Cross-tenant identity surface, gated by ``platform.users:list`` (route table
    + ``_require_platform_users``). A tenant admin (even a tenant ``*:*``) is
    denied by the platform carve-out; only platform authority reaches it.
    """
    ctx = _require_platform_users("list")
    limit = _page_size(
        app.current_event.get_query_string_value("pageSize"), maximum=_MAX_GLOBAL_PAGE_SIZE
    )
    next_token = _pagination_cursor()
    # ``q``: case-sensitive email PREFIX (Cognito's filter). Emails are stored
    # lower-cased at create, so the query is lower-cased too.
    q = (app.current_event.get_query_string_value("q") or "").strip().lower() or None
    if q and len(q) > 128:
        return error_response(400, "INVALID_QUERY", "Search text is too long")

    # A global operation is not scoped to a single tenant; the service reads
    # across tenants. The tenant only scopes repository construction.
    service = _create_service(ctx.tenant_id or "")
    try:
        result = service.list_all_users(limit=limit, next_token=next_token, email_prefix=q)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "InvalidParameterException":
            return error_response(400, "INVALID_CURSOR", "Invalid pagination cursor")
        raise
    return paginated_response(
        items=result["users"],
        next_cursor=result.get("nextToken"),
        page_size=limit,
    )


@app.get("/users")
@tracer.capture_method
def list_users():
    """List users in the admin's tenant.

    Sourced from the DynamoDB membership read model (``GSI1PK=TENANT#{t}``), so
    ``pageSize``/``cursor`` describe the tenant's own set.

    Query params:
        pageSize: 1..100, default 50.
        cursor: opaque cursor from a previous response.
        q: case-insensitive substring over name + email.
        status: ``enabled`` | ``disabled`` | ``pending`` (invited, not yet
            signed in). Omitted or anything else means no status filter.

    Also reachable by an internal service caller holding ``users:list`` (e.g. the
    Teams service's "available users" picker).
    """
    _, tenant_id = require_tenant_capability("users:list")
    limit = _page_size(app.current_event.get_query_string_value("pageSize"))
    next_token = _pagination_cursor()
    q = app.current_event.get_query_string_value("q")
    status = app.current_event.get_query_string_value("status")

    service = _create_service(tenant_id)
    try:
        result = service.list_users(
            tenant_id,
            limit=limit,
            next_token=next_token,
            q=q,
            status=status,
        )
    except ValueError as e:
        # decode_cursor rejects a malformed or foreign cursor.
        logger.info("Rejected invalid users cursor", extra={"error": str(e)})
        return error_response(400, "INVALID_CURSOR", "Invalid pagination cursor")
    return paginated_response(
        items=result["users"],
        next_cursor=result.get("nextToken"),
        page_size=limit,
    )


@app.get("/users/<user_id>")
@tracer.capture_method
def get_user_admin(user_id: str):
    """Get user details — admin view."""
    _, tenant_id = require_tenant_capability("users:read")
    service = _create_service(tenant_id)
    return json_response(service.get_user(user_id, tenant_id))


@app.patch("/users/<user_id>")
@tracer.capture_method
def update_user_admin(user_id: str):
    """Update user attributes — admin."""
    ctx, tenant_id = require_tenant_capability("users:update")
    request = parse_request_body(app, UpdateUserRequest)
    service = _create_service(tenant_id)
    service.update_user(
        user_id,
        tenant_id,
        given_name=request.given_name,
        family_name=request.family_name,
        updated_by=ctx.user_id,
    )
    return json_response({"userId": user_id, "updated": True})


@app.delete("/users/<user_id>")
@tracer.capture_method
def delete_user_admin(user_id: str):
    """Delete user permanently — admin.

    Confirmation is accepted either way a client can reasonably send it:
    ``?confirm=true`` on the query string, or a JSON body ``{"confirm": true}``.
    DELETE bodies are legal HTTP but awkward — several clients and proxies
    strip them — and requiring the body alone produced a bare
    ``confirm: Field required`` validation error that never mentioned the
    query-string alternative. The body is only parsed when one was actually
    sent, so the confirmation check owns the error message.
    """
    ctx, tenant_id = require_tenant_capability("users:delete")

    params = app.current_event.query_string_parameters or {}
    confirmed = str(params.get("confirm", "")).strip().lower() in ("true", "1", "yes")
    if not confirmed and app.current_event.body:
        request = parse_request_body(app, DeleteUserRequest)
        confirmed = bool(request.confirm)
    if not confirmed:
        return error_response(
            400,
            "INVALID_CONFIRMATION",
            "Deleting a user is permanent and removes their assignments. "
            'Confirm with ?confirm=true or a JSON body {"confirm": true}.',
        )

    service = _create_service(tenant_id)
    deleted_records = service.delete_user(user_id, tenant_id, deleted_by=ctx.user_id)
    return json_response(
        {"userId": user_id, "status": "deleted", "deletedRecords": deleted_records}
    )


@app.post("/users/<user_id>/enable")
@tracer.capture_method
def enable_user(user_id: str):
    """Enable a disabled user."""
    ctx, tenant_id = require_tenant_capability("users:update")
    _create_service(tenant_id).enable_user(user_id, tenant_id, actor=ctx.user_id)
    return json_response({"userId": user_id, "enabled": True})


@app.post("/users/<user_id>/disable")
@tracer.capture_method
def disable_user(user_id: str):
    """Disable a user."""
    ctx, tenant_id = require_tenant_capability("users:update")
    _create_service(tenant_id).disable_user(user_id, tenant_id, actor=ctx.user_id)
    return json_response({"userId": user_id, "enabled": False})


@app.post("/users/<user_id>/reset-password")
@tracer.capture_method
def reset_user_password(user_id: str):
    """Trigger password reset for a user."""
    ctx, tenant_id = require_tenant_capability("users:update")
    result = _create_service(tenant_id).reset_password(user_id, tenant_id, actor=ctx.user_id)
    return json_response(
        {
            "userId": user_id,
            "passwordReset": True,
            "invitationResent": result["invitationResent"],
        }
    )
