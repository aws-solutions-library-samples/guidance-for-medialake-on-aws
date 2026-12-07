"""Self-contained metadata-grants resolution for the Custom Authorizer.

The custom authorizer injects the caller's **effective** ``metadata_grants``
 into the API Gateway request context as ONE JSON-string field so every
scope owner (Asset/Entity write paths, promote/rollback, Schema's
``?effective=true``) runs the shared matcher locally — no permissions-service
round-trip on the hot path (Tech Plan decision 3).

Packaging note (why this file exists at all)
---------------------------------------------
The authorizer bundle is shipped via ``Code.from_asset()`` and CANNOT import
``shared_utilities`` (layer isolation — see the comment in
``shared_utilities.event_constants`` about the authorizer keeping self-contained
copies). So this module keeps a self-contained copy of the *grant shape* and the
*permissions-table read* rather than importing
``shared_utilities.metadata_grants`` / the permissions domain repository. The
grant shape here MUST stay wire-compatible with
``shared_utilities.metadata_grants.MetadataGrant`` — the downstream consumers
parse the same JSON back into that model.

New machinery (Tech Plan decision 3, validation finding)
--------------------------------------------------------
User permissions ride the JWT ``custom:permissions`` claim today — the authorizer
has never read the permissions store for users. Grants resolution is therefore a
*new*, scoped permissions-table read (+ new IAM grant in the CDK construct), not
an extension of an existing lookup.

In-container memo only (Tech Plan decision 4 / Errata B, revised by user ruling)
--------------------------------------------------------------------------------
The original ruling was "no grants cache — not in DynamoDB, not in memory". The
user revised it for the TAMS playback speed-ups: an **in-memory memo inside the
authorizer container**, of at most **60 seconds**, is allowed. It is keyed on
(tenant, principal, teams, role), so a changed team list or role misses it, and
holds at most :data:`_GRANTS_MEMO_MAX_ENTRIES` entries (LRU-evicted on top of the
TTL). Worst-case grant-revocation lag is therefore the memo TTL (60 s), inside the
L1 (300 s) *decision* cache. Only a successful read is memoised; a failed read
yields ``[]`` and is retried on the next authorization.

An **external or shared cache is still forbidden** — no DynamoDB table, cache service or
any other store. IP allowlists, API-key scopes and rate limiting are not part of
this module and stay per request. ``GRANTS_MEMO_TTL_SECONDS`` (set by ApiStack from
``ApiGateway.AUTHORIZER_GRANTS_MEMO_TTL_SECONDS``) sets the TTL; it is clamped to
0–60 and 0 turns the memo off.

Budget + escape hatch (context sizing)
--------------------------------------
The serialized ``metadataGrants`` field is capped at :data:`MAX_GRANTS_FIELD_BYTES`
(4 KB) AND the total authorizer context is bounded by API Gateway's documented
limit. On overflow the field is TRUNCATED to the empty string and an error is
logged. Scope owners treat an EMPTY ``metadataGrants`` field as "grants unknown"
and fall back to a direct permissions-store read (that fallback is B3.4's wiring
concern — documented here as the contract, implemented downstream).
"""

from __future__ import annotations

import json
import os
import time
from collections import OrderedDict
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

# ---------------------------------------------------------------------------
# Grant vocabulary — self-contained mirror of
# shared_utilities.metadata_grants. Kept minimal (the authorizer only needs to
# READ + serialize grants; it never runs the matcher). The action/scope
# vocabularies are asserted in sync by a unit test.
# ---------------------------------------------------------------------------

METADATA_ACTIONS: frozenset[str] = frozenset({"write", "promote", "rollback"})
METADATA_SCOPES: frozenset[str] = frozenset({"asset", "entity", "relationship", "collection"})

#: Serialized ``metadataGrants`` field byte cap. 4 KB leaves
#: ample headroom under API Gateway's total-context limit for the other fields.
MAX_GRANTS_FIELD_BYTES: int = 4 * 1024

