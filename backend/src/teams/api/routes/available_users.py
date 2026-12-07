"""GET /teams/available-users — List users available to add to teams."""

from aws_lambda_powertools import Logger
from handler import app, tracer
from infra.users_client import list_tenant_users

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)


@app.get("/teams/available-users")
@tracer.capture_method
def available_users():
    """List users in the current tenant available for team membership."""
    ctx = get_current_context()
    users = list_tenant_users(ctx.tenant_id)
    return json_response(data=users)
