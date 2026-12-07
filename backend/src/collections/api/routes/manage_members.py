"""Member routes — ``/collections/{id}/members``.

A **member** is a user OR team the collection is shared with, carrying a
permission level. Persisted in the core row's ``shared_with_users`` /
``shared_with_teams`` maps (the authz source of truth). Surfaced as "users" in
the UI. Maps to ``collections.members:*``.
"""

from __future__ import annotations

from aws_lambda_powertools import Logger
from dependencies import build_caller, build_service
from handler import app, tracer

from models import AddMemberRequest, UpdateMemberRequest
from shared_utilities import json_response, parse_request_body
from shared_utilities.pagination import paginated_response

logger = Logger(child=True)


@app.get("/collections/<collection_id>/members")
@tracer.capture_method
def list_collection_members(collection_id: str):
    """List the users and teams a collection is shared with."""
    service = build_service()
    members = service.list_members(collection_id, build_caller())
    return paginated_response([m.to_api_response() for m in members])


@app.post("/collections/<collection_id>/members")
@tracer.capture_method
def add_collection_member(collection_id: str):
    """Share with a user or team at a permission level (or update it)."""
    body: AddMemberRequest = parse_request_body(app, AddMemberRequest)
    service = build_service()
    member = service.add_member(
        collection_id,
        body.principal_id,
        build_caller(),
        principal_type=body.principal_type,
        permission=body.permission,
        expires_at=body.expires_at,
    )
    return json_response(member.to_api_response(), status_code=201)


@app.put("/collections/<collection_id>/members/<principal_id>")
@tracer.capture_method
def update_collection_member(collection_id: str, principal_id: str):
    """Change a member's permission level or expiry (idempotent upsert).

    The principal is taken from the path; the body carries only the grant.
    """
    body: UpdateMemberRequest = parse_request_body(app, UpdateMemberRequest)
    service = build_service()
    member = service.add_member(
        collection_id,
        principal_id,
        build_caller(),
        principal_type=body.principal_type,
        permission=body.permission,
        expires_at=body.expires_at,
    )
    return json_response(member.to_api_response())


@app.delete("/collections/<collection_id>/members/<principal_id>")
@tracer.capture_method
def remove_collection_member(collection_id: str, principal_id: str):
    """Revoke a user's or team's access.

    A principal may always remove *itself* from a share.
    """
    service = build_service()
    removed = service.remove_member(collection_id, principal_id, build_caller())
    return json_response({"principal_id": principal_id, "removed": removed})