#: API Gateway's total authorizer-context size limit. AWS documents the mapped
#: context (the JSON object passed to ``$context.authorizer``) as bounded; we
#: enforce a conservative ceiling so a max-realistic tenant grant set can never
#: push the whole context past what API Gateway will accept.
MAX_TOTAL_CONTEXT_BYTES: int = 8 * 1024

_PERMISSIONS_TABLE_ENV_VAR = "PERMISSIONS_TABLE_NAME"

# Module-level singleton — created once per cold start, reused across warm
# invocations (mirrors ``permissions/infra/repositories`` and the other bundle
# modules). No AWS client is built at import time.
_dynamodb: Any = None


#: The user's ceiling for the in-container grants memo (Errata B, revised).
GRANTS_MEMO_MAX_TTL_SECONDS: int = 60
_GRANTS_MEMO_TTL_ENV_VAR = "GRANTS_MEMO_TTL_SECONDS"
#: Bound on memo entries per container; the least recently used is evicted first.
_GRANTS_MEMO_MAX_ENTRIES: int = 1000

#: The memo's clock (a seam for the expiry tests).
_clock = time.monotonic


class _GrantsMemo:
    """A bounded LRU of serialized grant sets, each kept for ``ttl`` seconds.

    Plain standard library: ``cachetools`` ships only in the deployed bundle's
    dependency layer, and this module is also imported by the backend auth suite.
    Used from the handler thread only.
    """

    def __init__(self, ttl: int, max_entries: int) -> None:
        self.ttl = ttl
        self._max = max_entries
        self._entries: OrderedDict[tuple, tuple[float, str]] = OrderedDict()

    def get(self, key: tuple) -> str | None:
        hit = self._entries.get(key)
        if hit is None:
            return None
        expires_at, value = hit
        if _clock() >= expires_at:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return value

    def put(self, key: tuple, value: str) -> None:
        self._entries[key] = (_clock() + self.ttl, value)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max:
            self._entries.popitem(last=False)

    def __len__(self) -> int:
        return len(self._entries)


_grants_memo: _GrantsMemo | None = None


def grants_memo_ttl_seconds() -> int:
    """The memo TTL from ``GRANTS_MEMO_TTL_SECONDS``, clamped to 0–60 (default 60)."""
    raw = os.environ.get(_GRANTS_MEMO_TTL_ENV_VAR, "")
    try:
        ttl = int(raw) if raw.strip() else GRANTS_MEMO_MAX_TTL_SECONDS
    except ValueError:
        ttl = GRANTS_MEMO_MAX_TTL_SECONDS
    return max(0, min(ttl, GRANTS_MEMO_MAX_TTL_SECONDS))


def _memo() -> _GrantsMemo | None:
    """The container's grants memo, built on first use; None when the TTL is 0."""
    global _grants_memo
    ttl = grants_memo_ttl_seconds()
    if ttl <= 0:
        return None
    if _grants_memo is None or _grants_memo.ttl != ttl:
        _grants_memo = _GrantsMemo(ttl, _GRANTS_MEMO_MAX_ENTRIES)
    return _grants_memo


def clear_grants_memo() -> None:
    """Drop every memoised grant set (tests, and a fresh container)."""
    global _grants_memo
    _grants_memo = None


def _resource() -> Any:
    """Lazy boto3 DynamoDB resource (no import-time AWS SDK side effect)."""
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


# ---------------------------------------------------------------------------
# Key helpers — byte-identical to permissions.infra.repositories /
# shared_utilities.system_permission_sets so the read hits the same items.
#   Permission Set:      PK=TENANT#{t}#PS#{id}         SK=METADATA
#   Principal→PS assign: PK=TENANT#{t}#{TYPE}#{id}     SK=PS_ASSIGNMENT#{psId}
# ---------------------------------------------------------------------------


