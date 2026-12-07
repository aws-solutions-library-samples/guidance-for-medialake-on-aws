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
from typing import Any

from .channels import (
    channel_index_keys,
    channel_query_pk,
    connection_subscriptions_keys,
    connection_subscriptions_pk,
)


class ChannelRegistry:
    """Subscribe/unsubscribe/fan-out lookup over the channel reverse index."""

    def __init__(self, table: Any = None, table_name: str | None = None) -> None:
        if table is not None:
            self._table = table
        else:
            import boto3

            name = table_name or os.environ.get("CONNECTIONS_TABLE", "")
            self._table = boto3.resource("dynamodb").Table(name)

    def subscribe(self, tenant_id: str, channel: str, connection_id: str) -> None:
        """Record a connection's subscription to a channel (idempotent)."""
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
        self._table.put_item(
            Item={"PK": conn_pk, "SK": conn_sk, "channel": channel, "tenant_id": tenant_id}
        )

    def unsubscribe(self, tenant_id: str, channel: str, connection_id: str) -> None:
        """Remove a connection's subscription to a channel."""
        ch_pk, ch_sk = channel_index_keys(tenant_id, channel, connection_id)
        conn_pk, conn_sk = connection_subscriptions_keys(connection_id, channel)
        self._table.delete_item(Key={"PK": ch_pk, "SK": ch_sk})
        self._table.delete_item(Key={"PK": conn_pk, "SK": conn_sk})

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
