"""Collections subscribe-authorizer hook.

Registers the ``collections`` domain hook with the shared realtime authorizer so
the WS ``$default`` subscribe route can authorize
``collections:collection:{collectionId}`` channels. Without a hook the shared
authorizer fails closed, so a live collection view could never subscribe.

**Why a resource check and not just a tenant check.** The membership/rule
updates carried on this channel reveal that activity is happening on a specific
collection. Collections are not tenant-public, so a tenant-wide check would let
any tenant member watch a collection they cannot read.

**Where the decision comes from.** Not from the Collections table. Collections
publishes its access facts and Auth projects them into the ``authz-projection``
table. This hook reads that table (the collection's row and its ancestors' rows)
and applies the same pure rule the API authorizer applies,
``shared_utilities.collection_access.effective_access``. A connection may subscribe
when its level is ``viewer`` or above. When an event later lowers a subscriber below
that, ``ws.access_revocation`` removes the subscription.

**Team context.** The connection carries the user's team ids from the verified
``custom:teams`` claim (the ``$connect`` authorizer puts them in the context), so
team ownership and team shares count. Roles are not known: the ``custom:team_roles``
claim is never emitted and the Teams store keeps team admins on separate rows, so
every team is treated as ``member``, as the REST path does. The tenant-admin flag is
not in the connection context either, so a tenant admin who is not otherwise granted
access cannot subscribe.

**A collection created a moment ago.** Its projection row arrives about a second after the
create. When the collection's own row is missing the reader (``shared_utilities.authz_projection_reader``,
the same code the API authorizer bundles) makes one strongly consistent ``GetItem`` on the
Collections table, maps the row, and the same decision runs over it and the ancestors' rows.
A tenant with the ``TENANT_ERASED`` marker gets no fallback; a missing or deleted Collections
row denies. Each use emits ``CollectionAccessProjectionFallback``.

Fail closed: an unconfigured table, a missing row (or ancestor row), a storage error
and an unreadable path all deny. A tenant-wide grant counts only while the tenant setting
``collections.tenant_wide_grants_enabled`` is on (default on; off if it cannot be read).
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from shared_utilities.authz_projection_reader import ProjectionUnavailable, read_collection_path
from shared_utilities.collection_access import can_read, effective_access
from shared_utilities.tenant_settings import TenantSettingsReader

from transport.authorizer import register_ancestor_resolver, register_subscribe_authorizer
from transport.channels import parse_channel

logger = Logger(child=True)

_COLLECTIONS_DOMAIN = "collections"
#: Only the per-collection scope needs a hook; ``tenant`` is handled generically
#: by the shared authorizer.
_ALLOWED_SCOPES = frozenset({"collection"})

#: Env var holding the projection table name.
TABLE_ENV = "AUTHZ_PROJECTION_TABLE_NAME"

#: Env var holding the config table name (the Tenants service's table).
TENANTS_TABLE_ENV = "TENANTS_TABLE_NAME"

#: Env var holding the Collections table name (read only for the fallback described above).
COLLECTIONS_TABLE_ENV = "COLLECTIONS_TABLE_NAME"

#: Metric emitted (EMF) each time a subscribe is decided from the Collections table. Same
#: name and namespace as the API authorizer's, so one alarm covers both.
FALLBACK_METRIC = "CollectionAccessProjectionFallback"
FALLBACK_NAMESPACE = "MediaLake/Authorizer"


def _emit_fallback_metric() -> None:
    print(  # noqa: T201 - the EMF line is read from stdout by CloudWatch
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": FALLBACK_NAMESPACE,
                            "Dimensions": [[]],
                            "Metrics": [{"Name": FALLBACK_METRIC, "Unit": "Count"}],
                        }
                    ],
                },
                FALLBACK_METRIC: 1,
            }
        )
    )


_settings: TenantSettingsReader | None = None


def tenant_wide_allowed(tenant_id: str) -> bool:
    """``collections.tenant_wide_grants_enabled`` for the tenant, as the API authorizer reads it.

    Same source, default and cache (60 s). ``False`` when the read fails, so the level here
    is never higher than the true one.
    """
    global _settings  # noqa: PLW0603
    table_name = os.environ.get(TENANTS_TABLE_ENV, "")
    if not table_name:
        logger.warning(f"{TENANTS_TABLE_ENV} not set — tenant-wide grants do not count")
        return False
    if _settings is None:
        _settings = TenantSettingsReader(_dynamodb(), table_name)
    return _settings.tenant_wide_grants_enabled(tenant_id)


#: Cached boto3 resource: building one parses service models, and this runs on every
#: subscribe. Bounded timeouts, so a slow table denies instead of stalling the socket.
_resource_cache: Any = None


def _dynamodb() -> Any:
    global _resource_cache  # noqa: PLW0603
    if _resource_cache is None:
        import boto3
        from botocore.config import Config

        _resource_cache = boto3.resource(
            "dynamodb",
            config=Config(
                connect_timeout=1, read_timeout=2, retries={"max_attempts": 2, "mode": "standard"}
            ),
        )
    return _resource_cache


def caller_for(
    connection_tenant: str, connection_user: str, connection_teams: frozenset[str]
) -> dict[str, Any]:
    """The connection's user in the access module's shape. Every team is a ``member``."""
    return {
        "user_id": connection_user,
        "tenant_id": connection_tenant,
        "is_tenant_admin": False,
        "team_roles": {team: "member" for team in connection_teams if team},
    }


def _authorize_collections(
    channel: str,
    connection_tenant: str,
    connection_user: str,
    *,
    connection_teams: frozenset[str] = frozenset(),
) -> bool:
    """Authorize a per-collection channel for a reader of that collection."""
    if not connection_tenant or not connection_user:
        return False
    parsed = parse_channel(channel)
    if parsed is None or parsed.domain != _COLLECTIONS_DOMAIN:
        return False
    if parsed.scope not in _ALLOWED_SCOPES:
        return False

    table_name = os.environ.get(TABLE_ENV)
    if not table_name:
        logger.warning(f"{TABLE_ENV} not set — denying subscribe")
        return False

    try:
        path = read_collection_path(
            _dynamodb(),
            table_name,
            connection_tenant,
            parsed.id,
            collections_table=os.environ.get(COLLECTIONS_TABLE_ENV) or None,
        )
    except ProjectionUnavailable:
        logger.exception("Failed to read the access projection for subscribe authorization")
        return False
    except Exception:  # noqa: BLE001 - fail closed on any resolution error
        logger.exception("Failed to resolve collection for subscribe authorization")
        return False
    if path is None:
        # No row for the collection or an ancestor, and none in the Collections table either.
        return False
    if path.from_fallback:
        _emit_fallback_metric()

    access = effective_access(
        caller_for(connection_tenant, connection_user, frozenset(connection_teams)),
        path.rows,
        datetime.now(UTC),
        tenant_wide_allowed=tenant_wide_allowed(connection_tenant),
    )
    return can_read(access)


def collection_ancestors(channel: str, tenant_id: str) -> list[str]:
    """The ids above a collection channel's collection (root first), from the projection.

    Recorded with the subscription so a change on an ancestor re-checks it
    (``ws.access_revocation``). Raises when the path cannot be read: the subscribe check
    just read it, so a failure here is a storage fault, and a subscription that cannot be
    tracked is refused rather than left unrevocable.
    """
    parsed = parse_channel(channel)
    # Only a collection channel has ancestors. The tenant channel ``collections:tenant:{tenant}``
    # is authorized by the generic rule and its id is not a collection id.
    if (
        parsed is None
        or parsed.domain != _COLLECTIONS_DOMAIN
        or parsed.scope not in _ALLOWED_SCOPES
    ):
        return []
    table_name = os.environ.get(TABLE_ENV)
    if not table_name:
        raise ProjectionUnavailable(f"{TABLE_ENV} not set")
    path = read_collection_path(
        _dynamodb(),
        table_name,
        tenant_id,
        parsed.id,
        collections_table=os.environ.get(COLLECTIONS_TABLE_ENV) or None,
    )
    if path is None:
        raise ProjectionUnavailable("collection row is gone")
    # ``versions`` is the collection first, then its ancestors nearest first.
    return [rid for rid, _version, _pv in reversed(path.versions[1:])]


def register() -> None:
    """Register the collections subscribe-authorizer hook (idempotent)."""
    register_subscribe_authorizer(_COLLECTIONS_DOMAIN, _authorize_collections)
    register_ancestor_resolver(_COLLECTIONS_DOMAIN, collection_ancestors)