def _principal_pk(tenant_id: str, principal_type: str, principal_id: str) -> str:
    return f"TENANT#{tenant_id}#{principal_type}#{principal_id}"


def _ps_pk(tenant_id: str, ps_id: str) -> str:
    return f"TENANT#{tenant_id}#PS#{ps_id}"


# ---------------------------------------------------------------------------
# Read side
# ---------------------------------------------------------------------------


def _query_assignment_ps_ids(
    table: Any, tenant_id: str, principal_type: str, principal_id: str
) -> list[str]:
    """Return the PS ids assigned to one principal (USER or TEAM).

    PK = TENANT#{t}#{TYPE}#{id}, SK begins_with ``PS_ASSIGNMENT#``. Mirrors
    ``PermissionsRepository.query_principal_assignments`` — the assignment SK
    carries the ps id after the prefix.
    """
    from boto3.dynamodb.conditions import Key

    ps_ids: list[str] = []
    prefix = "PS_ASSIGNMENT#"
    params: dict[str, Any] = {
        "KeyConditionExpression": (
            Key("PK").eq(_principal_pk(tenant_id, principal_type, principal_id))
            & Key("SK").begins_with(prefix)
        ),
        # Only the SK is needed to recover the ps id — project it to keep the
        # read small (no metadata_grants live on the assignment item).
        "ProjectionExpression": "SK",
    }
    while True:
        response = table.query(**params)
        for item in response.get("Items", []):
            sk = item.get("SK", "")
            if sk.startswith(prefix):
                ps_ids.append(sk[len(prefix) :])
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        params["ExclusiveStartKey"] = last_key
    return ps_ids


def _read_permission_set_grants(table: Any, tenant_id: str, ps_id: str) -> list[dict[str, Any]]:
    """GetItem one permission set and return its raw ``metadata_grants`` list.

    Returns ``[]`` when the set is missing, archived, or carries no grants —
    an archived/absent set contributes nothing (deny-by-default).
    """
    response = table.get_item(
        Key={"PK": _ps_pk(tenant_id, ps_id), "SK": "METADATA"},
        ProjectionExpression="metadata_grants, #s",
        ExpressionAttributeNames={"#s": "status"},
    )
    item = response.get("Item")
    if not item:
        return []
    # An archived set no longer confers authority.
    if item.get("status") not in (None, "active"):
        return []
    grants = item.get("metadata_grants") or []
    return grants if isinstance(grants, list) else []


_USERS_TABLE_ENV_VAR = "USERS_TABLE_NAME"
#: Roles that carry a system permission set (``none`` carries nothing). Kept in
#: step with ``shared_utilities.system_permission_sets.ROLE_PERMISSION_SETS``.
_ROLES_WITH_SETS = frozenset({"viewer", "editor", "admin"})


def resolve_member_role(tenant_id: str, user_id: str) -> str | None:
    """The user's role in ``tenant_id`` from their membership row, or None.

    Roles replaced Cognito groups as the baseline grant and are not a
    token claim, so per-object grant filters (metadata grants here, pipeline
    visibility downstream via the ``memberRole`` context field) read it here,
    fresh, like the grants themselves. Only an active membership counts. Any
    failure yields None: the role then adds nothing (fail-closed).
    """
    table_name = os.environ.get(_USERS_TABLE_ENV_VAR, "")
    if not table_name or not tenant_id or not user_id:
        return None
    try:
        item = (
            _resource()
            .Table(table_name)
            .get_item(
                Key={"PK": f"USER#{user_id}", "SK": f"MEMBERSHIP#TENANT#{tenant_id}"},
                ProjectionExpression="#r, #s",
                ExpressionAttributeNames={"#r": "role", "#s": "status"},
            )
            .get("Item")
        )
    except Exception as e:  # noqa: BLE001 — a role read must never break auth
        logger.error("Failed to read the member role (fail-closed)", extra={"error": str(e)})
        return None
    if not item or item.get("status") not in (None, "active"):
        return None
    role = str(item.get("role") or "")
    return role if role in _ROLES_WITH_SETS else None


