"""GET/PATCH /me — the signed-in user's profile (Users domain).

The display name is an identity fact other people see (member lists, comments), so
it is owned here, not by the Me (preferences) service.

GET /me makes three independent lookups (Cognito account facts, the tenant's
display record, the user's team names) and runs them in parallel, so the route
costs the slowest of them rather than their sum. The DynamoDB profile read stays
on the request thread. Imports stay side-effect-free: clients are created on
first use.
"""

import os
from concurrent.futures import ThreadPoolExecutor

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from domain.events import ProfileUpdated
from handler import app, tracer
from infra.account_facts import get_account_facts
from infra.self_service_repository import SelfServiceRepository
from infra.team_names_client import member_team_names
from me_models import ProfileResponse, UpdateProfileRequest

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.request_context import require_tenant_id

_TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")

_repository: SelfServiceRepository | None = None
#: Shared across requests in a container; three lookups per profile read.
_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="me-profile")


def _get_repository() -> SelfServiceRepository:
    global _repository
    if _repository is None:
        _repository = SelfServiceRepository(_TABLE_NAME)
    return _repository


@app.get("/me")
@tracer.capture_method
def get_profile():
    """Get user profile."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info("Getting profile", extra={"user_id": user_id, "tenant_id": tenant_id})
    metrics.add_metric(name="GetProfile", unit=MetricUnit.Count, value=1)

    repository = _get_repository()
    facts_future = _pool.submit(get_account_facts, user_id)
    tenant_future = _pool.submit(repository.get_tenant, tenant_id)
    team_ids = list(ctx.teams)
    names_future = _pool.submit(member_team_names, tenant_id, user_id) if team_ids else None

    profile_data = repository.get_profile(tenant_id, user_id)
    # A Cognito failure propagates (the account facts must not be invented); the
    # two display lookups degrade to ids on their own.
    facts = facts_future.result()
    tenant = tenant_future.result()
    names = (names_future.result() if names_future else None) or {}

    groups = [{"id": team_id, "name": names.get(team_id, team_id)} for team_id in team_ids]

    response = ProfileResponse(
        userId=user_id,
        email=(facts.email if facts else None) or ctx.email,
        displayName=profile_data.get("display_name", ctx.email.split("@")[0])
        if profile_data
        else ctx.email.split("@")[0],
        avatarUrl=profile_data.get("avatar_url") if profile_data else None,
        memberSince=facts.created_at if facts else None,
        # Cognito records no sign-in time on the user (see account_facts).
        lastLogin=None,
        mfaEnabled=bool(facts and facts.mfa_enabled),
        tenant=tenant,
        groups=groups,
        createdAt=profile_data.get("created_at") if profile_data else None,
        updatedAt=profile_data.get("updated_at") if profile_data else None,
    )

    return json_response(response)


@app.patch("/me")
@tracer.capture_method
def update_profile():
    """Update user profile."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info("Updating profile", extra={"user_id": user_id, "tenant_id": tenant_id})
    metrics.add_metric(name="UpdateProfile", unit=MetricUnit.Count, value=1)

    try:
        request = parse_request_body(app, UpdateProfileRequest)
    except BadRequestError as e:
        if "displayName" in str(e):
            return error_response(400, "INVALID_DISPLAY_NAME", str(e), "displayName")
        raise

    repository = _get_repository()
    updated = repository.update_display_name(tenant_id, user_id, request.displayName)

    publish_event(
        ProfileUpdated(user_id=user_id, tenant_id=tenant_id, updated_fields=["displayName"])
    )

    return json_response(
        {
            "userId": user_id,
            "displayName": updated.get("display_name"),
            "updatedAt": updated.get("updated_at"),
        }
    )
