"""Decision-time access level for a collection, from Auth's own projection.

Collections publishes access facts
(``CollectionAccessChanged``), Auth projects them into the ``authz-projection`` table, and
this module turns the projected rows into the one attribute Cedar tests:

1. :func:`projection_reader.read_collection_path` reads the collection's row and its
   ancestors' rows (one consistent ``GetItem``, one ``BatchGetItem``).
2. :func:`collection_access.effective_access` decides the caller's level over those rows.
3. The outcome carries ``access_level`` (``none`` .. ``owner``) and ``access_fingerprint``
   (the id, version and path version of every row used). The decision-cache key includes
   both, so a revoke is visible on the next request after the new version projects.

Fail closed, like the generic resolver: a missing row, a storage error, a timeout and an
open circuit breaker all deny.

One fallback, for a collection created a moment ago: its projection row arrives about a second
after the create (12.7 s at worst). When the collection's own projection row is missing, the
reader makes ONE strongly consistent ``GetItem`` on the Collections table and runs the same
decision over that row and the ancestors' projection rows. It is the only read of the
Collections table. The outcome is marked ``uncacheable`` (the decision cache must never hold
it), a tenant with the ``TENANT_ERASED`` marker gets no fallback, and a missing or deleted
Collections row denies exactly as a missing projection row does. Each use emits the
``CollectionAccessProjectionFallback`` metric.

Team roles. The ``custom:team_roles`` claim is never emitted and the Teams store keeps a
team admin on a separate ``ADMIN#`` row, so the authorizer cannot know a caller's role in a
team. It derives roles as the REST path does and treats every team in ``custom:teams`` as
``member`` (a member of an owning team is an ``editor``; delete and share through team
ownership need ``owner`` or ``admin`` and so are not granted here).

Tenant-wide grants. They count only while the tenant setting
``collections.tenant_wide_grants_enabled`` is on (default on). The setting is read from the
tenant's config row with :class:`tenant_settings.TenantSettingsReader` (one ``GetItem``,
cached for 60 s per tenant). When that read fails the setting is taken as off, so the level
Cedar sees is never higher than the true one.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.config import Config
from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError

from collection_access import Level, effective_access
from models import Principal, PrincipalType
from permissions import permission_granted
from projection_reader import ProjectionUnavailable, read_collection_path
from resilience import CircuitBreaker, CircuitBreakerConfig, CircuitBreakerOpenError
from resource_attributes import (
    _UNIVERSAL_COLLECTION_LITERALS,
    FetchStatus,
    ResourceAttributeOutcome,
)
from tenant_settings import TenantSettingsReader

logger = Logger(child=True)

#: Route nouns that name a collection (``GET /collections/{id}``).
#: The permission a relayed tenant admin carries on an on-behalf-of call.
TENANT_ADMIN = "collections:admin"
COLLECTION_NOUNS = frozenset({"collections", "collection"})

#: Literal sub-paths under ``/collections``. They are NOT collection ids: without this the
#: authorizer would read a row keyed by ``favorites``, miss, and deny a valid route. The
#: route table's own literals must all be listed (``test_collections_literals`` derives
#: the expected set from it). ``health`` comes from the universal set, never from here.
COLLECTION_PATH_LITERALS = frozenset(
    {
        "favorites",
        "shareable-principals",
        # Reverse lookup of the collections that hold an asset or an entity (items).
        "by-item",
        # The tenant admin's list of collections nobody owns (lifecycle).
        "orphaned",
    }
)

#: Env var holding the projection table name.
TABLE_ENV = "AUTHZ_PROJECTION_TABLE_NAME"

#: Env var holding the Collections table name (read only for the fallback described above).
COLLECTIONS_TABLE_ENV = "COLLECTIONS_TABLE_NAME"

#: Metric emitted (EMF) each time a decision is made from the Collections table.
FALLBACK_METRIC = "CollectionAccessProjectionFallback"
FALLBACK_NAMESPACE = "MediaLake/Authorizer"

#: Env var holding the config table name (the Tenants service's table).
TENANTS_TABLE_ENV = "TENANTS_TABLE_NAME"

#: Same bounds as the resource-row fetch this replaces: sub-second connect and read, no SDK
#: retries (the breaker owns failure handling). A read is two calls, so the worst case is
#: about twice the read timeout, well under the Lambda timeout.
_BOTO_CONFIG = Config(
    connect_timeout=0.3,
    read_timeout=0.8,
    retries={"max_attempts": 0},
)
_BREAKER = CircuitBreaker(
    "authz-projection-read",
    CircuitBreakerConfig(failure_threshold=5, recovery_timeout_seconds=15, half_open_requests=5),
)

_dynamodb: Any = None
_settings: TenantSettingsReader | None = None


def _resource() -> Any:
    global _dynamodb  # noqa: PLW0603
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb", config=_BOTO_CONFIG)
    return _dynamodb


def _tenant_wide_allowed(tenant_id: str) -> bool:
    """``collections.tenant_wide_grants_enabled`` for the tenant; ``False`` if it cannot be read."""
    global _settings  # noqa: PLW0603
    if _settings is None:
        _settings = TenantSettingsReader(_resource(), os.environ.get(TENANTS_TABLE_ENV, ""))
    return _settings.tenant_wide_grants_enabled(tenant_id)


def is_collection_noun(resource_type: str | None) -> bool:
    """Whether the route noun is a collection."""
    return (resource_type or "").lower() in COLLECTION_NOUNS


def is_collections_admin(permissions: Any) -> bool:
    """Whether the permissions make the caller a collections tenant admin.

    The same predicate as the Collections service (``ctx.has_permission("collections:admin")``,
    which is ``shared_utilities.permissions.permission_granted``), so a role such as
    ``collections:*``, ``*:admin`` or ``*:*`` is an admin at the edge exactly when it is one in
    the service. Both go through the one grammar in ``permission_granted`` (the authorizer's
    copy is held identical to the layer's by ``test_permissions_dual_copy_in_sync``), and
    ``test_collections_admin_predicate_parity`` runs both over the same permission sets.
    """
    return permission_granted(list(permissions or []), TENANT_ADMIN)


def caller_for(principal: Principal) -> dict[str, Any]:
    """The caller in the access module's shape.

    ``team_roles`` follows the REST path's fallback: every team in ``custom:teams`` is a
    ``member``. The tenant-admin flag is :func:`is_collections_admin`, the same predicate as
    the Collections service. An on-behalf-of call that relays a tenant admin
    carries ``collections:admin`` (the IAM strategy adds it only within the service's ceiling).
    """
    actor = _pipeline_actor(principal)
    if actor.get("kind") == "service":
        # A pipeline acting as itself: no person, no team, never an admin. The access rule
        # opens collections shared with everyone to it (``SERVICE_PUBLIC_LEVEL``).
        return {
            "user_id": "",
            "tenant_id": principal.tenant_id,
            "is_tenant_admin": False,
            "team_roles": {},
            "is_service": True,
        }
    if actor.get("kind") == "team":
        # A pipeline acting as its run-as team: a member of exactly that team. The id only
        # has to be non-empty and match no user; Collections builds the same one.
        team_id = str(actor.get("team_id") or "")
        return {
            "user_id": f"team:{team_id}" if team_id else "",
            "tenant_id": principal.tenant_id,
            "is_tenant_admin": False,
            "team_roles": {team_id: "member"} if team_id else {},
        }
    return {
        "user_id": acting_user_id(principal),
        "tenant_id": principal.tenant_id,
        "is_tenant_admin": is_collections_admin(principal.permissions),
        "team_roles": {team: "member" for team in principal.teams if team},
    }


def _pipeline_actor(principal: Principal) -> dict[str, Any]:
    """The actor the IAM strategy resolved for a pipeline node's call, or ``{}``.

    Honoured only on a service principal: nothing a person's token carries can make them
    the pipeline itself.
    """
    if principal.principal_type != PrincipalType.SERVICE:
        return {}
    actor = (principal.metadata or {}).get("pipeline_actor")
    return actor if isinstance(actor, dict) else {}


def acting_user_id(principal: Principal) -> str:
    """The user whose access is decided: the caller, or the user a service acts for.

    A ``user`` principal is its own actor. A ``service`` principal carries its service id as
    ``principal_id`` (for example ``search-service``), which owns and is granted nothing, so an
    on-behalf-of call is decided for the user it names (``metadata["on_behalf_of"]["user_id"]``,
    set by the IAM strategy from the signed header). A service acting as itself has no user and
    gets an empty id, which matches no owner and no grant. Same rule as
    ``PolicyGenerator._acting_user_id``, which forwards that user downstream.
    """
    if principal.principal_type == PrincipalType.USER:
        return principal.principal_id
    on_behalf_of = (principal.metadata or {}).get("on_behalf_of") or {}
    if not isinstance(on_behalf_of, dict):
        return ""
    return str(on_behalf_of.get("user_id") or "").strip()


def _emit_fallback_metric() -> None:
    """EMF: one ``CollectionAccessProjectionFallback`` per decision made from the fallback."""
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


def _deny(status: FetchStatus, reason: str) -> ResourceAttributeOutcome:
    return ResourceAttributeOutcome(status=status, reason=reason)


def resolve_collection_access(
    principal: Principal,
    resource_id: str,
    *,
    now: datetime | None = None,
) -> ResourceAttributeOutcome:
    """The caller's access level on a collection, fail closed.

    Returns ``NO_FETCH`` for a list or create route and for a literal sub-path (nothing
    concrete to read; the route's coarse capability gates it), ``RESOLVED`` with
    ``access_level`` and ``access_fingerprint`` when the rows were read, and a ``DENY_*``
    for every failure, including a collection with no row.
    """
    if not resource_id or resource_id == "*":
        return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)
    # ``resource_id`` is everything after the noun, so a sub-resource route
    # (``{id}/items``) arrives as ``{id}/items``. The row to authorize is the collection.
    instance_id = resource_id.split("/", 1)[0]
    if not instance_id:
        return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)
    if instance_id in COLLECTION_PATH_LITERALS or instance_id in _UNIVERSAL_COLLECTION_LITERALS:
        return ResourceAttributeOutcome(status=FetchStatus.NO_FETCH)

    table_name = os.environ.get(TABLE_ENV, "")
    if not table_name:
        logger.error(
            "Projection table env var not configured — fail closed", extra={"env": TABLE_ENV}
        )
        return _deny(FetchStatus.DENY_FETCH_ERROR, f"resource-table-unconfigured:{TABLE_ENV}")

    try:
        path = _BREAKER.call(
            read_collection_path,
            _resource(),
            table_name,
            principal.tenant_id,
            instance_id,
            collections_table=os.environ.get(COLLECTIONS_TABLE_ENV) or None,
        )
    except CircuitBreakerOpenError:
        logger.warning("Projection read breaker OPEN — fail closed")
        return _deny(FetchStatus.DENY_BREAKER_OPEN, "resource-attribute-fetch-breaker-open")
    except (ReadTimeoutError, ConnectTimeoutError):
        logger.warning("Projection read timed out — fail closed")
        return _deny(FetchStatus.DENY_TIMEOUT, "resource-attribute-fetch-timeout")
    except ProjectionUnavailable as exc:
        logger.warning("Projection unavailable — fail closed", extra={"error": str(exc)})
        return _deny(FetchStatus.DENY_FETCH_ERROR, "resource-attribute-fetch-error")
    except Exception as exc:  # noqa: BLE001 - every failure mode fails closed
        logger.warning("Projection read failed — fail closed", extra={"error": str(exc)})
        return _deny(FetchStatus.DENY_FETCH_ERROR, "resource-attribute-fetch-error")

    if path is None:
        # No row for the collection or an ancestor, and none in the Collections table either.
        logger.info("Projection row missing — fail closed", extra={"resource_id": instance_id})
        return _deny(FetchStatus.DENY_NOT_FOUND, "resource-not-found")

    access = effective_access(
        caller_for(principal),
        path.rows,
        now or datetime.now(UTC),
        tenant_wide_allowed=_tenant_wide_allowed(principal.tenant_id),
    )
    if path.from_fallback:
        _emit_fallback_metric()
    return ResourceAttributeOutcome(
        status=FetchStatus.RESOLVED,
        tenant_id=principal.tenant_id,
        access_level=Level(access.level).name.lower(),
        access_fingerprint=path.fingerprint,
        access_uncacheable=path.from_fallback,
    )
