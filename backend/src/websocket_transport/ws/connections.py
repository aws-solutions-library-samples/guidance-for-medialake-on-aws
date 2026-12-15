"""WebSocket connection repository (transport-owned).

Connection lifecycle storage is a transport concern, not a notifications
concern, so it lives here rather than in the notifications package. Backed by
the dedicated ``websocket-connections`` table (WST-3). Stores three row shapes
in one table:

- ``CONN#{id}`` / ``META``                    → connection metadata (+ TTL)
- ``USER#{userId}`` / ``CONN#{id}``           → user→connection reverse map
- (channel reverse-index rows are owned by ``transport.registry``)

The table name comes from ``CONNECTIONS_TABLE`` (shared by the registry).
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3

#: Default connection TTL. API Gateway drops a WebSocket after at most 2 hours,
#: so a 24h row TTL is only a backstop for rows the $disconnect cleanup missed.
DEFAULT_CONNECTION_TTL_HOURS = 24


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def connection_keys(connection_id: str) -> tuple[str, str]:
    """(PK, SK) for a connection metadata row."""
    return (f"CONN#{connection_id}", "META")


def user_connection_keys(user_id: str, connection_id: str) -> tuple[str, str]:
    """(PK, SK) for a user→connection reverse-map row."""
    return (f"USER#{user_id}", f"CONN#{connection_id}")


class ConnectionRepository:
    """CRUD over WebSocket connection rows in the connections table."""

    def __init__(self, table_name: str | None = None, table: Any = None) -> None:
        if table is not None:
            self._table = table
        else:
            name = table_name or os.environ.get("CONNECTIONS_TABLE", "")
            self._table = boto3.resource("dynamodb").Table(name)

    def store_connection(
        self,
        connection_id: str,
        user_id: str,
        tenant_id: str,
        ttl_hours: int | None = None,
        teams: str = "",
    ) -> None:
        """Store a new connection + its user reverse-map row.

        ``teams`` is the verified ``custom:teams`` claim (comma-separated team ids) the
        connection was opened with. It is kept on the metadata row so a later access change
        can re-evaluate this connection's subscriptions without a token.
        """
        ttl_hours = ttl_hours or DEFAULT_CONNECTION_TTL_HOURS
        now = _now_iso()
        ttl = int((datetime.now(UTC) + timedelta(hours=ttl_hours)).timestamp())

        conn_pk, conn_sk = connection_keys(connection_id)
        self._table.put_item(
            Item={
                "PK": conn_pk,
                "SK": conn_sk,
                "user_id": user_id,
                "tenant_id": tenant_id,
                **({"teams": teams} if teams else {}),
                "connected_at": now,
                "last_heartbeat": now,
                "ttl": ttl,
            }
        )
        user_pk, user_sk = user_connection_keys(user_id, connection_id)
        self._table.put_item(
            Item={
                "PK": user_pk,
                "SK": user_sk,
                "connection_id": connection_id,
                "tenant_id": tenant_id,
                "connected_at": now,
                "ttl": ttl,
            }
        )

    def get_connection(self, connection_id: str) -> dict[str, Any] | None:
        """The connection's metadata row, or ``None`` when it is gone."""
        pk, sk = connection_keys(connection_id)
        return self._table.get_item(Key={"PK": pk, "SK": sk}).get("Item")

    def remove_connection(self, connection_id: str) -> None:
        """Remove a connection + its user reverse-map row."""
        conn_pk, conn_sk = connection_keys(connection_id)
        resp = self._table.get_item(Key={"PK": conn_pk, "SK": conn_sk})
        item = resp.get("Item")
        self._table.delete_item(Key={"PK": conn_pk, "SK": conn_sk})
        if item and item.get("user_id"):
            user_pk, user_sk = user_connection_keys(item["user_id"], connection_id)
            self._table.delete_item(Key={"PK": user_pk, "SK": user_sk})

    def get_user_connections(self, user_id: str) -> list[dict[str, Any]]:
        """All active connection rows for a user."""
        from boto3.dynamodb.conditions import Key

        resp = self._table.query(
            KeyConditionExpression=Key("PK").eq(f"USER#{user_id}") & Key("SK").begins_with("CONN#"),
        )
        return resp.get("Items", [])

    def update_heartbeat(self, connection_id: str) -> None:
        """Bump the connection's last-heartbeat timestamp."""
        pk, sk = connection_keys(connection_id)
        self._table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression="SET last_heartbeat = :ts",
            ExpressionAttributeValues={":ts": _now_iso()},
        )
