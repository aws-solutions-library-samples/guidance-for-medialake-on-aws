"""Channel subscription registry.

DynamoDB adapter over the channel↔connection reverse index defined in
``channels.py``. Writes two rows per subscription so both directions are
queryable:
  - CHANNEL#{tenant}#{channel} / CONN#{id}   → fan-out: who is on this channel
  - CONN#{id} / SUBCHANNEL#{channel}          → cleanup: what is this conn on

Table is injectable for testing; in production it is the
``websocket-connections`` table named by ``CONNECTIONS_TABLE``.
"""

from __future__ import annotations

import os
import time
from collections.abc import Sequence
from typing import Any

from .channels import (
    ancestor_index_pk,
    ancestor_index_sk,
    channel_index_keys,
    channel_query_pk,
    connection_subscriptions_keys,
    connection_subscriptions_pk,
)

#: How long an ancestor-index row lives. Longer than a connection (24 h), so it never
#: expires before the subscription it describes; DynamoDB TTL removes what a dead
#: connection leaves behind.
ANCESTOR_ROW_TTL_SECONDS = 48 * 3600


class ChannelRegistry:
    """Subscribe/unsubscribe/fan-out lookup over the channel reverse index."""

    def __init__(self, table: Any = None, table_name: str | None = None) -> None:
        if table is not None:
            self._table = table
        else:
            import boto3

            name = table_name or os.environ.get("CONNECTIONS_TABLE", "")
            self._table = boto3.resource("dynamodb").Table(name)

    def subscribe(
        self,
        tenant_id: str,
        channel: str,
        connection_id: str,
        *,
        ancestors: Sequence[str] = (),
    ) -> None:
        """Record a connection's subscription to a channel (idempotent).

        ``ancestors`` are the ids of the resources ABOVE the channel's resource (a
        collection's path). They are kept on the connection-side row and in the
        ancestor index, so a change on an ancestor can re-check this subscription.
        """
        ch_pk, ch_sk = channel_index_keys(tenant_id, channel, connection_id)
        conn_pk, conn_sk = connection_subscriptions_keys(connection_id, channel)
        self._table.put_item(
            Item={
                "PK": ch_pk,
                "SK": ch_sk,
                "connection_id": connection_id,
                "tenant_id": tenant_id,
                "channel": channel,
            }
        )
        item: dict[str, Any] = {
            "PK": conn_pk,
            "SK": conn_sk,
            "channel": channel,
            "tenant_id": tenant_id,
        }
        ancestor_ids = list(dict.fromkeys(a for a in ancestors if a))
        if ancestor_ids:
            item["ancestors"] = ancestor_ids
        self._table.put_item(Item=item)
        self._put_ancestor_rows(tenant_id, channel, connection_id, ancestor_ids)

    def _put_ancestor_rows(
        self, tenant_id: str, channel: str, connection_id: str, ancestors: Sequence[str]
    ) -> None:
        if not ancestors:
            return
        expires = int(time.time()) + ANCESTOR_ROW_TTL_SECONDS
        with self._table.batch_writer(overwrite_by_pkeys=["PK", "SK"]) as batch:
            for ancestor_id in ancestors:
                batch.put_item(
                    Item={
                        "PK": ancestor_index_pk(tenant_id, ancestor_id),
                        "SK": ancestor_index_sk(connection_id, channel),
                        "connection_id": connection_id,
                        "tenant_id": tenant_id,
                        "channel": channel,
                        "ttl": expires,
                    }
                )

    def _delete_ancestor_rows(
        self, tenant_id: str, channel: str, connection_id: str, ancestors: Sequence[str]
    ) -> None:
        for ancestor_id in ancestors:
            self._table.delete_item(
                Key={
                    "PK": ancestor_index_pk(tenant_id, ancestor_id),
                    "SK": ancestor_index_sk(connection_id, channel),
                }
            )

    def unsubscribe(self, tenant_id: str, channel: str, connection_id: str) -> None:
        """Remove a connection's subscription to a channel (and its ancestor-index rows)."""
        ch_pk, ch_sk = channel_index_keys(tenant_id, channel, connection_id)
        conn_pk, conn_sk = connection_subscriptions_keys(connection_id, channel)
        held = self._table.get_item(Key={"PK": conn_pk, "SK": conn_sk}, ConsistentRead=True)
        self._delete_ancestor_rows(
            tenant_id, channel, connection_id, (held.get("Item") or {}).get("ancestors") or []
        )
        self._table.delete_item(Key={"PK": ch_pk, "SK": ch_sk})
        self._table.delete_item(Key={"PK": conn_pk, "SK": conn_sk})

    def set_ancestors(
        self, tenant_id: str, channel: str, connection_id: str, ancestors: Sequence[str]
    ) -> None:
        """Replace the ancestors recorded for a subscription (the resource moved).

        A no-op for a subscription that is gone, so a late call never resurrects one.
        """
        conn_pk, conn_sk = connection_subscriptions_keys(connection_id, channel)
        held = (
            self._table.get_item(Key={"PK": conn_pk, "SK": conn_sk}, ConsistentRead=True).get(
                "Item"
            )
            or None
        )
        if held is None:
            return
        wanted = list(dict.fromkeys(a for a in ancestors if a))
        current = list(held.get("ancestors") or [])
        if current == wanted:
            return
        self._delete_ancestor_rows(
            tenant_id, channel, connection_id, [a for a in current if a not in wanted]
        )
        self._put_ancestor_rows(tenant_id, channel, connection_id, wanted)
        self._table.update_item(
            Key={"PK": conn_pk, "SK": conn_sk},
            UpdateExpression="SET ancestors = :a",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":a": wanted},
        )

    def list_descendant_subscriptions(
        self, tenant_id: str, ancestor_id: str, *, limit: int = 5000
    ) -> tuple[list[tuple[str, str]], bool]:
        """``([(connection_id, channel)], truncated)`` below an ancestor, at most ``limit``."""
        from boto3.dynamodb.conditions import Key

        found: list[tuple[str, str]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ancestor_index_pk(tenant_id, ancestor_id))
        }
        while True:
            resp = self._table.query(**kwargs)
            for item in resp.get("Items", []):
                found.append((item["connection_id"], item["channel"]))
            if len(found) >= limit:
                return found[:limit], True
            last = resp.get("LastEvaluatedKey")
            if not last:
                return found, False
            kwargs["ExclusiveStartKey"] = last

    def list_channel_connections(self, tenant_id: str, channel: str) -> list[str]:
        """Return every connection id subscribed to a (tenant-scoped) channel."""
        from boto3.dynamodb.conditions import Key

        conn_ids: list[str] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(channel_query_pk(tenant_id, channel))
        }
        while True:
            resp = self._table.query(**kwargs)
            conn_ids.extend(i["connection_id"] for i in resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return conn_ids

    def list_connection_channels(self, connection_id: str) -> list[dict[str, str]]:
        """Return every {channel, tenant_id} a connection is subscribed to."""
        from boto3.dynamodb.conditions import Key

        out: list[dict[str, str]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(connection_subscriptions_pk(connection_id))
            & Key("SK").begins_with("SUBCHANNEL#")
        }
        while True:
            resp = self._table.query(**kwargs)
            out.extend(
                {"channel": i["channel"], "tenant_id": i["tenant_id"]}
                for i in resp.get("Items", [])
            )
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return out

    def cleanup_connection(self, connection_id: str) -> int:
        """Remove all channel subscriptions for a connection (on $disconnect)."""
        channels = self.list_connection_channels(connection_id)
        for entry in channels:
            self.unsubscribe(entry["tenant_id"], entry["channel"], connection_id)
        return len(channels)
