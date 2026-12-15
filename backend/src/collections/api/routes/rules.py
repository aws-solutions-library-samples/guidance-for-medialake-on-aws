"""Rule routes of a collection (design: Rules, API).

* ``GET    /collections/<id>/rules``                       list the rules and their state   ``collections.rules:list``
* ``POST   /collections/<id>/rules``                       create and register a rule       ``collections.rules:write``
* ``POST   /collections/<id>/rules/preview``               count what a document matches    ``collections.rules:list``
* ``PATCH  /collections/<id>/rules/<ruleId>``              rename, or change the document   ``collections.rules:write``
* ``DELETE /collections/<id>/rules/<ruleId>?items=keep|remove``  delete, releasing items    ``collections.rules:write``
* ``POST   /collections/<id>/rules/<ruleId>/backfill``     "Sync now" and retry             ``collections.rules:write``

The rule document is Search's: it is stored verbatim and Search validates it. A rule Search
rejects is a 400 ``VALIDATION_ERROR`` naming each path; a tenant at its saved-match limit is
Search's 409 ``SAVED_MATCH_LIMIT_EXCEEDED``. A delete answers 202 with the rule in state
``deleting`` while the checkpointed job releases its items.
"""

from __future__ import annotations

import os
from typing import Any

import container
from aws_lambda_powertools.event_handler.api_gateway import Router
from domain.item_access import ItemAccess
from domain.models import Rule
from domain.rules_service import DELETE_MODES, KEEP, RulesService
from pydantic import Field
from routes import _runtime

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ValidationError
from shared_utilities.models import BaseRequest
from shared_utilities.request_context import RequestContext

router = Router()


class CreateRuleRequest(BaseRequest):
    name: str = Field(default="", max_length=255)
    #: The rule document, stored verbatim. Search validates it.
    document: dict[str, Any]


class UpdateRuleRequest(BaseRequest):
    name: str | None = Field(default=None, max_length=255)
    document: dict[str, Any] | None = None
    expected_rule_version: int | None = Field(default=None, ge=1)


class PreviewRequest(BaseRequest):
    document: dict[str, Any]


def service_for(ctx: RequestContext) -> RulesService:
    """The rule service of the request's tenant. Replaced in tests."""
    from infra.aux_repositories import RuleRepository
    from infra.collection_reader import RepositoryCollectionReader
    from infra.repositories import CollectionRepository
    from infra.rule_job_queue import SqsJobQueue
    from infra.search_client import SignedSearchClient

    table = os.environ["COLLECTIONS_TABLE_NAME"]
    reader = RepositoryCollectionReader(
        CollectionRepository(table, ctx.tenant_id),
        tenant_wide_allowed=lambda: container.tenant_settings_factory().tenant_wide_grants_allowed(
            ctx.tenant_id
        ),
    )
    return RulesService(
        RuleRepository(table, ctx.tenant_id),
        ItemAccess(reader),
        SignedSearchClient(ctx.tenant_id),
        SqsJobQueue(),
        tenant_id=ctx.tenant_id,
    )


def rule_view(rule: Rule) -> dict[str, Any]:
    """The wire form of a rule row (camelCase)."""
    last = rule.last_backfill or {}
    progress = rule.checkpoint or {}
    view: dict[str, Any] = {
        "ruleId": rule.rule_id,
        "collectionId": rule.collection_id,
        "name": rule.name,
        "document": rule.document,
        "ruleVersion": rule.rule_version,
        "state": rule.state.value,
        "savedMatchId": rule.saved_match_id,
        "backfillId": rule.backfill_id,
        "error": rule.error,
        "failureReason": rule.failure_reason,
        "failedFields": rule.failed_fields or [],
        "lastBackfill": {
            "backfillId": last.get("backfill_id"),
            "hitCount": last.get("hit_count"),
            "completedAt": last.get("completed_at"),
            "inclusionCount": last.get("inclusion_count"),
            "drift": last.get("drift"),
        }
        if last
        else None,
        "createdAt": rule.created_at,
        "createdBy": rule.created_by,
        "updatedAt": rule.updated_at,
        "updatedBy": rule.updated_by,
    }
    if rule.delete_items:
        view["deleteItems"] = rule.delete_items
    if progress:
        view["progress"] = {
            "job": progress.get("kind"),
            "processed": progress.get("processed", 0),
            "removed": progress.get("removed", 0),
            "kept": progress.get("kept", 0),
        }
    return view


def _respond(rule: Rule, status: int = 200):
    return json_response(rule_view(rule), status_code=status, convert_case=False, app=router)


def _context():
    ctx = get_current_context()
    return ctx, service_for(ctx), _runtime.caller_from_context(ctx)


@router.get("/collections/<collection_id>/rules")
def list_rules(collection_id: str):
    """The rules of a collection with their state, version and last backfill."""
    _, service, caller = _context()
    rules = service.list_rules(caller, collection_id)
    return json_response({"items": [rule_view(r) for r in rules]}, convert_case=False, app=router)


@router.post("/collections/<collection_id>/rules")
def create_rule(collection_id: str):
    """Save a rule and register it with Search; the answer shows its state (usually backfilling)."""
    body = parse_request_body(router, CreateRuleRequest)
    _, service, caller = _context()
    return _respond(
        service.create_rule(caller, collection_id, name=body.name, document=body.document), 201
    )


@router.post("/collections/<collection_id>/rules/preview")
def preview_rule(collection_id: str):
    """How many documents a rule document matches now. Stores nothing."""
    body = parse_request_body(router, PreviewRequest)
    _, service, caller = _context()
    result = service.preview(caller, collection_id, body.document)
    return json_response(
        {"target": result.target, "count": result.count}, convert_case=False, app=router
    )


@router.patch("/collections/<collection_id>/rules/<rule_id>")
def update_rule(collection_id: str, rule_id: str):
    """Rename a rule, or change its document (a new version, registered and backfilled again)."""
    body = parse_request_body(router, UpdateRuleRequest)
    _, service, caller = _context()
    return _respond(
        service.update_rule(
            caller,
            collection_id,
            rule_id,
            name=body.name,
            document=body.document,
            expected_rule_version=body.expected_rule_version,
        )
    )


@router.delete("/collections/<collection_id>/rules/<rule_id>")
def delete_rule(collection_id: str, rule_id: str):
    """Delete a rule. ``items=keep`` (default) makes its items manual; ``remove`` drops them."""
    items = (router.current_event.query_string_parameters or {}).get("items") or KEEP
    if items not in DELETE_MODES:
        raise ValidationError("items must be keep or remove", field="items")
    _, service, caller = _context()
    return _respond(service.delete_rule(caller, collection_id, rule_id, items=items), 202)


@router.post("/collections/<collection_id>/rules/<rule_id>/backfill")
def sync_rule(collection_id: str, rule_id: str):
    """Run a new backfill of the rule ("Sync now"); also retries a failed rule."""
    _, service, caller = _context()
    return _respond(service.sync_now(caller, collection_id, rule_id), 202)
