"""Upload grants — reverse-indexed principal↔resource grants for connectors/aliases.

A grant means "principal P (a USER or TEAM) may upload to resource R (a connector
or an alias)". Grants are stored so BOTH directions are a query, never a scan:

  * principal → resources  (the LIST path — "what can this caller upload to?"):
      PK     = TENANT#{t}#{USER|TEAM}#{principalId}
      SK     = UPLOAD_GRANT#{CONNECTOR|ALIAS}#{resourceId}
  * resource → principals  (the WRITE-time allow-list the Cedar `forbid` needs):
      GSI1PK = TENANT#{t}#{CONNECTOR|ALIAS}#{resourceId}
      GSI1SK = UPLOAD_GRANT#{USER|TEAM}#{principalId}

The list path unions the caller's USER grants with every TEAM grant (subject-type
agnostic, mirroring the permission-set assignment model in
``auth/custom_authorizer/grants_resolver.py``). Because both the list filter and the
Cedar allow-list read the SAME grant items, list-visibility == upload-eligibility:
a caller never sees a target they cannot use.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

dynamodb = boto3.resource("dynamodb")

# Resource types a grant can target.
RESOURCE_CONNECTOR = "connector"
RESOURCE_ALIAS = "alias"
_RESOURCE_TYPES = frozenset({RESOURCE_CONNECTOR, RESOURCE_ALIAS})

# Principal types a grant can be held by.
PRINCIPAL_USER = "user"
PRINCIPAL_TEAM = "team"
_PRINCIPAL_TYPES = frozenset({PRINCIPAL_USER, PRINCIPAL_TEAM})

_GRANT_SK_PREFIX = "UPLOAD_GRANT#"

#: A target's upload access mode (the ``uploadAccess`` attribute of its access
#: row). ``open`` is the default (no row, or no mode): anyone holding the
#: uploads:create capability. ``restricted``: only the granted users and teams.
#: ``closed``: nobody. The edge authorizer and Cedar's UploadTargetAccessPolicy
#: enforce it; the LIST path below mirrors it so visibility == eligibility.
UPLOAD_ACCESS_OPEN = "open"
UPLOAD_ACCESS_RESTRICTED = "restricted"
UPLOAD_ACCESS_CLOSED = "closed"
UPLOAD_ACCESS_MODES = (UPLOAD_ACCESS_OPEN, UPLOAD_ACCESS_RESTRICTED, UPLOAD_ACCESS_CLOSED)
_GSI1 = "resource-index"


def _norm_resource(resource_type: str) -> str:
    rt = (resource_type or "").lower()
    if rt not in _RESOURCE_TYPES:
        raise ValueError(f"Unknown grant resource type: {resource_type!r}")
    return rt


def _norm_principal(principal_type: str) -> str:
    pt = (principal_type or "").lower()
    if pt not in _PRINCIPAL_TYPES:
        raise ValueError(f"Unknown grant principal type: {principal_type!r}")
    return pt


def _principal_pk(tenant_id: str, principal_type: str, principal_id: str) -> str:
    return f"TENANT#{tenant_id}#{principal_type.upper()}#{principal_id}"


def _grant_sk(resource_type: str, resource_id: str) -> str:
    return f"{_GRANT_SK_PREFIX}{resource_type.upper()}#{resource_id}"


def _resource_gsi_pk(tenant_id: str, resource_type: str, resource_id: str) -> str:
    return f"TENANT#{tenant_id}#{resource_type.upper()}#{resource_id}"


def _grant_gsi_sk(principal_type: str, principal_id: str) -> str:
    return f"{_GRANT_SK_PREFIX}{principal_type.upper()}#{principal_id}"


def _allowlist_key(tenant_id: str, resource_type: str, resource_id: str) -> dict[str, str]:
    return {
        "PK": f"TENANT#{tenant_id}#UPLOAD_TARGET#{resource_type.upper()}#{resource_id}",
        "SK": "ALLOWLIST",
    }


_ALLOWLIST_ATTR_BY_PRINCIPAL = {
    PRINCIPAL_USER: "uploadAllowedUsers",
    PRINCIPAL_TEAM: "uploadAllowedTeams",
}


def _apply_allowlist_delta(
    table_name: str,
    *,
    tenant_id: str,
    resource_type: str,
    resource_id: str,
    principal_type: str,
    principal_id: str,
    grant: bool,
) -> None:
    """Apply ONE grant/revoke as an atomic set delta on the ALLOWLIST row.

    Why a delta: re-reading every grant through the eventually consistent GSI
    and rewriting the whole row lets two concurrent grant/revoke calls
    interleave read-modify-write and persist a REVOKED principal in the
    allow-list the edge authorizer evaluates. ``ADD``/``DELETE`` on DynamoDB
    string sets are commutative and idempotent, so concurrent deltas converge
    without a transaction and a revoke can never be lost.

    A row whose sets are empty (DynamoDB removes an emptied set attribute) still
    denies: the Cedar permit is guarded by ``resource has upload_allowed_*``, so
    absent attributes leave it dormant — equivalent to the previous
    row-deletion semantics.
    """
    attr = _ALLOWLIST_ATTR_BY_PRINCIPAL[principal_type]
    table = dynamodb.Table(table_name)
    key = _allowlist_key(tenant_id, resource_type, resource_id)
    if grant:
        table.update_item(
            Key=key,
            UpdateExpression=(
                f"ADD {attr} :p SET tenantId = :t, resourceType = :rt, "
                "resourceId = :rid, updatedAt = :now"
            ),
            ExpressionAttributeValues={
                ":p": {principal_id},
                ":t": tenant_id,
                ":rt": resource_type,
                ":rid": resource_id,
                ":now": datetime.now(UTC).isoformat(),
            },
        )
    else:
        table.update_item(
            Key=key,
            UpdateExpression=f"DELETE {attr} :p SET updatedAt = :now",
            ExpressionAttributeValues={
                ":p": {principal_id},
                ":now": datetime.now(UTC).isoformat(),
            },
        )


def grant_upload(
    table_name: str,
    *,
    tenant_id: str,
    resource_type: str,
    resource_id: str,
    principal_type: str,
    principal_id: str,
    granted_by: str | None = None,
) -> dict[str, Any]:
    """Grant a principal upload access to a connector/alias (idempotent Put)."""
    resource_type = _norm_resource(resource_type)
    principal_type = _norm_principal(principal_type)
    table = dynamodb.Table(table_name)
    item: dict[str, Any] = {
        "PK": _principal_pk(tenant_id, principal_type, principal_id),
        "SK": _grant_sk(resource_type, resource_id),
        "GSI1PK": _resource_gsi_pk(tenant_id, resource_type, resource_id),
        "GSI1SK": _grant_gsi_sk(principal_type, principal_id),
        "tenantId": tenant_id,
        "resourceType": resource_type,
        "resourceId": resource_id,
        "principalType": principal_type,
        "principalId": principal_id,
        "createdAt": datetime.now(UTC).isoformat(),
    }
    if granted_by:
        item["grantedBy"] = granted_by
    table.put_item(Item=item)
    # Keep the authorizer-facing ALLOWLIST row in lockstep with the grant items
    # (atomic set delta — see _apply_allowlist_delta).
    _apply_allowlist_delta(
        table_name,
        tenant_id=tenant_id,
        resource_type=resource_type,
        resource_id=resource_id,
        principal_type=principal_type,
        principal_id=principal_id,
        grant=True,
    )
    return item


def revoke_upload(
    table_name: str,
    *,
    tenant_id: str,
    resource_type: str,
    resource_id: str,
    principal_type: str,
    principal_id: str,
) -> None:
    """Remove a grant (idempotent)."""
    resource_type = _norm_resource(resource_type)
    principal_type = _norm_principal(principal_type)
    table = dynamodb.Table(table_name)
    # Order matters: remove authorization FIRST. If the grant-item
    # deletion below fails, the principal is already denied at the edge and a
    # re-revoke converges; the reverse order could leave a deleted grant with
    # live authorization.
    _apply_allowlist_delta(
        table_name,
        tenant_id=tenant_id,
        resource_type=resource_type,
        resource_id=resource_id,
        principal_type=principal_type,
        principal_id=principal_id,
        grant=False,
    )
    table.delete_item(
        Key={
            "PK": _principal_pk(tenant_id, principal_type, principal_id),
            "SK": _grant_sk(resource_type, resource_id),
        }
    )


def _query_resource_ids_for_principal(
    table: Any, tenant_id: str, principal_type: str, principal_id: str, resource_type: str
) -> list[str]:
    """Resource ids of one type granted to one principal (paginated)."""
    sk_prefix = f"{_GRANT_SK_PREFIX}{resource_type.upper()}#"
    ids: list[str] = []
    params: dict[str, Any] = {
        "KeyConditionExpression": (
            Key("PK").eq(_principal_pk(tenant_id, principal_type, principal_id))
            & Key("SK").begins_with(sk_prefix)
        ),
        "ProjectionExpression": "resourceId",
    }
    while True:
        resp = table.query(**params)
        ids.extend(i["resourceId"] for i in resp.get("Items", []) if "resourceId" in i)
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        params["ExclusiveStartKey"] = last
    return ids


def list_grantable_resource_ids(
    table_name: str,
    *,
    tenant_id: str,
    user_id: str,
    teams: list[str],
    resource_type: str,
) -> list[str]:
    """Ids of a resource type the caller may upload to — the LIST filter.

    Unions the caller's USER grants with every TEAM grant. Deduplicated, order
    stable. Cost is O(#grants for this principal), not O(tenant).
    """
    resource_type = _norm_resource(resource_type)
    table = dynamodb.Table(table_name)

    seen: set[str] = set()
    ordered: list[str] = []
    for rid in _query_resource_ids_for_principal(
        table, tenant_id, PRINCIPAL_USER, user_id, resource_type
    ):
        if rid not in seen:
            seen.add(rid)
            ordered.append(rid)
    for team in teams:
        if not team:
            continue
        for rid in _query_resource_ids_for_principal(
            table, tenant_id, PRINCIPAL_TEAM, team, resource_type
        ):
            if rid not in seen:
                seen.add(rid)
                ordered.append(rid)
    return ordered


def resolve_allowed_principals(
    table_name: str,
    *,
    tenant_id: str,
    resource_type: str,
    resource_id: str,
) -> dict[str, list[str]]:
    """The users/teams allowed to upload to a resource — the WRITE-time allow-list.

    Reads the resource→principals direction via GSI1. This is what a connector/alias
    ``_FetchSpec`` projects as Cedar ``upload_allowed_users`` / ``upload_allowed_teams``.
    """
    resource_type = _norm_resource(resource_type)
    table = dynamodb.Table(table_name)
    users: list[str] = []
    teams: list[str] = []
    params: dict[str, Any] = {
        "IndexName": _GSI1,
        "KeyConditionExpression": (
            Key("GSI1PK").eq(_resource_gsi_pk(tenant_id, resource_type, resource_id))
            & Key("GSI1SK").begins_with(_GRANT_SK_PREFIX)
        ),
        "ProjectionExpression": "principalType, principalId",
    }
    while True:
        resp = table.query(**params)
        for i in resp.get("Items", []):
            pid = i.get("principalId")
            if not pid:
                continue
            if i.get("principalType") == PRINCIPAL_USER:
                users.append(pid)
            elif i.get("principalType") == PRINCIPAL_TEAM:
                teams.append(pid)
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        params["ExclusiveStartKey"] = last
    return {"users": users, "teams": teams}


# ---------------------------------------------------------------------------
# Access mode (open / restricted / closed)
# ---------------------------------------------------------------------------


def set_upload_access(
    table_name: str,
    *,
    tenant_id: str,
    resource_type: str,
    resource_id: str,
    mode: str,
    set_by: str | None = None,
) -> None:
    """Set a target's upload access mode. Grants are kept; they apply when restricted."""
    resource_type = _norm_resource(resource_type)
    if mode not in UPLOAD_ACCESS_MODES:
        raise ValueError(f"Unknown upload access mode: {mode!r}")
    values: dict[str, Any] = {
        ":m": mode,
        ":t": tenant_id,
        ":rt": resource_type,
        ":rid": resource_id,
        ":now": datetime.now(UTC).isoformat(),
        ":by": set_by or "",
    }
    dynamodb.Table(table_name).update_item(
        Key=_allowlist_key(tenant_id, resource_type, resource_id),
        UpdateExpression=(
            "SET uploadAccess = :m, tenantId = :t, resourceType = :rt, resourceId = :rid, "
            "updatedAt = :now, accessSetBy = :by"
        ),
        ExpressionAttributeValues=values,
    )


def _access_from_row(item: dict[str, Any] | None) -> dict[str, Any]:
    item = item or {}
    return {
        "mode": item.get("uploadAccess") or UPLOAD_ACCESS_OPEN,
        "users": sorted(item.get("uploadAllowedUsers") or []),
        "teams": sorted(item.get("uploadAllowedTeams") or []),
    }


def get_upload_access(
    table_name: str, *, tenant_id: str, resource_type: str, resource_id: str
) -> dict[str, Any]:
    """A target's mode and allow-lists (``{"mode", "users", "teams"}``)."""
    resource_type = _norm_resource(resource_type)
    item = (
        dynamodb.Table(table_name)
        .get_item(Key=_allowlist_key(tenant_id, resource_type, resource_id), ConsistentRead=True)
        .get("Item")
    )
    return _access_from_row(item)


def get_upload_access_many(
    table_name: str, *, tenant_id: str, resource_type: str, resource_ids: list[str]
) -> dict[str, dict[str, Any]]:
    """Access for many targets of one type, by id (BatchGetItem, 100 keys a call)."""
    resource_type = _norm_resource(resource_type)
    out = {rid: _access_from_row(None) for rid in resource_ids}
    ids = list(dict.fromkeys(resource_ids))
    for start in range(0, len(ids), 100):
        keys = [_allowlist_key(tenant_id, resource_type, rid) for rid in ids[start : start + 100]]
        request: dict[str, Any] = {table_name: {"Keys": keys}}
        while request:
            resp = dynamodb.meta.client.batch_get_item(RequestItems=request)
            for item in resp.get("Responses", {}).get(table_name, []):
                if item.get("resourceId") in out:
                    out[item["resourceId"]] = _access_from_row(item)
            request = resp.get("UnprocessedKeys") or {}
    return out


def may_upload(access: dict[str, Any], *, user_id: str, teams: list[str]) -> bool:
    """Whether a caller (who holds uploads:create) may upload, by the target's mode."""
    mode = access["mode"]
    if mode == UPLOAD_ACCESS_OPEN:
        return True
    if mode == UPLOAD_ACCESS_RESTRICTED:
        return user_id in access["users"] or bool(set(teams) & set(access["teams"]))
    return False


def delete_upload_access(
    table_name: str, *, tenant_id: str, resource_type: str, resource_id: str
) -> None:
    """Delete a target's access row (when the target itself is deleted)."""
    resource_type = _norm_resource(resource_type)
    dynamodb.Table(table_name).delete_item(
        Key=_allowlist_key(tenant_id, resource_type, resource_id)
    )
