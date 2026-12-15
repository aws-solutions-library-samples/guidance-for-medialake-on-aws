"""Collection type routes (design: Types, API).

* ``GET    /collection-types``            list              ``collection-types:list``
* ``POST   /collection-types``            create            ``collection-types:create``
* ``GET    /collection-types/<typeId>``   read              ``collection-types:read``
* ``GET    /collection-types/<typeId>/schema`` compiled block schema  ``collection-types:read``
* ``PATCH  /collection-types/<typeId>``   update (``expectedVersion``)  ``collection-types:update``
* ``DELETE /collection-types/<typeId>``   delete            ``collection-types:delete``

The permissions are enforced by the custom authorizer (``route_permissions``) and are separate
from ordinary collection edit rights (R-T4). The system ``default`` type is created for the
tenant on first use and cannot be changed or deleted. A type that any collection still uses
cannot be deleted (``COLLECTION_TYPE_IN_USE``).
"""

from __future__ import annotations

from typing import Any

import container
from aws_lambda_powertools.event_handler.api_gateway import Router
from domain.models import CollectionType, Page
from domain.types_service import UPDATABLE
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.api_helpers import paginated_response, to_snake_case_dict
from shared_utilities.exceptions import ValidationError
from shared_utilities.models import BaseRequest

router = Router()


class _TypeFields(BaseRequest):
    name: str | None = None
    description: str | None = None
    icon: str | None = None
    color: str | None = None
    allowed_item_kinds: list[Any] | None = None
    allowed_media_types: list[Any] | None = None
    no_duplicate_assets: bool | None = None
    versioned: bool | None = None
    #: ``{namespace, major}``; validated by the service.
    block: dict[str, Any] | None = None
    #: ``{toolbar, itemMenu, bulkBar}``; validated by the service.
    actions: dict[str, Any] | None = None


class CreateTypeRequest(_TypeFields):
    type_id: str = Field(min_length=1, max_length=128)
    name: str  # type: ignore[assignment]


class UpdateTypeRequest(_TypeFields):
    expected_version: int = Field(ge=1)


def type_view(collection_type: CollectionType) -> dict[str, Any]:
    """A type as the API shows it (``json_response`` converts the keys to camelCase)."""
    view = collection_type.model_dump(mode="json", exclude_none=True)
    view.pop("tenant_id", None)
    return view


def _limit() -> int:
    raw = (router.current_event.query_string_parameters or {}).get("limit")
    if raw is None:
        return 100
    if not raw.isdigit() or int(raw) < 1:
        raise ValidationError("limit must be a positive integer", field="limit")
    return int(raw)


def _fields(body: BaseRequest, *, only: set[str] | None = None) -> dict[str, Any]:
    """The fields the client sent, as snake_case values (actions keys converted too)."""
    sent = body.model_dump(exclude_unset=True)
    if only is not None:
        sent = {k: v for k, v in sent.items() if k in only}
    if isinstance(sent.get("actions"), dict):
        sent["actions"] = to_snake_case_dict(sent["actions"])
    return sent


@router.get("/collection-types")
def list_types():
    """List the tenant's types, the system ``default`` first created on first use."""
    ctx = get_current_context()
    limit = _limit()
    page: Page[CollectionType] = container.types_service_factory(ctx.tenant_id).list(
        limit=limit, token=(router.current_event.query_string_parameters or {}).get("cursor")
    )
    return paginated_response(
        [type_view(t) for t in page.items],
        next_cursor=page.next_token,
        has_more=page.next_token is not None,
        page_size=limit,
        app=router,
    )


@router.post("/collection-types")
def create_type():
    body = parse_request_body(router, CreateTypeRequest)
    ctx = get_current_context()
    fields = _fields(body, only=UPDATABLE)
    created = container.types_service_factory(ctx.tenant_id).create(
        ctx.user_id, type_id=body.type_id, **fields
    )
    return json_response(type_view(created), status_code=201, app=router)


@router.get("/collection-types/<type_id>")
def get_type(type_id: str):
    ctx = get_current_context()
    return json_response(
        type_view(container.types_service_factory(ctx.tenant_id).get(type_id)), app=router
    )


@router.get("/collection-types/<type_id>/schema")
def get_type_schema(type_id: str):
    """The compiled JSON Schema of the type's block, for a form (``?major=`` for an older major)."""
    raw = (router.current_event.query_string_parameters or {}).get("major")
    if raw is not None and not (raw.isdigit() and int(raw) >= 1):
        raise ValidationError("major must be a positive integer", field="major")
    ctx = get_current_context()
    found, block = container.types_service_factory(ctx.tenant_id).schema(
        type_id, int(raw) if raw is not None else None
    )
    view: dict[str, Any] = {"type_id": found.type_id, "schema": None}
    if block is not None:
        view.update(
            namespace=block.namespace,
            major=block.major,
            content_hash=block.content_hash,
            schema=block.schema,
        )
    return json_response(view, app=router, preserve_keys={"schema"})


@router.patch("/collection-types/<type_id>")
def update_type(type_id: str):
    body = parse_request_body(router, UpdateTypeRequest)
    ctx = get_current_context()
    updated = container.types_service_factory(ctx.tenant_id).update(
        ctx.user_id,
        type_id,
        expected_version=body.expected_version,
        changes=_fields(body, only=UPDATABLE),
    )
    return json_response(type_view(updated), app=router)


@router.delete("/collection-types/<type_id>")
def delete_type(type_id: str):
    ctx = get_current_context()
    container.types_service_factory(ctx.tenant_id).delete(type_id)
    return json_response({"type_id": type_id, "deleted": True}, app=router)
