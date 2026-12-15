"""Run a type's action (design: Actions).

* ``POST /collections/<id>/actions/<actionId>/run``   body ``{itemRefs?: [refKey]}``   ``collections:read``

The edge check is ``collections:read`` (the collection is visible to the caller). The action's own
``requires`` capability, the item permission and the item refs are checked by the service before
Pipelines is called. Answers 202 ``{executionId}`` (or ``{runGroupId}`` for a bulk run), or 200
``{route}`` for a link target.
"""

from __future__ import annotations

import os

import container
from aws_lambda_powertools.event_handler.api_gateway import Router
from domain.actions_service import MAX_ITEM_REFS, ActionsService
from pydantic import Field
from routes import _runtime

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest
from shared_utilities.request_context import RequestContext

router = Router()


class RunActionRequest(BaseRequest):
    #: Refs beyond :data:`MAX_ITEM_REFS` are refused by the service with ``BATCH_TOO_LARGE``;
    #: this cap only bounds what is parsed.
    item_refs: list[str] | None = Field(default=None, max_length=MAX_ITEM_REFS * 4)


def service_for(ctx: RequestContext) -> ActionsService:
    """The actions service of the request's tenant. Replaced in tests."""
    from domain.item_access import ItemAccess
    from domain.types_service import TypeCatalog
    from infra.aux_repositories import TypeRepository
    from infra.collection_reader import RepositoryCollectionReader
    from infra.item_repository import ItemRepository
    from infra.pipelines_client import SignedPipelineRunner
    from infra.repositories import CollectionRepository

    table = os.environ["COLLECTIONS_TABLE_NAME"]
    reader = RepositoryCollectionReader(
        CollectionRepository(table, ctx.tenant_id),
        tenant_wide_allowed=lambda: container.tenant_settings_factory().tenant_wide_grants_allowed(
            ctx.tenant_id
        ),
    )
    return ActionsService(
        ItemAccess(reader),
        TypeCatalog(TypeRepository(table, ctx.tenant_id), ctx.tenant_id),
        ItemRepository(table, ctx.tenant_id),
        SignedPipelineRunner(ctx.tenant_id),
        tenant_id=ctx.tenant_id,
    )


@router.post("/collections/<collection_id>/actions/<action_id>/run")
def run_action(collection_id: str, action_id: str):
    """Run an action of the collection's type, as the caller."""
    body = parse_request_body(router, RunActionRequest)
    ctx = get_current_context()
    result = service_for(ctx).run(
        _runtime.caller_from_context(ctx),
        ctx.has_permission,
        collection_id,
        action_id,
        body.item_refs,
    )
    if result.route is not None:
        return json_response({"route": result.route}, convert_case=False, app=router)
    answer = (
        {"runGroupId": result.run_group_id}
        if result.run_group_id
        else {"executionId": result.execution_id}
    )
    return json_response(answer, status_code=202, convert_case=False, app=router)
