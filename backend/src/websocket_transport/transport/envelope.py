"""Generic realtime publish envelope (generalized WebSocket transport).

ANY domain publishes a ``RealtimePublishRequested`` EventBridge event (via
``shared_utilities.events.publish_realtime``) carrying tenant-scoped channels,
a wire ``type``, and a payload. This module parses/validates that envelope into
:class:`RealtimeMessage` instances for the generic fanout — keeping the
transport domain-agnostic: no per-domain mapper code lives here.

Storm protection: an optional ``coalesce_key`` lets the fanout collapse bursts
to the LATEST payload per ``(channel, type, coalesce_key)`` within a delivery
batch, so a flooding producer degrades to stale-by-one-batch instead of a
frame storm (see ``coalesce_messages``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .channels import parse_channel

#: Hard cap on channels per envelope — a runaway producer cannot amplify one
#: event into an unbounded fan-out set.
MAX_CHANNELS_PER_ENVELOPE = 20


@dataclass(frozen=True)
class EnvelopeMessage:
    """One channel-addressed message parsed from a publish envelope."""

    tenant: str
    channel: str
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    coalesce_key: str | None = None


def parse_publish_envelope(detail: dict[str, Any]) -> list[EnvelopeMessage]:
    """Parse a ``RealtimePublishRequested`` detail into per-channel messages.

    Malformed input yields ``[]`` (never raises): a non-dict detail, missing
    tenant/type/channels, non-dict payload, or malformed channel strings are
    dropped. A channel whose domain segment doesn't parse is skipped
    individually so one bad channel never voids the rest. Channels are capped
    at ``MAX_CHANNELS_PER_ENVELOPE``.
    """
    if not isinstance(detail, dict):
        return []
    tenant_id = detail.get("tenant_id") or detail.get("tenantId") or ""
    message_type = detail.get("message_type") or detail.get("messageType") or ""
    raw_channels = detail.get("channels")
    payload = detail.get("payload")
    if not tenant_id or not message_type or not isinstance(raw_channels, list):
        return []
    if not isinstance(payload, dict):
        payload = {}
    coalesce_key = detail.get("coalesce_key") or detail.get("coalesceKey") or None

    messages: list[EnvelopeMessage] = []
    for channel in raw_channels[:MAX_CHANNELS_PER_ENVELOPE]:
        if not isinstance(channel, str) or parse_channel(channel) is None:
            continue
        messages.append(
            EnvelopeMessage(
                tenant=tenant_id,
                channel=channel,
                type=message_type,
                payload=payload,
                coalesce_key=coalesce_key,
            )
        )
    return messages


def coalesce_messages(messages: list[EnvelopeMessage]) -> list[EnvelopeMessage]:
    """Collapse a batch to the LATEST message per ``(channel, type, coalesce_key)``.

    Messages WITHOUT a ``coalesce_key`` are never collapsed (discrete messages
    must all be delivered); keyed messages are gauges where only the newest
    value matters. Input order is preserved for the survivors (the last
    occurrence wins its slot but is emitted at its first-seen position, which
    keeps inter-key ordering stable within the batch).
    """
    keyed_latest: dict[tuple[str, str, str], EnvelopeMessage] = {}
    order: list[tuple[str, str, str] | None] = []
    passthrough: list[EnvelopeMessage] = []

    for msg in messages:
        if msg.coalesce_key is None:
            passthrough.append(msg)
            order.append(None)
            continue
        key = (msg.channel, msg.type, msg.coalesce_key)
        if key not in keyed_latest:
            order.append(key)
        keyed_latest[key] = msg

    out: list[EnvelopeMessage] = []
    passthrough_iter = iter(passthrough)
    for slot in order:
        out.append(next(passthrough_iter) if slot is None else keyed_latest[slot])
    return out
