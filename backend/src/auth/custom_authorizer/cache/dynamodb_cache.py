"""DynamoDB cache (L4) for persistent caching."""

import os
import time

import boto3
from aws_lambda_powertools import Logger

from models import CacheEntry, Decision

logger = Logger(child=True)


class DynamoDBCache:
    """DynamoDB-based cache for authorization decisions (L4 cache)."""

    def __init__(self):
        """Initialize DynamoDB cache."""
        self.dynamodb = boto3.resource("dynamodb")
        self.table_name = os.environ.get("AUTH_TABLE_NAME", "")
        self.ttl_seconds = 3600  # 1 hour

        if not self.table_name:
            logger.warning("AUTH_TABLE_NAME not set, DynamoDB cache disabled")

    def get(self, cache_key: str) -> CacheEntry | None:
        """Get cached authorization decision from DynamoDB.

        Args:
            cache_key: Cache key

        Returns:
            CacheEntry if found and not expired, None otherwise
        """
        if not self.table_name:
            return None

        try:
            table = self.dynamodb.Table(self.table_name)
            response = table.get_item(Key={"PK": f"CACHE#{cache_key}", "SK": "DECISION"})

            if "Item" not in response:
                logger.debug("Cache miss in DynamoDB", extra={"cache_key": cache_key})
                return None

            item = response["Item"]

            # Check if expired
            current_time = int(time.time())
            if item.get("ttl", 0) < current_time:
                logger.debug("Cache entry expired", extra={"cache_key": cache_key})
                return None

            logger.debug("Cache hit in DynamoDB", extra={"cache_key": cache_key})

            return CacheEntry(
                decision=Decision(item["decision"]),
                reasons=item.get("reasons", []),
                policy_ids=item.get("policy_ids", []),
                created_at=item["created_at"],
                ttl=item["ttl"],
            )

        except Exception as e:
            logger.error(
                "Failed to get from DynamoDB cache",
                extra={"cache_key": cache_key, "error": str(e)},
            )
            return None

    def set(self, cache_key: str, entry: CacheEntry) -> None:
        """Store authorization decision in DynamoDB cache.

        Args:
            cache_key: Cache key
            entry: Cache entry to store
        """
        if not self.table_name:
            return

        try:
            table = self.dynamodb.Table(self.table_name)

            # Calculate TTL (current time + ttl_seconds)
            ttl = int(time.time()) + self.ttl_seconds

            item = {
                "PK": f"CACHE#{cache_key}",
                "SK": "DECISION",
                "decision": entry.decision.value,
                "reasons": entry.reasons,
                "policy_ids": entry.policy_ids,
                "created_at": entry.created_at,
                "ttl": ttl,
            }

            table.put_item(Item=item)

            logger.debug(
                "Cached decision in DynamoDB",
                extra={"cache_key": cache_key, "ttl": ttl},
            )

        except Exception as e:
            logger.error(
                "Failed to store in DynamoDB cache",
                extra={"cache_key": cache_key, "error": str(e)},
            )

    def delete(self, cache_key: str) -> None:
        """Delete cache entry from DynamoDB.

        Args:
            cache_key: Cache key to delete
        """
        if not self.table_name:
            return

        try:
            table = self.dynamodb.Table(self.table_name)
            table.delete_item(Key={"PK": f"CACHE#{cache_key}", "SK": "DECISION"})

            logger.debug("Deleted cache entry from DynamoDB", extra={"cache_key": cache_key})

        except Exception as e:
            logger.error(
                "Failed to delete from DynamoDB cache",
                extra={"cache_key": cache_key, "error": str(e)},
            )

    def invalidate_tenant(self, tenant_id: str) -> None:
        """Invalidate all cache entries for a tenant.

        Args:
            tenant_id: Tenant identifier

        Note:
            This performs a scan and batch delete. For large datasets,
            consider using DynamoDB Streams for cache invalidation.
        """
        if not self.table_name:
            return

        try:
            table = self.dynamodb.Table(self.table_name)

            # Scan for all cache entries for this tenant
            # Cache keys start with: CACHE#auth:v2:{tenantId}:...
            response = table.scan(
                FilterExpression="begins_with(PK, :prefix)",
                ExpressionAttributeValues={":prefix": f"CACHE#auth:v2:{tenant_id}:"},
            )

            # Batch delete
            with table.batch_writer() as batch:
                for item in response.get("Items", []):
                    batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})

            logger.info(
                "Invalidated tenant cache entries",
                extra={"tenant_id": tenant_id, "count": len(response.get("Items", []))},
            )

        except Exception as e:
            logger.error(
                "Failed to invalidate tenant cache",
                extra={"tenant_id": tenant_id, "error": str(e)},
            )
