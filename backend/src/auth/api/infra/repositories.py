"""API-key repository — DynamoDB operations for the ``api-keys`` table.

Key patterns (tenant-partitioned single-table):
    Metadata: PK = TENANT#{t}#APIKEY#{keyId}   SK = METADATA

Hash index (``HashIndex`` GSI — tenant-independent so the authorizer can
resolve a presented key before any tenant context exists):
    GSI1PK = HASH#{keyHash}   GSI1SK = APIKEY

Tenant-list index (``TenantIndex`` GSI — a no-scan per-tenant listing; each key
lives in its own base-table partition, so listing needs a shared GSI partition):
    GSI2PK = TENANT#{t}#APIKEYS   GSI2SK = APIKEY#{keyId}

Business attributes are stored snake_case at rest; structural keys
(PK/SK/GSI1PK/GSI1SK/GSI2PK/GSI2SK) are UPPERCASE. Only ``key_hash`` — never
the plaintext — is written.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Key
from domain.models import ApiKey, ApiKeyStatus

from shared_utilities import build_tenant_pk
from shared_utilities.tenant_keys import api_key_keys

logger = Logger(child=True)

# Index conventions — MUST match the authorizer (HashIndex) and the api-keys
# table GSIs provisioned in infra/stacks/api_stack.py.
HASH_INDEX_NAME = "HashIndex"
HASH_INDEX_SK = "APIKEY"
TENANT_INDEX_NAME = "TenantIndex"

# Module-level singleton — one boto3 resource per cold start.
_dynamodb = boto3.resource("dynamodb")

# Structural/index keys stripped before hydrating a domain model.
_STRUCTURAL_KEYS = frozenset(
    {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "entityType", "type"}
)


def _hash_index_pk(key_hash: str) -> str:
    return f"HASH#{key_hash}"


def _tenant_index_pk(tenant_id: str) -> str:
    return f"{build_tenant_pk(tenant_id)}#APIKEYS"


def _tenant_index_sk(key_id: str) -> str:
    return f"APIKEY#{key_id}"


class ApiKeyRepository:
    """DynamoDB repository for API keys."""

    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = table_name or os.environ.get("API_KEYS_TABLE_NAME", "")
        self._table = _dynamodb.Table(self._table_name)

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def _to_item(self, key: ApiKey) -> dict[str, Any]:
        pk, sk = api_key_keys(key.tenant_id, key.key_id)
        item: dict[str, Any] = {
            "PK": pk,
            "SK": sk,
            "GSI1PK": _hash_index_pk(key.key_hash),
            "GSI1SK": HASH_INDEX_SK,
            "GSI2PK": _tenant_index_pk(key.tenant_id),
            "GSI2SK": _tenant_index_sk(key.key_id),
            "type": "API_KEY",
            "key_id": key.key_id,
            "tenant_id": key.tenant_id,
            "name": key.name,
            "key_hash": key.key_hash,
            "key_prefix": key.key_prefix,
            "status": key.status.value,
            "expires_at": key.expires_at,
            "allowed_actions": key.allowed_actions,
            "allowed_resources": key.allowed_resources,
            "allowed_ips": key.allowed_ips,
            "rate_limit": key.rate_limit,
            "created_by": key.created_by,
            "created_at": key.created_at,
            "usage_count": key.usage_count,
        }
        if key.last_used_at is not None:
            item["last_used_at"] = key.last_used_at
        if key.rotated_to is not None:
            item["rotated_to"] = key.rotated_to
        if key.grace_expires_at is not None:
            item["grace_expires_at"] = key.grace_expires_at
        return item

    def _to_model(self, item: dict[str, Any]) -> ApiKey:
        cleaned = {k: v for k, v in item.items() if k not in _STRUCTURAL_KEYS}
        return ApiKey.model_validate(cleaned)

    @staticmethod
    def _encode_cursor(last_key: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(last_key).encode()).decode()

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def create(self, key: ApiKey) -> None:
        """PutItem with a guard that the key does not already exist."""
        self._table.put_item(
            Item=self._to_item(key),
            ConditionExpression="attribute_not_exists(PK)",
        )

    def set_status(self, tenant_id: str, key_id: str, status: ApiKeyStatus) -> None:
        """Update a key's status (used for revoke). Guards the item exists."""
        pk, sk = api_key_keys(tenant_id, key_id)
        self._table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression="SET #status = :status",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":status": status.value},
            ConditionExpression="attribute_exists(PK)",
        )

    def mark_rotated(
        self,
        tenant_id: str,
        key_id: str,
        *,
        rotated_to: str,
        grace_expires_at: str,
    ) -> None:
        """Stamp the old key with its successor id + grace-window expiry."""
        pk, sk = api_key_keys(tenant_id, key_id)
        self._table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression="SET rotated_to = :to, grace_expires_at = :grace",
            ExpressionAttributeValues={":to": rotated_to, ":grace": grace_expires_at},
            ConditionExpression="attribute_exists(PK)",
        )

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def get(self, tenant_id: str, key_id: str) -> ApiKey | None:
        """GetItem by tenant-scoped PK/SK."""
        pk, sk = api_key_keys(tenant_id, key_id)
        response = self._table.get_item(Key={"PK": pk, "SK": sk})
        item = response.get("Item")
        if not item:
            return None
        return self._to_model(item)

    def list_by_tenant(
        self,
        tenant_id: str,
        *,
        cursor: str | None = None,
        page_size: int = 20,
    ) -> tuple[list[ApiKey], str | None]:
        """Query a tenant's keys via the ``TenantIndex`` GSI — never a scan.

        Uses opaque cursor-based pagination (base64-encoded LastEvaluatedKey).
        """
        query_params: dict[str, Any] = {
            "IndexName": TENANT_INDEX_NAME,
            "KeyConditionExpression": Key("GSI2PK").eq(_tenant_index_pk(tenant_id)),
            "Limit": page_size,
        }
        if cursor:
            try:
                query_params["ExclusiveStartKey"] = self._decode_cursor(cursor)
            except Exception:
                logger.warning("Invalid pagination cursor, ignoring")

        response = self._table.query(**query_params)
        items = [self._to_model(item) for item in response.get("Items", [])]

        next_cursor: str | None = None
        if response.get("LastEvaluatedKey"):
            next_cursor = self._encode_cursor(response["LastEvaluatedKey"])

        return items, next_cursor
