"""Drop collection subscriptions when access falls below ``viewer``.

EventBridge (``CollectionAccessChanged``) → SQS → this worker. For each event it looks at
the connections subscribed to ``collections:collection:{id}`` and removes the subscription
of every connection whose user can no longer read the collection, so a revoked user stops
receiving messages without having to reconnect.

How a connection is re-evaluated, with the same rule the subscribe check used
(``shared_utilities.collection_access.effective_access``):

* The collection's own facts come from the **event**, not from the projection. The
  projection consumer handles the same event on its own queue, so reading the row here
  could still return the version before the change. Its ancestors' rows come from the
  projection (``read_ancestors``).
* An event older than the row the projection already holds is ignored: it would be
  evaluating facts that were already replaced.
* The user and teams come from the connection's metadata row (``custom:teams`` at
  ``$connect``, as at subscribe). Every team is a ``member``; a tenant admin is not
  recognised, as at subscribe.

Scope. The channel of the collection the event is about, and the channels of its
DESCENDANTS. A subscription records the ids above its collection when it is made (the
``ancestors`` attribute of its connection-side row, and one ``DESC#{tenant}#{ancestor}``
index row per ancestor), so a grant, owner or status change on an ancestor re-checks the
subscriptions below it: each is evaluated against its own projected path with this
collection's row replaced by the event's, and dropped when the user can no longer read
(or when its own or an ancestor's row is missing). At most ``MAX_DESCENDANT_SUBSCRIPTIONS``
are re-checked per event; the rest are counted in ``DescendantRecheckTruncated``. A direct
subscriber who stays has its ancestor list refreshed from the event's path, which is how a
move re-parents a subscription in the index.

What triggers a re-check. Only a ``CollectionAccessChanged`` event: subscriptions are
re-checked **at subscribe time and on access events**, not on a timer. A grant whose
``expiresAt`` passes emits no event, so such a subscription lasts until the next access event
on its collection or an ancestor, a re-subscribe, or the connection's TTL (24 h). Team
removal and tenant-admin loss are seen at ``$connect``. The message payloads are shaped for
the subscriber's level independently of this worker.

Failure handling, per record (partial batch response), like the projection consumer: a
malformed event, a missing ancestor row (the projection may not have it yet) and a storage
error are reported as failed, redelivered, and land in the dead-letter queue, where the
alarm makes them visible. Dropping a subscription is idempotent, so a replay is harmless.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from shared_utilities.authz_projection_reader import (
    ProjectionUnavailable,
    read_ancestors,
    read_collection_path,
    resource_key,
)
from shared_utilities.collection_access import can_read, effective_access

from transport.registry import ChannelRegistry
from ws.connections import ConnectionRepository

logger = Logger()
tracer = Tracer()
metrics = Metrics()

PROJECTION_TABLE_ENV = "AUTHZ_PROJECTION_TABLE_NAME"
COLLECTION_ACCESS_CHANGED = "CollectionAccessChanged"
EVENT_SOURCE = "media-lake.collections"

#: Descendant subscriptions re-checked per event. Beyond it the rest wait for their next
#: subscribe or access event (a metric says so). Bounds one record's work.
MAX_DESCENDANT_SUBSCRIPTIONS = 5000


def _tenant_wide_allowed(tenant_id: str) -> bool:
    """The tenant setting, read as the subscribe check reads it (``authz.collections``)."""
    from authz.collections import tenant_wide_allowed

    return tenant_wide_allowed(tenant_id)


_STATUSES = frozenset({"active", "deleted", "purged"})


class MalformedEvent(ValueError):  # noqa: N818 - reads as a fact about the event
    """The event can never be evaluated, however often it is retried."""


def collection_channel(collection_id: str) -> str:
    """The per-collection channel (``collections:collection:{id}``)."""
    return f"collections:collection:{collection_id}"


def _text(detail: dict[str, Any], field: str) -> str:
    value = detail.get(field)
    if not isinstance(value, str) or not value:
        raise MalformedEvent(f"{field} must be a non-empty string")
    return value


def _grant_map(raw: Any) -> dict[str, dict[str, Any]]:
    return {k: v for k, v in raw.items() if isinstance(k, str)} if isinstance(raw, dict) else {}


def row_from_event(detail: dict[str, Any]) -> dict[str, Any]:
    """The collection's access row, in the access module's shape, from the event detail.

    The event already uses ``expiresAt`` and the nested ``owner``. Its tenant-wide grant is
    keyed by grantee like the other sets; it is flattened here, and ignored anyway while
    tenant-wide grants do not count.
    """
    tenant_id = _text(detail, "tenant_id")
    collection_id = _text(detail, "collection_id")
    status = detail.get("status")
    if status not in _STATUSES:
        raise MalformedEvent("status must be active, deleted or purged")
    owner = detail.get("owner")
    if not isinstance(owner, dict):
        owner = {}
    grants = detail.get("grants")
    if not isinstance(grants, dict):
        grants = {}
    tenant_grants = _grant_map(grants.get("tenant"))
    path = detail.get("path")
    if not isinstance(path, list):
        raise MalformedEvent("path must be a list")
    return {
        "id": collection_id,
        "tenant_id": tenant_id,
        "status": status,
        "owner": {"kind": owner.get("kind"), "id": owner.get("id") or ""},
        "parent_id": detail.get("parent_id") or None,
        "inherit": detail.get("inherit") is True,
        "path_rewrite_blocked": detail.get("pathRewriteBlocked") is True,
        "grants": {
            "users": _grant_map(grants.get("users")),
            "teams": _grant_map(grants.get("teams")),
            "tenant": tenant_grants.get(tenant_id, {}),
        },
    }


def _versions(detail: dict[str, Any]) -> tuple[int, int]:
    version, path_version = detail.get("version"), detail.get("pathVersion", 0)
    for value in (version, path_version):
        if isinstance(value, bool) or not isinstance(value, int):
            raise MalformedEvent("version and pathVersion must be integers")
    return version, path_version


def _projection_is_newer(dynamodb: Any, table_name: str, detail: dict[str, Any]) -> bool:
    """True when the projection already holds a newer row than the event (a stale event)."""
    held = (
        dynamodb.Table(table_name)
        .get_item(
            Key={
                "PK": resource_key(detail["tenant_id"], detail["collection_id"]),
                "SK": "ROW",
            },
            ConsistentRead=True,
        )
        .get("Item")
    )
    if not held:
        return False
    return (int(held.get("version", 0)), int(held.get("path_version", 0))) > _versions(detail)


def _teams(connection: dict[str, Any]) -> dict[str, str]:
    raw = connection.get("teams")
    if not isinstance(raw, str):
        return {}
    return {t.strip(): "member" for t in raw.split(",") if t.strip()}


def drop_unreadable_subscriptions(
    detail: dict[str, Any],
    *,
    dynamodb: Any,
    projection_table: str,
    connections: ConnectionRepository,
    registry: ChannelRegistry,
    now: datetime,
    tenant_wide_allowed: Callable[[str], bool] = _tenant_wide_allowed,
) -> tuple[int, int]:
    """Remove the subscriptions on the event's channel that can no longer read.

    Returns ``(checked, dropped)``. Raises :class:`MalformedEvent`,
    :class:`~shared_utilities.authz_projection_reader.ProjectionUnavailable` (including a
    missing ancestor row) or a storage error; the caller fails the record.
    """
    head = row_from_event(detail)
    tenant_id, collection_id = head["tenant_id"], head["id"]
    _versions(detail)
    channel = collection_channel(collection_id)

    connection_ids = registry.list_channel_connections(tenant_id, channel)
    descendants, truncated = registry.list_descendant_subscriptions(
        tenant_id, collection_id, limit=MAX_DESCENDANT_SUBSCRIPTIONS
    )
    if not connection_ids and not descendants:
        return 0, 0
    if _projection_is_newer(dynamodb, projection_table, detail):
        logger.info("Stale access event ignored", extra={"collection_id": collection_id})
        return 0, 0

    rows = [head]
    if head["status"] != "purged":
        ancestors = read_ancestors(dynamodb, projection_table, tenant_id, detail["path"])
        if ancestors is None:
            # An ancestor's row is not projected yet. Not evaluable now; retry.
            raise ProjectionUnavailable("an ancestor row is not projected yet")
        rows += ancestors.rows

    # The same setting the subscribe check used, so a tenant-wide grant that let a user
    # subscribe also keeps them subscribed. Off (or unreadable) means it does not count.
    wide = tenant_wide_allowed(tenant_id)

    def readable_on(connection_id: str, access_rows: list[dict[str, Any]]) -> bool:
        connection = connections.get_connection(connection_id)
        if not connection or connection.get("tenant_id") != tenant_id:
            return False
        caller = {
            "user_id": connection.get("user_id") or "",
            "tenant_id": tenant_id,
            "is_tenant_admin": False,
            "team_roles": _teams(connection),
        }
        return head["status"] != "purged" and can_read(
            effective_access(caller, access_rows, now, tenant_wide_allowed=wide)
        )

    dropped = 0
    for connection_id in connection_ids:
        if readable_on(connection_id, rows):
            # The collection may have moved: keep the ancestor index in step with its path.
            registry.set_ancestors(tenant_id, channel, connection_id, detail["path"])
        else:
            registry.unsubscribe(tenant_id, channel, connection_id)
            dropped += 1

    # Subscriptions on DESCENDANTS. A change here changes what they inherit, but no event is
    # emitted for them, so each is re-evaluated against its own path with this collection's
    # row replaced by the event's (the projection may not have caught up).
    checked_descendants, dropped_descendants = _recheck_descendants(
        descendants,
        head=head,
        tenant_id=tenant_id,
        dynamodb=dynamodb,
        projection_table=projection_table,
        registry=registry,
        readable_on=readable_on,
    )
    if truncated:
        logger.warning(
            "Descendant subscriptions truncated; the rest are re-checked at their next subscribe",
            extra={"collection_id": collection_id, "limit": MAX_DESCENDANT_SUBSCRIPTIONS},
        )
        metrics.add_metric(name="DescendantRecheckTruncated", unit=MetricUnit.Count, value=1)
    if dropped_descendants:
        metrics.add_metric(
            name="DescendantSubscriptionsDropped", unit=MetricUnit.Count, value=dropped_descendants
        )
    return len(connection_ids) + checked_descendants, dropped + dropped_descendants


def _recheck_descendants(
    descendants: list[tuple[str, str]],
    *,
    head: dict[str, Any],
    tenant_id: str,
    dynamodb: Any,
    projection_table: str,
    registry: ChannelRegistry,
    readable_on: Callable[[str, list[dict[str, Any]]], bool],
) -> tuple[int, int]:
    """Drop the descendant subscriptions whose user can no longer read. ``(checked, dropped)``."""
    checked = dropped = 0
    paths: dict[str, list[dict[str, Any]] | None] = {}
    for connection_id, channel in descendants:
        parsed = channel.split(":", 2)
        descendant_id = parsed[2] if len(parsed) == 3 else ""
        if descendant_id not in paths:
            found = read_collection_path(dynamodb, projection_table, tenant_id, descendant_id)
            if found is None:
                paths[descendant_id] = None
            else:
                # Own row first, then ancestors nearest first; swap in the event's row.
                paths[descendant_id] = [
                    head if row.get("id") == head["id"] else row for row in found.rows
                ]
        access_rows = paths[descendant_id]
        checked += 1
        # No row for the descendant or one of its ancestors: the subscribe check would deny.
        if access_rows is None or not readable_on(connection_id, access_rows):
            registry.unsubscribe(tenant_id, channel, connection_id)
            dropped += 1
    return checked, dropped


_dynamodb: Any = None
_connections: ConnectionRepository | None = None
_registry: ChannelRegistry | None = None


def _deps() -> tuple[Any, ConnectionRepository, ChannelRegistry]:
    global _dynamodb, _connections, _registry  # noqa: PLW0603
    if _dynamodb is None:
        import boto3

        _dynamodb = boto3.resource("dynamodb")
    if _connections is None:
        _connections = ConnectionRepository()
    if _registry is None:
        _registry = ChannelRegistry()
    return _dynamodb, _connections, _registry


def _detail_of(body: str) -> dict[str, Any]:
    envelope = json.loads(body or "")
    if not isinstance(envelope, dict):
        raise MalformedEvent("message body must be a JSON object")
    if envelope.get("detail-type") != COLLECTION_ACCESS_CHANGED or (
        envelope.get("source") != EVENT_SOURCE
    ):
        raise MalformedEvent("not a CollectionAccessChanged event from Collections")
    detail = envelope.get("detail")
    if not isinstance(detail, dict):
        raise MalformedEvent("detail must be an object")
    return detail


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            detail = _detail_of(record.get("body") or "")
            dynamodb, connections, registry = _deps()
            checked, dropped = drop_unreadable_subscriptions(
                detail,
                dynamodb=dynamodb,
                projection_table=os.environ[PROJECTION_TABLE_ENV],
                connections=connections,
                registry=registry,
                now=datetime.now(UTC),
            )
        except ValueError as exc:  # includes MalformedEvent and bad JSON
            logger.error(
                "Malformed access event; leaving it for the dead-letter queue",
                extra={"message_id": message_id, "reason": str(exc)},
            )
            metrics.add_metric(name="AccessRevocationMalformed", unit=MetricUnit.Count, value=1)
            failures.append({"itemIdentifier": message_id})
            continue
        except Exception:
            logger.exception("Access revocation failed", extra={"message_id": message_id})
            metrics.add_metric(name="AccessRevocationFailed", unit=MetricUnit.Count, value=1)
            failures.append({"itemIdentifier": message_id})
            continue
        if dropped:
            metrics.add_metric(
                name="SubscriptionsDroppedOnRevocation", unit=MetricUnit.Count, value=dropped
            )
        logger.info(
            "Access event applied",
            extra={"message_id": message_id, "checked": checked, "dropped": dropped},
        )
    return {"batchItemFailures": failures}
