"""Upload location memory — recents (top 3) + favorites, per user, per tenant.

A *location* is a target + folder tuple: ``{targetType: connector|alias,
targetId, folder}``. Recents are maintained automatically on every targeted
presign (most-recent-first, capped); favorites are explicit. Personal by
default (admin-seeded/shared favorites are deferred by design decision).

Rows live in the uploads aliases table, tenant+user-partitioned:
    PK = TENANT#{t}#USER#{u}
    SK = UPLOAD_LOC#RECENT            (one item, ordered list attribute)
    SK = UPLOAD_LOC#FAV#{fingerprint} (one item per favorite)
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

from shared_utilities.tenant_keys import user_pk

dynamodb = boto3.resource("dynamodb")

RECENT_LIMIT = 3
_SK_RECENT = "UPLOAD_LOC#RECENT"
_SK_FAV_PREFIX = "UPLOAD_LOC#FAV#"


def _user_pk(tenant_id: str, user_id: str) -> str:
    return user_pk(tenant_id, user_id)


def _normalize_folder(folder: str | None) -> str:
    """One canonical folder form so fingerprints match across producers.

    record_recent (derived from an S3 key) and add_favorite (client-supplied)
    must agree, or the same location yields two fingerprints and a favorite can
    never be removed by the client that created it.
    """
    value = (folder or "").strip().lstrip("/")
    if value and not value.endswith("/"):
        value += "/"
    return value


def _location(target_type: str, target_id: str, folder: str) -> dict[str, str]:
    return {
        "targetType": target_type,
        "targetId": target_id,
        "folder": _normalize_folder(folder),
    }


def _fingerprint(location: dict[str, str]) -> str:
    # Defensive .get(): recents read back from DynamoDB may predate a field.
    raw = (
        f"{location.get('targetType', '')}#"
        f"{location.get('targetId', '')}#{location.get('folder', '')}"
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def record_recent(
    table_name: str,
    *,
    tenant_id: str,
    user_id: str,
    target_type: str,
    target_id: str,
    folder: str = "",
) -> None:
    """Record a location as most-recently-used (deduped, capped at RECENT_LIMIT).

    Best-effort by contract: called from the presign hot path, so a failure is
    swallowed by the caller — location memory must never fail an upload.
    """
    table = dynamodb.Table(table_name)
    location = _location(target_type, target_id, folder)
    key = {"PK": _user_pk(tenant_id, user_id), "SK": _SK_RECENT}
    existing = table.get_item(Key=key).get("Item", {})
    recents: list[dict[str, str]] = [
        r for r in existing.get("locations", []) if _fingerprint(r) != _fingerprint(location)
    ]
    recents.insert(0, location)
    table.put_item(
        Item={
            **key,
            "tenantId": tenant_id,
            "locations": recents[:RECENT_LIMIT],
            "updatedAt": datetime.now(UTC).isoformat(),
        }
    )


def list_recent(table_name: str, *, tenant_id: str, user_id: str) -> list[dict[str, Any]]:
    """The caller's most recent upload locations (most-recent-first, max 3)."""
    table = dynamodb.Table(table_name)
    item = table.get_item(Key={"PK": _user_pk(tenant_id, user_id), "SK": _SK_RECENT}).get("Item")
    return list((item or {}).get("locations", []))


def add_favorite(
    table_name: str,
    *,
    tenant_id: str,
    user_id: str,
    target_type: str,
    target_id: str,
    folder: str = "",
    display_name: str = "",
) -> dict[str, Any]:
    """Favorite a location (idempotent on the location fingerprint)."""
    table = dynamodb.Table(table_name)
    location = _location(target_type, target_id, folder)
    item: dict[str, Any] = {
        "PK": _user_pk(tenant_id, user_id),
        "SK": f"{_SK_FAV_PREFIX}{_fingerprint(location)}",
        "tenantId": tenant_id,
        **location,
        "createdAt": datetime.now(UTC).isoformat(),
    }
    if display_name:
        item["displayName"] = display_name
    table.put_item(Item=item)
    return item


def remove_favorite(
    table_name: str,
    *,
    tenant_id: str,
    user_id: str,
    target_type: str,
    target_id: str,
    folder: str = "",
) -> None:
    """Remove a favorite (idempotent)."""
    table = dynamodb.Table(table_name)
    location = _location(target_type, target_id, folder)
    table.delete_item(
        Key={
            "PK": _user_pk(tenant_id, user_id),
            "SK": f"{_SK_FAV_PREFIX}{_fingerprint(location)}",
        }
    )


def list_favorites(table_name: str, *, tenant_id: str, user_id: str) -> list[dict[str, Any]]:
    """The caller's favorited upload locations."""
    table = dynamodb.Table(table_name)
    items: list[dict[str, Any]] = []
    params: dict[str, Any] = {
        "KeyConditionExpression": (
            Key("PK").eq(_user_pk(tenant_id, user_id)) & Key("SK").begins_with(_SK_FAV_PREFIX)
        ),
    }
    while True:
        resp = table.query(**params)
        items.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        params["ExclusiveStartKey"] = last
    return [
        {
            "targetType": i.get("targetType", ""),
            "targetId": i.get("targetId", ""),
            "folder": i.get("folder", ""),
            "displayName": i.get("displayName", ""),
        }
        for i in items
    ]
