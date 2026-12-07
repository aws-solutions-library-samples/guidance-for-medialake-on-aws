"""API-key domain events — pure Python, no AWS imports.

Published to EventBridge with ``source = media-lake.auth`` (``EventSources.AUTH``).
**Never** carry the plaintext secret or the hash in an event detail.
"""

from dataclasses import dataclass, field

# ``event_constants`` is pure Python (no AWS imports) so it is safe to reference
# from the domain layer — this keeps the wire source/detail-type strings in one
# canonical place instead of drifting literals.
from shared_utilities.event_constants import EventSources, EventTypes


@dataclass
class ApiKeyCreated:
    """Published when a new API key is issued."""

    tenant_id: str = ""
    key_id: str = ""
    name: str = ""
    key_prefix: str = ""
    source: str = field(default=EventSources.AUTH, init=False)
    detail_type: str = field(default=EventTypes.API_KEY_CREATED, init=False)


@dataclass
class ApiKeyRevoked:
    """Published when an API key is revoked (permanent)."""

    tenant_id: str = ""
    key_id: str = ""
    name: str = ""
    source: str = field(default=EventSources.AUTH, init=False)
    detail_type: str = field(default=EventTypes.API_KEY_REVOKED, init=False)


@dataclass
class ApiKeyRotated:
    """Published when an API key is rotated.

    ``key_id`` is the NEW key; ``rotated_from`` is the old key kept valid during
    the grace window.
    """

    tenant_id: str = ""
    key_id: str = ""
    rotated_from: str = ""
    name: str = ""
    source: str = field(default=EventSources.AUTH, init=False)
    detail_type: str = field(default=EventTypes.API_KEY_ROTATED, init=False)
