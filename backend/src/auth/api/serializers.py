"""Serializers for API-key API responses.

Responses NEVER leak the plaintext secret, the ``keyHash``, or structural keys
(``PK``/``SK``/``GSI*``/``entityType``/``tenantId``) per the api-response-model
standard. The create/rotate responses are the documented one-time exception that
additionally return the plaintext ``apiKey`` alongside a ``meta.warning``.
"""

from domain.models import ApiKey

# The one-time warning returned with a freshly issued/rotated secret.
ONE_TIME_KEY_WARNING = "Store this key securely. It will not be shown again."


def serialize_api_key(key: ApiKey) -> dict:
    """Metadata-only view — safe for list/get responses.

    Excludes ``key_hash``, ``tenant_id``, and all structural keys; never
    includes the plaintext.
    """
    data: dict = {
        "keyId": key.key_id,
        "name": key.name,
        "keyPrefix": key.key_prefix,
        "status": key.status.value,
        "expiresAt": key.expires_at,
        "allowedActions": key.allowed_actions,
        "allowedResources": key.allowed_resources,
        "allowedIps": key.allowed_ips,
        "rateLimit": key.rate_limit,
        "createdBy": key.created_by,
        "createdAt": key.created_at,
        "usageCount": key.usage_count,
    }
    if key.last_used_at is not None:
        data["lastUsedAt"] = key.last_used_at
    if key.rotated_to is not None:
        data["rotatedTo"] = key.rotated_to
    if key.grace_expires_at is not None:
        data["graceExpiresAt"] = key.grace_expires_at
    return data


def serialize_created_api_key(key: ApiKey, plaintext: str) -> dict:
    """Create/rotate view — metadata PLUS the one-time plaintext secret.

    The plaintext ``apiKey`` field is returned exactly once; it is never stored
    and never appears on any subsequent read.
    """
    data = serialize_api_key(key)
    data["apiKey"] = plaintext
    return data
