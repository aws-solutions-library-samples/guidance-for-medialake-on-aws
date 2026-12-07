"""GET /teams — List teams."""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain.services import TeamsService
from handler import app, tracer
from infra.repositories import TeamsRepository

from shared_utilities import get_current_context, paginated_response

logger = Logger(child=True)

TABLE_NAME = os.environ["TEAMS_TABLE_NAME"]


def _create_service(tenant_id: str) -> TeamsService:
    repository = TeamsRepository(TABLE_NAME, tenant_id)
    return TeamsService(repository)


@app.get("/teams")
@tracer.capture_method
def list_teams(
    page_size: int = Query(default=50, ge=1, le=100, alias="pageSize"),
    cursor: str | None = Query(default=None),
    include_deleted: str | None = Query(default=None, alias="includeDeleted"),
    visibility: str | None = Query(default=None),
    member_id: str | None = Query(default=None, alias="memberId", max_length=128),
):
    """List teams.

    ``cursor`` is the pagination token, matching the rest of the API — it is what
    the shared ``createResourceHooks`` factory sends and what the executions,
    agents, api-key and DLQ routes read. This route previously read only
    ``nextToken``, so a grid on the standard infinite-list hook advanced nowhere:
    the token arrived as ``cursor``, nothing looked at it, and page two silently
    returned page one again — duplicate rows with ``hasMore`` stuck true.

    ``memberId`` lists that user's active teams in this tenant instead.
    """
    ctx = get_current_context()
    service = _create_service(ctx.tenant_id)

    if member_id:
        # One user's active teams in this tenant (a handful, so one page).
        items = service.list_member_teams(member_id)
        return paginated_response(
            items=items, next_cursor=None, has_more=False, page_size=max(len(items), 1)
        )

    result = service.list_teams(
        page_size,
        cursor,
        include_deleted=(include_deleted or "").lower() == "true",
        visibility=visibility,
    )
    items = result.get("items", [])
    pagination = result.get("pagination", {})
    return paginated_response(
        items=items,
        next_cursor=pagination.get("nextToken"),
        has_more=pagination.get("hasMore", False),
        page_size=page_size,
    )
