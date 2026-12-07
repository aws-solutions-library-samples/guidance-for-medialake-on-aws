"""Upload aliases — Uploads-owned, first-class (but NOT an entity-service entity).

An alias is a named upload target that resolves, server-side, to a connector +
destination prefix (+ type/size constraints). End users granted an alias can
upload through it WITHOUT holding any ``connectors:*`` and without ever seeing the
underlying connector — the alias is the connector-hiding layer.

Stored tenant-partitioned so tenant isolation holds by construction, with the
tenant as the partition key so a tenant's aliases are a single Query:
    PK = TENANT#{t}
    SK = UPLOAD_ALIAS#{aliasId}
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

from shared_utilities import new_id
from shared_utilities.tenant_keys import tenant_pk

dynamodb = boto3.resource("dynamodb")

_SK_PREFIX = "UPLOAD_ALIAS#"


def _alias_key(tenant_id: str, alias_id: str) -> dict[str, str]:
    return {"PK": tenant_pk(tenant_id), "SK": f"{_SK_PREFIX}{alias_id}"}


def create_alias(
    table_name: str,
    *,
    tenant_id: str,
    connector_id: str,
    destination_prefix: str,
    display_name: str,
    allowed_types: list[str] | None = None,
    max_size: int | None = None,
    created_by: str | None = None,
    system: bool = False,
) -> dict[str, Any]:
    """Create an alias record. Returns the stored item (with generated aliasId).

    ``system`` marks an alias the platform provisioned rather than a user. It stays
    listable and usable — a system destination nobody can see is a destination
    nobody can debug — but :func:`delete_alias` refuses it. Without the flag the
    only way to protect a seeded alias would be to hide it, which trades one
    problem for a worse one.
    """
    alias_id = new_id()
    table = dynamodb.Table(table_name)
    item: dict[str, Any] = {
        **_alias_key(tenant_id, alias_id),
        "tenantId": tenant_id,
        "aliasId": alias_id,
        "connectorId": connector_id,
        "destinationPrefix": destination_prefix,
        "displayName": display_name,
        "allowedTypes": allowed_types or [],
        "createdAt": datetime.now(UTC).isoformat(),
    }
    if max_size is not None:
        item["maxSize"] = max_size
    if created_by:
        item["createdBy"] = created_by
    if system:
        item["system"] = True
    table.put_item(Item=item)
    return item


def get_alias(table_name: str, tenant_id: str, alias_id: str) -> dict[str, Any] | None:
    """Fetch one alias (tenant-scoped point read → cross-tenant reads miss)."""
    table = dynamodb.Table(table_name)
    resp = table.get_item(Key=_alias_key(tenant_id, alias_id))
    return resp.get("Item")


def get_aliases(table_name: str, tenant_id: str, alias_ids: list[str]) -> list[dict[str, Any]]:
    """Hydrate a set of aliases by id (used to list the caller's granted aliases).

    Order follows ``alias_ids``; ids with no record are skipped.
    """
    result: list[dict[str, Any]] = []
    for alias_id in alias_ids:
        item = get_alias(table_name, tenant_id, alias_id)
        if item:
            result.append(item)
    return result


def list_aliases(table_name: str, tenant_id: str) -> list[dict[str, Any]]:
    """All aliases in a tenant (admin/manage surface) — a single tenant Query."""
    table = dynamodb.Table(table_name)
    items: list[dict[str, Any]] = []
    params: dict[str, Any] = {
        "KeyConditionExpression": (
            Key("PK").eq(tenant_pk(tenant_id)) & Key("SK").begins_with(_SK_PREFIX)
        ),
    }
    while True:
        resp = table.query(**params)
        items.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        params["ExclusiveStartKey"] = last
    return items


class SystemAliasProtected(Exception):
    """Raised when a caller tries to delete a platform-provisioned alias."""

    def __init__(self, alias_id: str) -> None:
        super().__init__(
            f"Upload alias '{alias_id}' is provisioned by the platform and cannot be deleted"
        )
        self.alias_id = alias_id


def delete_alias(table_name: str, tenant_id: str, alias_id: str) -> None:
    """Delete an alias (idempotent).

    Refuses a ``system`` alias. Deleting one would strip the destination that
    saving generated media depends on, and because the seeder only creates what is
    missing, a later deploy would put it back with a NEW id — silently orphaning
    every grant pointing at the old one. Cheaper to refuse than to reconcile.
    """
    existing = get_alias(table_name, tenant_id, alias_id)
    if existing and existing.get("system"):
        raise SystemAliasProtected(alias_id)
    table = dynamodb.Table(table_name)
    table.delete_item(Key=_alias_key(tenant_id, alias_id))
