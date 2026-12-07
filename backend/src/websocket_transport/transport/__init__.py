"""Domain-agnostic realtime transport core.

Channels, connection/subscription registry, subscribe authorization, publish
envelope parsing/coalescing, and channel fan-out. No per-domain mapping lives
here — producers emit ``RealtimePublishRequested`` envelopes and per-domain
subscribe hooks live in ``websocket_transport.authz``.
"""

from .authorizer import (
    authorize_subscription,
    clear_registry,
    register_subscribe_authorizer,
)
from .channels import Channel, parse_channel
from .envelope import (
    MAX_CHANNELS_PER_ENVELOPE,
    EnvelopeMessage,
    coalesce_messages,
    parse_publish_envelope,
)
from .fanout import fan_out, shape_payload_for_channel
from .registry import ChannelRegistry

__all__ = [
    "MAX_CHANNELS_PER_ENVELOPE",
    "Channel",
    "ChannelRegistry",
    "EnvelopeMessage",
    "authorize_subscription",
    "clear_registry",
    "coalesce_messages",
    "fan_out",
    "parse_channel",
    "parse_publish_envelope",
    "register_subscribe_authorizer",
    "shape_payload_for_channel",
]
