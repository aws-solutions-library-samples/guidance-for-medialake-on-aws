"""Admin batch operations routes (enable, disable, delete)."""

import os

from aws_lambda_powertools import Logger
from domain.services import UsersService
from handler import app, tracer
from infra.cognito_client import CognitoUsersClient
from infra.repositories import UserRepository
from routes._access import require_tenant_capability

from models import BatchDeleteRequest, BatchUserIdsRequest
from shared_utilities import error_response, json_response, parse_request_body

logger = Logger(child=True)

TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")
USER_POOL_ID = os.environ.get("COGNITO_USER_POOL_ID", "")


def _create_service(tenant_id: str) -> UsersService:
    repository = UserRepository(TABLE_NAME, tenant_id=tenant_id)
    cognito_client = CognitoUsersClient(USER_POOL_ID)
    return UsersService(repository, cognito_client)


@app.post("/users/batch/enable")
@tracer.capture_method
def batch_enable_users():
    """Batch enable users."""
    ctx, tenant_id = require_tenant_capability("users:update")
    request = parse_request_body(app, BatchUserIdsRequest)
    service = _create_service(tenant_id)
    return json_response(service.batch_enable(request.userIds, tenant_id, actor=ctx.user_id))


@app.post("/users/batch/disable")
@tracer.capture_method
def batch_disable_users():
    """Batch disable users."""
    ctx, tenant_id = require_tenant_capability("users:update")
    request = parse_request_body(app, BatchUserIdsRequest)
    service = _create_service(tenant_id)
    return json_response(service.batch_disable(request.userIds, tenant_id, actor=ctx.user_id))


@app.post("/users/batch/delete")
@tracer.capture_method
def batch_delete_users():
    """Batch delete users."""
    ctx, tenant_id = require_tenant_capability("users:delete")
    request = parse_request_body(app, BatchDeleteRequest)
    if not request.confirm:
        return error_response(400, "INVALID_CONFIRMATION", "Set confirm: true for batch delete")

    service = _create_service(tenant_id)
    result = service.batch_delete(request.userIds, tenant_id, actor=ctx.user_id)

    logger.info(
        "Batch delete completed",
        extra={"total": result["total"], "successful": result["successful"]},
    )
    return json_response(result)