def resolve_effective_grants(
    tenant_id: str,
    principal_id: str,
    teams: list[str],
    role: str | None = None,
) -> list[dict[str, Any]]:
    """Read + merge the principal's effective metadata grants (memoised ≤ 60 s).

    Resolves the principal's effective permission sets — the union of their
    USER-direct assignments and every TEAM assignment (teams come from the
    authenticated principal, sourced from the ``custom:teams`` claim) — then
    reads each set's ``metadata_grants`` and merges them deduplicated.

    A successful read is memoised in this container for the memo TTL, keyed on
    (tenant, principal, teams, role) (Errata B, revised). Returns a normalized,
    deduplicated list of grant dicts. On any read failure returns ``[]``
    (fail-closed: no grants → deny-by-default downstream) and memoises nothing;
    the caller logs and still injects the empty field so scope owners take the
    documented permissions-store fallback.
    """
    table_name = os.environ.get(_PERMISSIONS_TABLE_ENV_VAR, "")
    if not table_name:
        logger.warning("PERMISSIONS_TABLE_NAME not configured — no metadata grants resolved")
        return []

    memo = _memo()
    key = (table_name, tenant_id, principal_id, tuple(sorted({t for t in teams if t})), role)
    if memo is not None:
        cached = memo.get(key)
        if cached is not None:
            return json.loads(cached)

    try:
        table = _resource().Table(table_name)

        # Collect the principal's assignments across USER + every TEAM. A team
        # membership is a permission-set carrier exactly like a direct user
        # assignment (the subject-type-agnostic model).
        ps_ids: list[str] = list(_query_assignment_ps_ids(table, tenant_id, "USER", principal_id))
        seen_ps: set[str] = set(ps_ids)
        for team in teams:
            if not team:
                continue
            for ps_id in _query_assignment_ps_ids(table, tenant_id, "TEAM", team):
                if ps_id not in seen_ps:
                    seen_ps.add(ps_id)
                    ps_ids.append(ps_id)
        # The member's role is their baseline: its permission set is a ROLE
        # assignment (``TENANT#{t}#ROLE#{role}``), not a USER or TEAM one.
        if role:
            for ps_id in _query_assignment_ps_ids(table, tenant_id, "ROLE", role):
                if ps_id not in seen_ps:
                    seen_ps.add(ps_id)
                    ps_ids.append(ps_id)

        raw_grants: list[dict[str, Any]] = []
        for ps_id in ps_ids:
            raw_grants.extend(_read_permission_set_grants(table, tenant_id, ps_id))

        merged = _merge_and_dedupe(raw_grants)
        if memo is not None:
            # Stored serialized, so a caller mutating its copy cannot change the memo.
            memo.put(key, json.dumps(merged))
        return merged

    except ClientError as e:
        logger.error(
            "Failed to read metadata grants from permissions table (fail-closed)",
            extra={
                "tenant_id": tenant_id,
                "principal_id": principal_id,
                "error": str(e),
            },
        )
        return []
    except Exception as e:  # noqa: BLE001 — grants read must never break auth
        logger.error(
            "Unexpected error resolving metadata grants (fail-closed)",
            extra={"error": str(e)},
        )
        return []


# ---------------------------------------------------------------------------
# Merge / dedupe / serialize
# ---------------------------------------------------------------------------


