"""Effective-grants resolution seam for scope owners.

The unified authorizer resolves a principal's effective ``metadata_grants`` and
injects them into the request context as one verbatim JSON string
(``ctx.metadata_grants_json``) so every scope owner runs the shared matcher
(:mod:`shared_utilities.metadata_grants`) locally with **zero** permissions-service
round-trips on the hot path (Tech Plan decision 3).

That injected field is capped at a 4 KB budget in the authorizer
(:mod:`grants_resolver.enforce_budget`). On overflow the field is TRUNCATED to
the empty string — the documented escape hatch. This module
implements the **scope-owner side** of that escape hatch: an injectable seam
that returns the caller's effective grants, falling back to a **direct
permissions-table read** when the injected field is empty.

Disambiguation of the empty field
----------------------------------
An empty ``metadata_grants_json`` is genuinely ambiguous:

* the principal legitimately has **no** grants (deny-by-default), or
* the authorizer's budget guard TRUNCATED a non-empty set.

We cannot tell these apart from the string alone, so the fallback ALWAYS runs a
direct read when the field is empty. A no-grants principal reads back ``[]`` (a
cheap query returning nothing) and stays denied; a truncated principal recovers
its real grants. This is fail-**closed** either way — the read can only ADD
grants the authorizer already resolved from the same table, never invent them.

Key shapes mirror the authorizer's ``grants_resolver`` byte-for-byte so the
fallback hits the same items:

    Permission Set:      PK=TENANT#{t}#PS#{id}     SK=METADATA
    Principal→PS assign: PK=TENANT#{t}#{TYPE}#{id} SK=PS_ASSIGNMENT#{psId}

The fallback lives here — in the shared layer — because per-domain Lambda layers
package each domain's ``domain``/``infra`` as bare top-level packages, so the
Asset/Entity write paths cannot import the permissions domain repository. They
import THIS module (the sibling of :mod:`shared_utilities.metadata_grants`).
"""

from __future__ import annotations

import logging
import os
from typing import Any, Protocol

from shared_utilities.metadata_grants import MetadataGrant

logger = logging.getLogger(__name__)

#: Env var naming the permissions table for the scope-owner fallback read.
#: Same name the authorizer's ``grants_resolver`` uses so one CDK grant + env
#: wiring serves both.
PERMISSIONS_TABLE_ENV_VAR = "PERMISSIONS_TABLE_NAME"

_PS_ASSIGNMENT_PREFIX = "PS_ASSIGNMENT#"


class GrantsFallbackReader(Protocol):
    """Reads a principal's effective grants directly from the permissions store.

    The injectable seam behind :func:`resolve_effective_grants`. The default
    implementation (:class:`PermissionsTableGrantsReader`) reads DynamoDB; tests
    inject a fake to exercise the truncation-fallback path without AWS.
    """

    def read(
        self, tenant_id: str, principal_id: str, teams: list[str], role: str | None = None
    ) -> list[MetadataGrant]:
        """Return the principal's effective grants (may be empty)."""
        ...


