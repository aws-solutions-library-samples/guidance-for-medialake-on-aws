"""Comments subscribe-authorizer hook.

Registers the ``comments`` domain hook with the shared realtime authorizer so
the WS subscribe route can authorize ``comments:{subjectType}:{subjectId}``
channels — e.g. ``comments:asset:{assetId}``. Without a hook the shared
authorizer fails closed, so a live comment thread could never subscribe.

**Why a resource check and not just a tenant check.** A per-asset comment
channel reveals discussion activity on a specific asset; a tenant-wide check
would let any tenant member watch an asset's conversation. This hook therefore
resolves the subject and verifies the connection can read it — the same seam the
REST/comment routes use (``assets/domain/resolve_authz`` v1 = tenant-scoped
existence; plan-12 Cedar can tighten the body without changing this contract).

Subject-agnostic dispatch: one ``comments`` hook handles every subject type by
switching on the channel's scope, so onboarding ``entity`` comments later adds a
resolver branch here — no new domain hook.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger

from transport.authorizer import register_subscribe_authorizer
from transport.channels import parse_channel

logger = Logger(child=True)

_COMMENTS_DOMAIN = "comments"
#: Subject scopes with a resolver. ``entity`` joins here with the entities phase.
_ALLOWED_SCOPES = frozenset({"asset"})

_ASSET_CORE_SK = "META#CORE"

_table_cache: tuple[str, Any] | None = None


def _assets_table() -> Any | None:
    """The assets table, or ``None`` when not configured (deny)."""
    global _table_cache
    table_name = os.environ.get("ASSETS_TABLE_NAME")
    if not table_name:
        return None
    if _table_cache is not None and _table_cache[0] == table_name:
        return _table_cache[1]
    import boto3

    table = boto3.resource("dynamodb").Table(table_name)
    _table_cache = (table_name, table)
    return table


def _asset_core_key(tenant_id: str, asset_id: str) -> dict[str, str]:
    """Asset core-row key (mirrors assets keys.asset_pk + META#CORE)."""
    return {"PK": f"TENANT#{tenant_id}#ASSET#{asset_id}", "SK": _ASSET_CORE_SK}


def _can_read_asset(asset_id: str, connection_tenant: str) -> bool:
    """Tenant-scoped existence gate for an asset (v1 read seam)."""
    table = _assets_table()
    if table is None:
        logger.warning("ASSETS_TABLE_NAME not set — denying comment subscribe")
        return False
    try:
        resp = table.get_item(Key=_asset_core_key(connection_tenant, asset_id))
    except Exception:  # noqa: BLE001 — fail closed on any resolution error
        logger.exception("Failed to resolve asset for comment subscribe authorization")
        return False
    item = resp.get("Item")
    if not item:
        return False
    # Defensive tenant check: the key already scopes by tenant, but confirm the
    # stored tenant matches so a mismatched row can never authorize.
    return str(item.get("tenant_id") or "") == connection_tenant


def _authorize_comments(channel: str, connection_tenant: str, connection_user: str) -> bool:
    """Authorize a per-subject comment channel for a reader of that subject."""
    if not connection_tenant or not connection_user:
        return False
    parsed = parse_channel(channel)
    if parsed is None or parsed.domain != _COMMENTS_DOMAIN:
        return False
    if parsed.scope not in _ALLOWED_SCOPES:
        return False
    if parsed.scope == "asset":
        return _can_read_asset(parsed.id, connection_tenant)
    return False  # unreachable given _ALLOWED_SCOPES; fail closed


def register() -> None:
    """Register the comments subscribe-authorizer hook (idempotent)."""
    register_subscribe_authorizer(_COMMENTS_DOMAIN, _authorize_comments)