def _normalize_grant(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize one raw grant dict into the canonical wire shape.

    Drops malformed grants (no actions / no namespaces). Sorts the member
    lists so dedup is order-insensitive and the serialization is deterministic
    (a stable ETag input downstream). ``scopes`` is preserved as ``None``
    (absent = all scopes) or a sorted list.
    """
    if not isinstance(raw, dict):
        return None
    actions = sorted({a for a in (raw.get("actions") or []) if isinstance(a, str)})
    namespaces = sorted({n for n in (raw.get("namespaces") or []) if isinstance(n, str)})
    if not actions or not namespaces:
        return None
    grant: dict[str, Any] = {"actions": actions, "namespaces": namespaces}
    scopes = raw.get("scopes")
    if scopes is not None:
        grant["scopes"] = sorted({s for s in scopes if isinstance(s, str)})
    return grant


def _merge_and_dedupe(raw_grants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge grants across the principal's sets, deduplicated + deterministic.

    Two grants are duplicates when their (actions, namespaces, scopes) triple is
    identical after normalization. The result is sorted so the serialized string
    is stable across invocations (a moving string would needlessly churn the
    effective-capabilities ETag).
    """
    seen: set[tuple] = set()
    merged: list[dict[str, Any]] = []
    for raw in raw_grants:
        grant = _normalize_grant(raw)
        if grant is None:
            continue
        key = (
            tuple(grant["actions"]),
            tuple(grant["namespaces"]),
            tuple(grant["scopes"]) if "scopes" in grant else None,
        )
        if key in seen:
            continue
        seen.add(key)
        merged.append(grant)
    merged.sort(
        key=lambda g: (
            g["actions"],
            g["namespaces"],
            g.get("scopes") or [],
        )
    )
    return merged


def serialize_grants(grants: list[dict[str, Any]]) -> str:
    """Serialize merged grants to the compact JSON string for the context field.

    Deterministic (sorted keys, no whitespace) so the same grant set always
    yields the same bytes — the effective-capabilities ETag derives from this
    VERBATIM string downstream.
    """
    if not grants:
        return "[]"
    return json.dumps(grants, sort_keys=True, separators=(",", ":"))


def enforce_budget(serialized: str, *, other_context_bytes: int = 0) -> str:
    """Apply the context-size budget to the serialized grants field.

    Returns the field verbatim when within budget; otherwise TRUNCATES to the
    empty string (the documented escape hatch: scope owners fall back to a
    permissions-store read when the field is empty) and logs an error.

    Two guards, both must pass:
    - the serialized grants field alone is ≤ :data:`MAX_GRANTS_FIELD_BYTES`;
    - the field PLUS the rest of the context is ≤ :data:`MAX_TOTAL_CONTEXT_BYTES`.
    """
    field_bytes = len(serialized.encode("utf-8"))
    if field_bytes > MAX_GRANTS_FIELD_BYTES:
        logger.error(
            "Serialized metadata grants exceed field budget — truncating to empty "
            "(scope owners fall back to a permissions-store read)",
            extra={
                "field_bytes": field_bytes,
                "budget_bytes": MAX_GRANTS_FIELD_BYTES,
            },
        )
        return ""
    if field_bytes + other_context_bytes > MAX_TOTAL_CONTEXT_BYTES:
        logger.error(
            "Authorizer context exceeds total budget — truncating grants to empty "
            "(scope owners fall back to a permissions-store read)",
            extra={
                "field_bytes": field_bytes,
                "other_context_bytes": other_context_bytes,
                "total_budget_bytes": MAX_TOTAL_CONTEXT_BYTES,
            },
        )
        return ""
    return serialized


def resolve_grants_context_field(
    tenant_id: str,
    principal_id: str,
    teams: list[str],
    *,
    role: str | None = None,
    other_context_bytes: int = 0,
) -> str:
    """End-to-end helper: read → merge → serialize → budget-enforce.

    Returns the value to place in the ``metadataGrants`` context field. Never
    raises — a failure yields the empty string (fail-closed + documented
    fallback).
    """
    grants = resolve_effective_grants(tenant_id, principal_id, teams, role)
    serialized = serialize_grants(grants)
    return enforce_budget(serialized, other_context_bytes=other_context_bytes)