class PermissionsTableGrantsReader:
    """Default fallback reader: a direct scoped read of the permissions table.

    Mirrors the authorizer's ``grants_resolver`` key shapes and merge so the
    fallback recovers exactly the grant set the authorizer would have injected
    had the budget not truncated it. Never raises — a read failure yields ``[]``
    (fail-closed: no grants → deny-by-default).
    """

    def __init__(self, table_name: str | None = None, *, table: Any = None) -> None:
        self._table_name = table_name or os.environ.get(PERMISSIONS_TABLE_ENV_VAR, "")
        self._table = table

    def _resolve_table(self) -> Any:
        if self._table is None:
            import boto3

            self._table = boto3.resource("dynamodb").Table(self._table_name)
        return self._table

    @staticmethod
    def _principal_pk(tenant_id: str, principal_type: str, principal_id: str) -> str:
        return f"TENANT#{tenant_id}#{principal_type}#{principal_id}"

    @staticmethod
    def _ps_pk(tenant_id: str, ps_id: str) -> str:
        return f"TENANT#{tenant_id}#PS#{ps_id}"

    def _query_assignment_ps_ids(
        self, table: Any, tenant_id: str, principal_type: str, principal_id: str
    ) -> list[str]:
        from boto3.dynamodb.conditions import Key

        ps_ids: list[str] = []
        params: dict[str, Any] = {
            "KeyConditionExpression": (
                Key("PK").eq(self._principal_pk(tenant_id, principal_type, principal_id))
                & Key("SK").begins_with(_PS_ASSIGNMENT_PREFIX)
            ),
            "ProjectionExpression": "SK",
        }
        while True:
            response = table.query(**params)
            for item in response.get("Items", []):
                sk = item.get("SK", "")
                if sk.startswith(_PS_ASSIGNMENT_PREFIX):
                    ps_ids.append(sk[len(_PS_ASSIGNMENT_PREFIX) :])
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            params["ExclusiveStartKey"] = last_key
        return ps_ids

    def _read_permission_set_grants(
        self, table: Any, tenant_id: str, ps_id: str
    ) -> list[dict[str, Any]]:
        response = table.get_item(
            Key={"PK": self._ps_pk(tenant_id, ps_id), "SK": "METADATA"},
            ProjectionExpression="metadata_grants, #s",
            ExpressionAttributeNames={"#s": "status"},
        )
        item = response.get("Item")
        if not item:
            return []
        if item.get("status") not in (None, "active"):
            return []
        grants = item.get("metadata_grants") or []
        return grants if isinstance(grants, list) else []

    def read(
        self, tenant_id: str, principal_id: str, teams: list[str], role: str | None = None
    ) -> list[MetadataGrant]:
        if not self._table_name or not principal_id:
            return []
        try:
            table = self._resolve_table()
            ps_ids: list[str] = list(
                self._query_assignment_ps_ids(table, tenant_id, "USER", principal_id)
            )
            seen: set[str] = set(ps_ids)
            for team in teams or []:
                if not team:
                    continue
                for ps_id in self._query_assignment_ps_ids(table, tenant_id, "TEAM", team):
                    if ps_id not in seen:
                        seen.add(ps_id)
                        ps_ids.append(ps_id)
            # The member's role is their baseline: a ROLE assignment, not USER/TEAM.
            if role:
                for ps_id in self._query_assignment_ps_ids(table, tenant_id, "ROLE", role):
                    if ps_id not in seen:
                        seen.add(ps_id)
                        ps_ids.append(ps_id)

            raw: list[dict[str, Any]] = []
            for ps_id in ps_ids:
                raw.extend(self._read_permission_set_grants(table, tenant_id, ps_id))
            return _parse_grants(raw)
        except Exception:
            logger.warning(
                "metadata-grants fallback read failed; treating as no grants (fail-closed)",
                exc_info=True,
            )
            return []


def _parse_grants(raw: list[Any]) -> list[MetadataGrant]:
    """Parse raw grant dicts into ``MetadataGrant`` models, dropping malformed."""
    grants: list[MetadataGrant] = []
    for entry in raw or []:
        if isinstance(entry, MetadataGrant):
            grants.append(entry)
        elif isinstance(entry, dict):
            try:
                grants.append(MetadataGrant.model_validate(entry))
            except Exception:
                continue
    return grants


def resolve_effective_grants(
    ctx: Any,
    *,
    fallback_reader: GrantsFallbackReader | None = None,
) -> list[MetadataGrant]:
    """Return the caller's effective metadata grants for the current request.

    The single entry point every scope owner uses before running the shared
    matcher:

    1. When ``ctx.metadata_grants_json`` is **non-empty**, the authorizer
       injected the full set — parse and return it (:attr:`RequestContext.metadata_grants`),
       no permissions-store call.
    2. When it is **empty** (absent, or budget-truncated to ``""``), take the
       documented escape hatch: a direct permissions-table read via
       *fallback_reader* (default :class:`PermissionsTableGrantsReader`).

    Deny-by-default is preserved throughout: a genuinely grant-less principal
    reads back ``[]`` and the matcher allows nothing.

    Args:
        ctx: The request context (must expose ``metadata_grants_json``,
            ``metadata_grants``, ``tenant_id``, ``principal_id``/``user_id``,
            ``teams``).
        fallback_reader: Injectable reader for the truncation escape hatch.
    """
    if (ctx.metadata_grants_json or "").strip():
        # Authorizer injected the field verbatim — trust it (parsed + cached on ctx).
        return list(ctx.metadata_grants)

    reader = fallback_reader or PermissionsTableGrantsReader()
    principal_id = getattr(ctx, "principal_id", "") or getattr(ctx, "user_id", "")
    teams = list(getattr(ctx, "teams", []) or [])
    role = getattr(ctx, "member_role", "") or None
    return reader.read(ctx.tenant_id, principal_id, teams, role=role)
