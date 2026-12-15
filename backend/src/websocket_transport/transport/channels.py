"""Typed realtime channels + channel→connections reverse index.

The shared realtime service is domain-agnostic: it carries messages on typed,
tenant-scoped channels ``{domain}:{scope}:{id}`` and fans them out to every
connection subscribed to a channel. Today's notifications registry is per-user
only (USER#{id} → CONN#{id}); this adds the reverse index (CHANNEL#{channel} →
CONN#{id}) that makes channel fan-out possible — a genuine data-model addition.

Pure key/model helpers live here; the DynamoDB adapter is in ``registry.py``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Channel:
    """A parsed typed channel ``{domain}:{scope}:{id}``."""

    domain: str
    scope: str
    id: str

    def __str__(self) -> str:
        return f"{self.domain}:{self.scope}:{self.id}"


def parse_channel(channel: str) -> Channel | None:
    """Parse ``{domain}:{scope}:{id}`` → Channel, or None when malformed.

    The id segment may itself contain colons (e.g. an ARN), so we split into at
    most 3 parts and keep the remainder as the id.
    """
    parts = channel.split(":", 2)
    if len(parts) != 3 or not all(parts):
        return None
    return Channel(domain=parts[0], scope=parts[1], id=parts[2])


def channel_index_keys(tenant_id: str, channel: str, connection_id: str) -> tuple[str, str]:
    """(PK, SK) for a channel→connection reverse-index row.

    Tenant-scoped in the PK so a channel fan-out query is inherently tenant-
    isolated: a subscriber of one tenant's channel can never be listed under
    another tenant's.
    """
    return (f"CHANNEL#{tenant_id}#{channel}", f"CONN#{connection_id}")


def channel_query_pk(tenant_id: str, channel: str) -> str:
    """PK to query all connections subscribed to a channel (tenant-scoped)."""
    return f"CHANNEL#{tenant_id}#{channel}"


def connection_subscriptions_keys(connection_id: str, channel: str) -> tuple[str, str]:
    """(PK, SK) for the connection→channel row (so $disconnect can clean up)."""
    return (f"CONN#{connection_id}", f"SUBCHANNEL#{channel}")


def connection_subscriptions_pk(connection_id: str) -> str:
    """PK to list every channel a connection is subscribed to (for cleanup)."""
    return f"CONN#{connection_id}"


def ancestor_index_pk(tenant_id: str, ancestor_id: str) -> str:
    """PK of the descendants-of-an-ancestor index (tenant-scoped).

    One row per (ancestor, subscription) lists the subscriptions whose resource sits
    below ``ancestor_id``, so a change on the ancestor can re-check them without a scan.
    """
    return f"DESC#{tenant_id}#{ancestor_id}"


def ancestor_index_sk(connection_id: str, channel: str) -> str:
    """SK of an ancestor-index row: the connection and the subscribed (descendant) channel."""
    return f"CONN#{connection_id}#{channel}"
