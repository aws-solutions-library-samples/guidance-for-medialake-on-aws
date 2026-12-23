"""Per-team administration routes (ABAC grant, no team-role enum).

A per-team admin grant delegates administration of ONE team to a user, expressed
as an ABAC relationship (``PK=TENANT#{t}#TEAM#{id}``, ``SK=ADMIN#{userId}``) — not
a role enum. It is scoped to that team, so a team admin acting on another team
they don't administer is denied (AC #2).

Routes (grant/revoke/list are tenant-admin-only — a per-team admin cannot mint
more team admins, preventing privilege escalation):
  * ``GET    /teams/<id>/admins``            — list team admins
  * ``POST   /teams/<id>/admins``            — grant per-team admin
  * ``DELETE /teams/<id>/admins/<user_id>``  — revoke
"""

import os

from agents_service_guard import refuse_scoped_service_callers
from aws_lambda_powertools import Logger
from domain.services import TeamsService
from handler import app, tracer
from infra.repositories import TeamsRepository

from models import GrantTeamAdminRequest
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    parse_request_body,
)
from shared_utilities.exceptions import ForbiddenError

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]


def _create_service(tenant_id: str) -> TeamsService:
    return TeamsService(TeamsRepository(TABLE_NAME, tenant_id))


def require_tenant_admin() -> None:
    """Only a tenant/platform admin may mint or revoke per-team admin grants.

    A per-team admin is deliberately NOT allowed to grant team-admin to others
    (no privilege escalation). ``teams:update`` is satisfied by a tenant ``*:*``
    or platform authority via the shared ``permission_granted`` matcher.
    """
    ctx = get_current_context()
    if not ctx.has_permission("teams:update"):
        raise ForbiddenError("Managing team administrators requires tenant-admin authority")


@app.get("/teams/<team_id>/admins")
@tracer.capture_method
def list_team_admins(team_id: str):
    refuse_scoped_service_callers()
    require_tenant_admin()
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)
    return json_response({"teamId": team_id, "admins": service.list_team_admins(team_id)})


@app.post("/teams/<team_id>/admins")
@tracer.capture_method
def grant_team_admin(team_id: str):
    require_tenant_admin()
    ctx = get_current_context()
    body = parse_request_body(app, GrantTeamAdminRequest)
    service = _create_service(ctx.tenant_id)
    service.grant_team_admin(team_id, body.user_id, ctx.user_id)
    return json_response(
        {"teamId": team_id, "userId": body.user_id, "grantedBy": ctx.user_id}, status_code=201
    )


@app.delete("/teams/<team_id>/admins/<user_id>")
@tracer.capture_method
def revoke_team_admin(team_id: str, user_id: str):
    require_tenant_admin()
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)
    service.revoke_team_admin(team_id, user_id)
    return no_content_response()
