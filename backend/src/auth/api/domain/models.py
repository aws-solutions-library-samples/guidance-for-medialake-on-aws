"""API-key domain models — pure Python, no AWS imports.

Storage shape is snake_case (``InternalModel``); structural DynamoDB keys
(``PK``/``SK``/``GSI1PK``/``GSI1SK``) are added by the infra adapter, never here.
The API boundary converts to camelCase via ``json_response()``.

Authority is modelled as the ``allowed_actions`` capability array (a
permission-set-backed model is a separate change). The plaintext
secret is NEVER stored on this model: only ``key_hash`` (HMAC-SHA256 hex using
the platform's API_KEY_HMAC_SECRET) is persisted, matching the authorizer's
lookup-time hash.
"""

from enum import StrEnum

from pydantic import Field

from shared_utilities.models import InternalModel


class ApiKeyStatus(StrEnum):
    """Lifecycle statuses for an API key."""

    ACTIVE = "active"
    REVOKED = "revoked"


class ApiKey(InternalModel):
    """An API key record.

    ``key_hash`` is the HMAC-SHA256 hex of the plaintext secret (keyed with
    API_KEY_HMAC_SECRET) — the only representation of the secret ever persisted.
    ``key_prefix`` is the first 12 chars of the plaintext (e.g. ``ml_live_abc``)
    kept for display/support.
    """

    key_id: str
    tenant_id: str
    name: str
    key_hash: str
    key_prefix: str
    status: ApiKeyStatus = ApiKeyStatus.ACTIVE
    expires_at: str = ""
    allowed_actions: list[str] = Field(default_factory=list)
    allowed_resources: list[str] = Field(default_factory=list)
    allowed_ips: list[str] = Field(default_factory=list)
    rate_limit: dict[str, int] = Field(default_factory=dict)
    created_by: str = ""
    created_at: str = ""
    last_used_at: str | None = None
    usage_count: int = 0
    # Set when a key is rotated: the id of the key that superseded this one, and
    # the moment after which this (old) key auto-revokes.
    rotated_to: str | None = None
    grace_expires_at: str | None = None
