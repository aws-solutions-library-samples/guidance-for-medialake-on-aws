"""Collections subscribe-authorizer hook.

Registers the ``collections`` domain hook with the shared realtime authorizer so
the WS ``$default`` subscribe route can authorize
``collections:collection:{collectionId}`` channels. Without a hook the shared
authorizer fails closed, so a live collection view could never subscribe.

**Why a resource check and not just a tenant check.** The membership/rule
updates carried on this channel reveal that activity is happening on a specific
collection. Collections are not tenant-public — access is owner, owning-team
role, or an explicit share — so a tenant-wide check would let any tenant member
watch a collection they cannot read. This hook therefore resolves the collection
core row and applies the same read rule the API applies.

The read rule is evaluated against the authoritative core row: ``owner_id`` XOR
``owner_team_id`` plus the additive ``shared_with_users`` / ``shared_with_teams``
maps — the same attributes the custom authorizer resolves for Cedar.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger

from transport.authorizer import register_subscribe_authorizer
from transport.channels import parse_channel

logger = Logger(child=True)

_COLLECTIONS_DOMAIN = "collections"
#: Only the per-collection scope needs a hook; ``tenant`` is handled generically
#: by the shared authorizer.
_ALLOWED_SCOPES = frozenset({"collection"})

#: The collections core row, as frozen by the custom authorizer.
_CORE_SK = "META#CORE"

#: Only an active collection is readable (mirrors the API read path, which hides
#: soft-deleted collections).
_ACTIVE_STATUS = "active"


#: Cached table handle. The subscribe authorizer runs on every WebSocket
#: subscribe, and building a boto3 resource is not cheap — it parses service
#: models on first construction. Cached on the module so warm invocations reuse
#: it. Keyed by table name so a changed environment (only realistic in tests)
#: rebuilds rather than silently serving the old table.
_table_cache: tuple[str, Any] | None = None


def _table() -> Any | None:
    """The collections table, or ``None`` when this domain is not configured."""
    global _table_cache

    table_name = os.environ.get("COLLECTIONS_TABLE_NAME")
    if not table_name:
        return None

    if _table_cache is not None and _table_cache[0] == table_name:
        return _table_cache[1]

    import boto3

    table = boto3.resource("dynamodb").Table(table_name)
    _table_cache = (table_name, table)
    return table


def _collection_core_key(tenant_id: str, collection_id: str) -> dict[str, str]:
    """The collection core-row key.

    Mirrors the layout frozen by the custom authorizer
    (``auth/custom_authorizer/resource_attributes.py``) and the collections
    repository. Kept as one function rather than inline string building so a
    key-layout change has a single place to break loudly.
    """
    return {
        "PK": f"TENANT#{tenant_id}#COLLECTION#{collection_id}",
        "SK": _CORE_SK,
    }


def _grant_is_active(grant: Any) -> bool:
    """Whether a share grant is still in force.

    An expired grant must confer nothing — otherwise a time-boxed share would
    keep a live channel open forever. The timestamp is **parsed** rather than
    string-compared: lexicographically, garbage like ``"not-a-date"`` sorts after
    any real timestamp (``'n' > '2'``) and would fail *open*. Unparseable values
    are therefore treated as expired.
    """
    if not isinstance(grant, dict):
        return False
    expires_at = grant.get("expires_at")
    if not expires_at:
        return True
    try:
        parsed = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed > datetime.now(UTC)


def _can_read(item: dict[str, Any], connection_tenant: str, connection_user: str) -> bool:
    """Apply the collection read rule to a core-row item."""
    if str(item.get("tenant_id") or "") != connection_tenant:
        # Tenant mismatch is a hard deny, never a prefix/string coincidence.
        return False
    # A soft-deleted collection is invisible to the API read path, so it must not
    # be subscribable either — otherwise deleting a collection would leave its
    # live channel open.
    if str(item.get("status") or _ACTIVE_STATUS) != _ACTIVE_STATUS:
        return False
    if str(item.get("owner_id") or "") == connection_user:
        return True
    # A non-expired user share of any permission level confers read.
    #
    # Team-derived access (owning team or a team share) cannot be resolved from
    # the connection alone — the WS connection carries no team claims — so it
    # fails closed here. Those clients fall back to polling until the connection
    # context carries team membership.
    shared_users = item.get("shared_with_users") or {}
    if not isinstance(shared_users, dict):
        return False
    grant = shared_users.get(connection_user)
    return grant is not None and _grant_is_active(grant)


def _authorize_collections(channel: str, connection_tenant: str, connection_user: str) -> bool:
    """Authorize a per-collection channel for a reader of that collection."""
    if not connection_tenant or not connection_user:
        return False
    parsed = parse_channel(channel)
    if parsed is None or parsed.domain != _COLLECTIONS_DOMAIN:
        return False
    if parsed.scope not in _ALLOWED_SCOPES:
        return False

    table = _table()
    if table is None:
        logger.warning("COLLECTIONS_TABLE_NAME not set — denying subscribe")
        return False

    try:
        response = table.get_item(Key=_collection_core_key(connection_tenant, parsed.id))
    except Exception:  # noqa: BLE001 - fail closed on any resolution error
        logger.exception("Failed to resolve collection for subscribe authorization")
        return False

    item = response.get("Item")
    if not item:
        return False
    return _can_read(item, connection_tenant, connection_user)


def register() -> None:
    """Register the collections subscribe-authorizer hook (idempotent)."""
    register_subscribe_authorizer(_COLLECTIONS_DOMAIN, _authorize_collections)
