"""Team member management routes."""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain.services import TeamsService
from handler import app, tracer
from infra.repositories import TeamsRepository
from infra.tenant_admins import tenant_admins_or_none
from infra.tenant_members import tenant_members_or_none

from models import AddTeamMemberRequest
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]


def _create_service(tenant_id: str) -> TeamsService:
    repository = TeamsRepository(TABLE_NAME, tenant_id)
    return TeamsService(repository, tenant_members_or_none(), tenant_admins_or_none())


@app.get("/teams/<team_id>/members")
@tracer.capture_method
def list_members(
    team_id: str,
    page_size: int = Query(default=50, ge=1, le=100, alias="pageSize"),
    cursor: str | None = Query(default=None),
):
    """List team members.

    Member rows created before write-time profile enrichment (or when the
    Users-Service lookup was unavailable at add time) have blank
    email/givenName/familyName and would surface as a raw user id in the UI.
    We backfill those fields at read time from the Users Service so members
    always render with a friendly name/email.
    """
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    result = service.list_members(team_id, page_size, cursor)
    items = result.get("items", [])
    _enrich_member_profiles(ctx.tenant_id, items)
    pagination = result.get("pagination", {})
    return paginated_response(
        items=items,
        next_cursor=pagination.get("nextToken"),
        has_more=pagination.get("hasMore", False),
        page_size=page_size,
    )


def _enrich_member_profiles(tenant_id: str, items: list[dict]) -> None:
    """Backfill blank member profile fields (email/name) from the Users Service.

    Mutates ``items`` in place. Runs BEFORE ``paginated_response`` converts keys
    to camelCase, so regular-path member dicts are still snake_case here
    (``given_name``/``family_name``); we read and write those keys. Only performs the
    cross-service lookup when at least one member is missing name+email, so a
    fully denormalized list incurs no extra call.
    """

    def _missing(m: dict) -> bool:
        # Tolerate both key styles.
        email = m.get("email")
        given = m.get("given_name") or m.get("givenName")
        family = m.get("family_name") or m.get("familyName")
        return not (email or given or family)

    needs_enrichment = [m for m in items if _missing(m)]
    if not needs_enrichment:
        return

    from infra.users_client import list_tenant_users

    users = list_tenant_users(tenant_id)
    by_id = {u["userId"]: u for u in users if u.get("userId")}

    for member in needs_enrichment:
        profile = by_id.get(member.get("userId") or member.get("user_id"))
        if not profile:
            continue
        # Fill blanks in the regular-path snake_case shape (what needs enrichment).
        member["email"] = member.get("email") or profile.get("email", "")
        member["given_name"] = member.get("given_name") or profile.get("givenName", "")
        member["family_name"] = member.get("family_name") or profile.get("familyName", "")


@app.post("/teams/<team_id>/members")
@tracer.capture_method
def add_member(team_id: str):
    """Add member to team."""
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    request = parse_request_body(app, AddTeamMemberRequest)
    member_user_id = request.user_id

    # Get user profile from request body or look up from Users Service
    email = request.email
    given_name = request.given_name
    family_name = request.family_name

    if not email:
        from infra.users_client import list_tenant_users

        users = list_tenant_users(ctx.tenant_id)
        user_info = next((u for u in users if u["userId"] == member_user_id), None)
        if user_info:
            # `or ""`, not a default: the users list answers null for a member with no
            # name, and a null reached TeamMember (str fields) as a 400 — a tenant
            # member without a given or family name could not be added to any team.
            email = user_info.get("email") or ""
            given_name = user_info.get("givenName") or ""
            family_name = user_info.get("familyName") or ""

    member = service.add_member(
        team_id,
        member_user_id,
        ctx.user_id,
        email=email,
        given_name=given_name,
        family_name=family_name,
    )
    return json_response(member.to_api_response(), status_code=201)


@app.delete("/teams/<team_id>/members/<member_id>")
@tracer.capture_method
def remove_member(team_id: str, member_id: str):
    """Remove member from team."""
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    service.remove_member(team_id, member_id, ctx.user_id)
    return no_content_response()
