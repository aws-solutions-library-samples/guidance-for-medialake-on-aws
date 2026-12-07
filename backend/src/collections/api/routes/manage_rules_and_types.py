"""Dynamic-rule and collection-type routes."""

from __future__ import annotations

from aws_lambda_powertools import Logger
from dependencies import build_caller, build_rule_matcher, build_service, tenant_id
from handler import app, tracer

from models import (
    CreateCollectionTypeRequest,
    CreateRuleRequest,
    PreviewRuleRequest,
    UpdateCollectionTypeRequest,
    UpdateRuleRequest,
)
from shared_utilities import json_response, parse_request_body
from shared_utilities.pagination import paginated_response

logger = Logger(child=True)


# --- rules ----------------------------------------------------------------


@app.get("/collections/<collection_id>/rules")
@tracer.capture_method
def list_rules(collection_id: str):
    """Rules attached to a collection."""
    service = build_service()
    rules = service.list_rules(collection_id, build_caller())
    return paginated_response([r.to_api_response() for r in rules])


@app.post("/collections/<collection_id>/rules")
@tracer.capture_method
def create_rule(collection_id: str):
    """Attach a dynamic-membership rule.

    Semantic rules are rejected until the embeddings-backed phase ships.
    """
    body: CreateRuleRequest = parse_request_body(app, CreateRuleRequest)
    service = build_service()
    rule = service.create_rule(
        collection_id,
        build_caller(),
        name=body.name,
        rule_type=body.rule_type,
        conditions=[c.model_dump() for c in body.conditions],
        logical_operator=body.logical_operator,
        is_active=body.is_active,
    )
    return json_response(rule.to_api_response(), status_code=201)


@app.put("/collections/<collection_id>/rules/<rule_id>")
@tracer.capture_method
def update_rule(collection_id: str, rule_id: str):
    """Update a rule's conditions, operator, name, or active flag.

    Takes effect on the next evaluation; call ``/rules/evaluate`` for immediate
    effect.
    """
    body: UpdateRuleRequest = parse_request_body(app, UpdateRuleRequest)
    updates = body.model_dump(exclude_unset=True, exclude_none=True)
    if "conditions" in updates:
        updates["conditions"] = [
            c if isinstance(c, dict) else c.model_dump() for c in updates["conditions"]
        ]
    service = build_service()
    rule = service.update_rule(collection_id, rule_id, updates, build_caller())
    return json_response(rule.to_api_response())


@app.post("/collections/<collection_id>/rules/preview")
@tracer.capture_method
def preview_rule(collection_id: str):
    """Preview what a rule would match without changing membership.

    Returns the total match count plus a bounded sample, and reports how many
    matches are suppressed by rule-exclusion tombstones so the number the user
    sees matches what an evaluation would actually add.
    """
    body: PreviewRuleRequest = parse_request_body(app, PreviewRuleRequest)
    service = build_service()
    result = service.preview_rule(
        collection_id,
        build_caller(),
        conditions=[c.model_dump() for c in body.conditions],
        logical_operator=body.logical_operator,
        rule_type=body.rule_type,
        matcher=build_rule_matcher(),
        limit=body.limit,
    )
    return json_response(result)


@app.post("/collections/<collection_id>/rules/evaluate")
@tracer.capture_method
def evaluate_rules(collection_id: str):
    """Evaluate a collection's rules immediately.

    Returns ``429 RULE_EVALUATION_IN_PROGRESS`` when an evaluation is already
    running for this collection, so a double-click cannot race itself.
    """
    service = build_service()
    result = service.evaluate_now(collection_id, build_caller(), matcher=build_rule_matcher())
    return json_response(result)


@app.delete("/collections/<collection_id>/rules/<rule_id>")
@tracer.capture_method
def delete_rule(collection_id: str, rule_id: str):
    """Detach a rule. Assets it added stay in the collection."""
    service = build_service()
    deleted = service.delete_rule(collection_id, rule_id, build_caller())
    return json_response({"rule_id": rule_id, "deleted": deleted})


# --- collection types -----------------------------------------------------


@app.get("/collection-types")
@tracer.capture_method
def list_collection_types():
    """All collection types in the tenant (the ``default`` type is seeded)."""
    service = build_service()
    types = service.list_collection_types()
    return paginated_response([t.to_api_response() for t in types])


@app.post("/collection-types")
@tracer.capture_method
def create_collection_type():
    """Create a custom collection type."""
    body: CreateCollectionTypeRequest = parse_request_body(app, CreateCollectionTypeRequest)
    service = build_service()
    created = service.create_collection_type(
        tenant_id=tenant_id(),
        type_id=body.type_id,
        name=body.name,
        caller=build_caller(),
        description=body.description,
        icon=body.icon,
        color=body.color,
        schema_id=body.schema_id,
        allowed_asset_types=body.allowed_asset_types,
        default_metadata=body.default_metadata,
    )
    return json_response(created.to_api_response(), status_code=201)


@app.get("/collection-types/<type_id>")
@tracer.capture_method
def get_collection_type(type_id: str):
    """Fetch one collection type."""
    service = build_service()
    return json_response(service.get_collection_type(type_id).to_api_response())


@app.put("/collection-types/<type_id>")
@tracer.capture_method
def update_collection_type(type_id: str):
    """Update a custom collection type (system types are read-only)."""
    body: UpdateCollectionTypeRequest = parse_request_body(app, UpdateCollectionTypeRequest)
    updates = body.model_dump(exclude_unset=True, exclude_none=True)
    service = build_service()
    updated = service.update_collection_type(type_id, updates, build_caller(), tenant_id())
    return json_response(updated.to_api_response())


@app.delete("/collection-types/<type_id>")
@tracer.capture_method
def delete_collection_type(type_id: str):
    """Delete a custom type (blocked for system types and types in use)."""
    service = build_service()
    deleted = service.delete_collection_type(type_id, build_caller(), tenant_id())
    return json_response({"type_id": type_id, "deleted": deleted})
