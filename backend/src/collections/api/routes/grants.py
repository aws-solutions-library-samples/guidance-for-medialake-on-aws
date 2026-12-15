"""Sharing, ownership and the move preview.

* ``GET    /collections/<id>/grants``                        list direct and inherited grants  — ``collections.grants:list``
* ``PUT    /collections/<id>/grants/<kind>/<granteeId>``     grant or change a grant           — ``collections.grants:add``
* ``DELETE /collections/<id>/grants/<kind>/<granteeId>``     revoke a grant                    — ``collections.grants:remove``
* ``PUT    /collections/<id>/inheritance``                   stop or resume inheriting         — ``collections.grants:add``
* ``PUT    /collections/<id>/owner``                         transfer ownership                — ``collections:update``
* ``GET    /collections/<id>/move-preview?parentId=``        who gains and loses access        — ``collections:update``
* ``GET    /collections/shareable-principals``               the people picker                 — ``collections.grants:add``

The permission of each route is declared in ``route_permissions.py``. The collection-level
decision (share, transfer, edit) is made by :class:`domain.grants_service.GrantsService` with the
one access rule. Register this router before any ``/collections/<id>`` route that could read a
literal such as ``shareable-principals`` as an id.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools.event_handler.api_gateway import Router
from container import grants_service_for
from domain.errors import CollectionValidationError
from domain.grants_service import GrantListing, GrantRow, MovePreview, Principals
from domain.models import Grant, Owner, OwnerKind
from presenters import PRESERVE_KEYS, collection_view
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest

router = Router()


class PutGrantRequest(BaseRequest):
    level: str
    expires_at: str | None = None


class InheritanceRequest(BaseRequest):
    inherit: bool


class OwnerBody(BaseRequest):
    kind: str
    id: str = Field(min_length=1, max_length=128)


class TransferOwnerRequest(BaseRequest):
    owner: OwnerBody
    expected_version: int | None = Field(default=None, ge=1)


def _query(name: str) -> str | None:
    value = router.current_event.get_query_string_value(name, default_value=None)
    return value if value not in ("", None) else None


# --- views ---


def grant_view(grant: Grant, *, active: bool = True) -> dict[str, Any]:
    return {
        "grantee_kind": grant.grantee_kind.value,
        "grantee_id": grant.grantee_id,
        "level": grant.level.value,
        "expires_at": grant.expires_at,
        "granted_by": grant.granted_by,
        "granted_at": grant.granted_at,
        "active": active,
    }


def _row_view(row: GrantRow) -> dict[str, Any]:
    return {
        **grant_view(row.grant, active=row.active),
        "inherited": row.inherited,
        "source_collection_id": row.source_id,
        "source_collection_name": row.source_name,
    }


def _listing_view(listing: GrantListing) -> dict[str, Any]:
    return {
        "items": [_row_view(r) for r in listing.rows],
        "inherit": listing.collection.inherit,
        "owner": {
            "kind": listing.collection.owner.kind.value,
            "id": listing.collection.owner.id,
        },
        "tenant_wide_allowed": listing.tenant_wide_allowed,
        "grant_count": listing.active_count,
        "limit": listing.limit,
        "version": listing.collection.version,
    }


def _principals_view(principals: Principals) -> dict[str, Any]:
    return {
        "users": principals.users,
        "teams": principals.teams,
        "truncated": {"users": principals.users_truncated, "teams": principals.teams_truncated},
    }


def _preview_view(preview: MovePreview) -> dict[str, Any]:
    def side(changes) -> list[dict[str, Any]]:
        return [
            {"kind": c.kind, "id": c.id, "name": c.name, "before": c.before, "after": c.after}
            for c in changes
        ]

    return {
        "gained": {"count": preview.gained_count, "items": side(preview.gained)},
        "lost": {"count": preview.lost_count, "items": side(preview.lost)},
        "tenant_wide": (
            {"before": preview.tenant_wide[0], "after": preview.tenant_wide[1]}
            if preview.tenant_wide
            else None
        ),
    }


# --- routes ---


@router.get("/collections/shareable-principals")
def shareable_principals():
    service, caller = grants_service_for(get_current_context())
    principals = service.shareable_principals(caller, search=_query("search"))
    return json_response(_principals_view(principals), app=router)


@router.get("/collections/<collection_id>/grants")
def list_grants(collection_id: str):
    service, caller = grants_service_for(get_current_context())
    return json_response(_listing_view(service.list_grants(caller, collection_id)), app=router)


@router.put("/collections/<collection_id>/grants/<kind>/<grantee_id>")
def put_grant(collection_id: str, kind: str, grantee_id: str):
    body = parse_request_body(router, PutGrantRequest)
    service, caller = grants_service_for(get_current_context())
    grant = service.put_grant(
        caller,
        collection_id,
        kind,
        grantee_id,
        level=body.level,
        expires_at=body.expires_at,
    )
    return json_response(grant_view(grant), app=router)


@router.delete("/collections/<collection_id>/grants/<kind>/<grantee_id>")
def remove_grant(collection_id: str, kind: str, grantee_id: str):
    service, caller = grants_service_for(get_current_context())
    service.remove_grant(caller, collection_id, kind, grantee_id)
    return json_response(
        {"grantee_kind": kind, "grantee_id": grantee_id, "removed": True}, app=router
    )


@router.put("/collections/<collection_id>/inheritance")
def set_inheritance(collection_id: str):
    body = parse_request_body(router, InheritanceRequest)
    service, caller = grants_service_for(get_current_context())
    resolved = service.set_inheritance(caller, collection_id, body.inherit)
    return json_response(collection_view(resolved), app=router, preserve_keys=PRESERVE_KEYS)


@router.put("/collections/<collection_id>/owner")
def transfer_owner(collection_id: str):
    body = parse_request_body(router, TransferOwnerRequest)
    try:
        owner = Owner(kind=OwnerKind(body.owner.kind), id=body.owner.id)
    except ValueError:
        raise CollectionValidationError("owner.kind is not valid", field="owner.kind") from None
    service, caller = grants_service_for(get_current_context())
    resolved = service.transfer_owner(
        caller, collection_id, owner, expected_version=body.expected_version
    )
    return json_response(collection_view(resolved), app=router, preserve_keys=PRESERVE_KEYS)


@router.get("/collections/<collection_id>/move-preview")
def move_preview(collection_id: str):
    service, caller = grants_service_for(get_current_context())
    preview = service.move_preview(caller, collection_id, _query("parentId"))
    return json_response(_preview_view(preview), app=router)
