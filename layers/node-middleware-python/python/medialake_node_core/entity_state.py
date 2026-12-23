"""Changing an entity's state, and removing an entity relationship, from a node.

=====================================  ====================================  ======================
Call                                   Route                                 Permission
=====================================  ====================================  ======================
:func:`archive_entity`                 ``POST /entities/{id}/archive``       ``entities:transition``
:func:`trash_entity`                   ``DELETE /entities/{id}``             ``entities:delete``
:func:`restore_entity`                 ``POST /entities/{id}/restore``       ``entities:restore``
:func:`list_entity_relationships`      ``GET /entities/{id}/relationships``  ``entities:read``
:func:`delete_entity_relationship`     ``DELETE /entities/{id}/relationships/{rid}``  ``entities:link``
=====================================  ====================================  ======================

A refusal raises a :class:`~medialake_node_core.service_errors.ServiceCallError` subclass;
a node tells the cases apart by ``.code``. The codes a node maps are named here:
:data:`UNATTENDED_IDENTITIES_OFF` (403 on archive while ``faces.unattended_identities`` is
off), :data:`NOT_AN_IDENTITY` (archive of an entity that is not an identity),
:data:`NOT_IN_TRASH` and :data:`ENTITY_TYPE_UNAVAILABLE` (409 on restore).

Trash answers 204 whether or not the entity was already in the trash; purge is never
offered.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from medialake_node_core.errors import NodeContractError, NodePermanentError
from medialake_node_core.service_errors import error_for_response
from medialake_node_core.service_urls import ServicePaths, service_url

__all__ = [
    "ENTITY_TYPE_UNAVAILABLE",
    "NOT_AN_IDENTITY",
    "NOT_IN_TRASH",
    "UNATTENDED_IDENTITIES_OFF",
    "archive_entity",
    "delete_entity_relationship",
    "list_entity_relationships",
    "restore_entity",
    "trash_entity",
]

_SERVICE = "Entities Service"

UNATTENDED_IDENTITIES_OFF = "UNATTENDED_IDENTITIES_OFF"
NOT_AN_IDENTITY = "ENT_NOT_AN_IDENTITY"
NOT_IN_TRASH = "NOT_IN_TRASH"
ENTITY_TYPE_UNAVAILABLE = "ENTITY_TYPE_UNAVAILABLE"

#: The relationships route's largest page.
_RELATIONSHIP_PAGE = 500


def _url(entity_id: str, sub_path: str = "") -> str:
    if not entity_id:
        raise NodePermanentError("An entity call needs an entity id.")
    return service_url(ServicePaths.ENTITIES, f"/{quote(entity_id, safe='')}{sub_path}")


def _send(
    http: Any, method: str, url: str, *, action: str, none_on_404: bool = False, **kwargs: Any
) -> Any:
    """One call; the response on a 2xx, ``None`` on a 404 when asked, else the typed error."""
    if http is None:
        raise NodePermanentError(f"{action} needs ctx.http; none is configured.")
    response = getattr(http, method)(url, **kwargs)
    status = int(getattr(response, "status_code", 0) or 0)
    if 200 <= status < 300:
        return response
    if status == 404 and none_on_404:
        return None
    raise error_for_response(response, service=_SERVICE, action=action)


def _data(response: Any, action: str) -> dict[str, Any]:
    payload = response.json()
    data = payload.get("data", payload) if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise NodeContractError(f"{_SERVICE} answered {action} with something not an object.")
    return data


def archive_entity(
    http: Any, entity_id: str, *, policy_ref: str, run_id: str, reason: str | None = None
) -> dict[str, Any]:
    """Archive an identity under a policy; the entity back. Re-archiving converges.

    ``policy_ref`` and ``run_id`` are the unattended evidence the route requires
    (``authorization: {policyRef, runId}``).

    Raises:
        NodePermanentError: ``policy_ref`` or ``run_id`` is empty (nothing is sent).
        ServiceDeniedError: 403, ``.code`` :data:`UNATTENDED_IDENTITIES_OFF` for the gate.
        ServiceRefusedError: any other 4xx, ``.code`` :data:`NOT_AN_IDENTITY` for a
            non-identity entity.
    """
    if not policy_ref or not run_id:
        raise NodePermanentError("Archiving an entity needs both a policy_ref and a run_id.")
    body: dict[str, Any] = {"authorization": {"policyRef": policy_ref, "runId": run_id}}
    if reason:
        body["reason"] = reason
    url = _url(entity_id, "/archive")
    return _data(_send(http, "post", url, action="archiving an entity", json=body), "archive")


def trash_entity(http: Any, entity_id: str) -> None:
    """Move an entity to the trash (204). Already in the trash is a success too.

    Raises:
        ServiceRefusedError: 404 when the entity does not exist; any other 4xx.
    """
    _send(http, "delete", _url(entity_id), action="trashing an entity")


def restore_entity(http: Any, entity_id: str) -> dict[str, Any]:
    """Bring an entity back from the trash; the entity back.

    Raises:
        ServiceRefusedError: 409 with ``.code`` :data:`NOT_IN_TRASH` or
            :data:`ENTITY_TYPE_UNAVAILABLE`; 404 when the entity does not exist.
    """
    url = _url(entity_id, "/restore")
    return _data(_send(http, "post", url, action="restoring an entity", json={}), "restore")


def list_entity_relationships(
    http: Any,
    entity_id: str,
    *,
    relationship_type: str | None = None,
    counterpart_id: str | None = None,
    direction: str | None = None,
    limit: int = 1000,
) -> list[dict[str, Any]]:
    """Every relationship of the entity matching the filters, following the cursor.

    Rows are the route's items (``relationshipId``, ``relationshipType``, endpoints).

    Raises:
        NodePermanentError: more than ``limit`` rows match (the list is not cut short).
        ServiceCallError: a non-2xx answer.
    """
    url = _url(entity_id, "/relationships")
    filters = {
        "relationshipType": relationship_type,
        "counterpartId": counterpart_id,
        "direction": direction,
    }
    params: dict[str, Any] = {"pageSize": _RELATIONSHIP_PAGE}
    params.update({k: v for k, v in filters.items() if v})
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = dict(params, cursor=cursor) if cursor else dict(params)
        data = _data(
            _send(http, "get", url, action="listing entity relationships", params=page),
            "relationships",
        )
        rows.extend(r for r in data.get("items") or [] if isinstance(r, dict))
        if len(rows) > limit:
            raise NodePermanentError(
                f"Entity {entity_id} has more than {limit} matching relationships."
            )
        pagination = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
        cursor = pagination.get("nextCursor")
        if not cursor:
            return rows


def delete_entity_relationship(http: Any, entity_id: str, relationship_id: str) -> bool:
    """Delete a relationship from either endpoint: ``True`` when deleted (204), ``False``
    when the entity is not an endpoint of it (404: the edge is gone).

    Raises:
        NodePermanentError: no ``relationship_id``.
        ServiceCallError: any other non-2xx answer.
    """
    if not relationship_id:
        raise NodePermanentError("Deleting an entity relationship needs a relationship id.")
    url = _url(entity_id, f"/relationships/{quote(relationship_id, safe='')}")
    response = _send(
        http, "delete", url, action="deleting an entity relationship", none_on_404=True
    )
    return response is not None
