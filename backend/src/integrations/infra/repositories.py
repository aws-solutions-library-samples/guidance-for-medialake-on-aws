"""DynamoDB adapter for Integration Service records and audit logs.

Single-table design with 3 GSIs for integration CRUD, name resolution,
and audit log queries. All keys are tenant-scoped.

Key patterns
~~~~~~~~~~~~
PK  = TENANT#{tenantId}#INTEGRATION#{integrationId}
SK  = METADATA

GSI1  PK = TENANT#{tenantId}#INTEGRATIONS
      SK = TYPE#{type}#NAME#{name}

GSI2  PK = TENANT#{tenantId}#INTEGRATION_NAME#{name}
      SK = INTEGRATION#{integrationId}

Audit:
PK  = TENANT#{tenantId}#INTEGRATION_AUDIT#{integrationId}
SK  = AUDIT#{timestamp}#{auditId}

GSI3  PK = TENANT#{tenantId}#AUDIT_LOG
      SK = TS#{timestamp}

Requirements: 1.1, 2.1, 2.3, 2.4, 3.1, 3.2, 4.1, 9.1, 11.1, 11.2, 11.3,
              12.1, 12.3, 12.4, 12.5
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.pagination import decode_cursor, encode_cursor

logger = Logger(child=True)

# Module-level singleton — reused across warm invocations
_dynamodb = boto3.resource("dynamodb")

AUDIT_TTL_DAYS = 180

#: The sparse refresh-schedule index keys; ``domain.oauth_providers`` owns the meaning.
#: Repeated here because this module is imported both flat (Lambda) and as a package
#: (tests), and a flat ``domain`` import does not resolve in the second.
_REFRESH_SCHEDULE_KEYS = ("GSI4PK", "GSI4SK")


# --- Custom Exceptions ---


class IntegrationNameConflictError(Exception):
    """Raised when an integration name already exists for the tenant."""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"Integration name already exists: {name}")


class ConflictError(Exception):
    """Raised when an optimistic locking version mismatch occurs."""

    def __init__(self, message: str = "Version conflict") -> None:
        self.message = message
        super().__init__(self.message)


class IntegrationNotFoundError(Exception):
    """Raised when an integration record does not exist."""

    def __init__(self, integration_id: str) -> None:
        self.integration_id = integration_id
        super().__init__(f"Integration not found: {integration_id}")


# --- Repository ---


class IntegrationRepository:
    """DynamoDB adapter for integration records and audit logs."""

    def __init__(self, table: Any | None = None, table_name: str | None = None) -> None:
        if table is not None:
            self._table = table
        else:
            import os

            name = table_name or os.environ["INTEGRATIONS_TABLE_NAME"]
            self._table = _dynamodb.Table(name)

    # ------------------------------------------------------------------
    # Key helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _pk(tenant_id: str, integration_id: str) -> str:
        return f"TENANT#{tenant_id}#INTEGRATION#{integration_id}"

    @staticmethod
    def _sk() -> str:
        return "METADATA"

    @staticmethod
    def _gsi1pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}#INTEGRATIONS"

    @staticmethod
    def _gsi1sk(integration_type: str, name: str) -> str:
        return f"TYPE#{integration_type}#NAME#{name}"

    @staticmethod
    def _gsi2pk(tenant_id: str, name: str) -> str:
        return f"TENANT#{tenant_id}#INTEGRATION_NAME#{name}"

    @staticmethod
    def _gsi2sk(integration_id: str) -> str:
        return f"INTEGRATION#{integration_id}"

    @staticmethod
    def _audit_pk(tenant_id: str, integration_id: str) -> str:
        return f"TENANT#{tenant_id}#INTEGRATION_AUDIT#{integration_id}"

    @staticmethod
    def _audit_sk(timestamp: str, audit_id: str) -> str:
        return f"AUDIT#{timestamp}#{audit_id}"

    @staticmethod
    def _gsi3pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}#AUDIT_LOG"

    @staticmethod
    def _gsi3sk(timestamp: str) -> str:
        return f"TS#{timestamp}"

    # ------------------------------------------------------------------
    # Serialization helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _convert_floats(obj: Any) -> Any:
        """Recursively convert float values to Decimal for DynamoDB compatibility."""
        from decimal import Decimal

        if isinstance(obj, float):
            return Decimal(str(obj))
        if isinstance(obj, dict):
            return {k: IntegrationRepository._convert_floats(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [IntegrationRepository._convert_floats(v) for v in obj]
        return obj

    @staticmethod
    def _serialize_integration(integration: Any) -> dict[str, Any]:
        """Convert an Integration domain model to a DynamoDB item dict.

        Integration is an InternalModel (no alias generator), so
        model_dump_json() emits snake_case keys directly without needing
        by_alias=True.
        """
        data = json.loads(integration.model_dump_json())
        return IntegrationRepository._convert_floats(data)

    @staticmethod
    def _deserialize_integration(item: dict[str, Any]) -> Any:
        """Convert a DynamoDB item dict back to an Integration domain model."""
        from backend.src.integrations.domain.models import Integration

        # Strip DynamoDB key attributes before deserializing
        domain_fields = {
            k: v
            for k, v in item.items()
            if k not in {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK"}
        }
        return Integration.model_validate(domain_fields)

    # ------------------------------------------------------------------
    # CRUD operations
    # ------------------------------------------------------------------

    def create(self, integration: Any) -> Any:
        """Create a new integration record with version=1.

        Populates PK/SK and all GSI keys. Uses a condition expression to
        prevent overwriting an existing record.

        Raises:
            IntegrationNameConflictError: If PK already exists (shouldn't
                happen with unique IDs, but guards against retries).
        """
        data = self._serialize_integration(integration)

        item: dict[str, Any] = {
            "PK": self._pk(integration.tenant_id, integration.integration_id),
            "SK": self._sk(),
            "GSI1PK": self._gsi1pk(integration.tenant_id),
            "GSI1SK": self._gsi1sk(integration.type.value, integration.name),
            "GSI2PK": self._gsi2pk(integration.tenant_id, integration.name),
            "GSI2SK": self._gsi2sk(integration.integration_id),
            **data,
        }

        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise IntegrationNameConflictError(integration.name) from exc
            raise

        logger.info(
            "Integration created",
            extra={
                "tenant_id": integration.tenant_id,
                "integration_id": integration.integration_id,
            },
        )
        return integration

    def get_by_id(self, tenant_id: str, integration_id: str) -> dict[str, Any] | None:
        """Get an integration by primary key lookup.

        Returns the raw DynamoDB item dict, or None if not found.
        """
        resp = self._table.get_item(
            Key={
                "PK": self._pk(tenant_id, integration_id),
                "SK": self._sk(),
            }
        )
        item = resp.get("Item")
        if item is None:
            return None

        # Strip DynamoDB key attributes
        return {
            k: v
            for k, v in item.items()
            if k not in {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK"}
        }

    def get_by_name(self, tenant_id: str, name: str) -> dict[str, Any] | None:
        """Resolve an integration by name via GSI2.

        Returns the first matching item dict, or None.
        """
        resp = self._table.query(
            IndexName="GSI2",
            KeyConditionExpression="GSI2PK = :pk",
            ExpressionAttributeValues={
                ":pk": self._gsi2pk(tenant_id, name),
            },
            Limit=1,
        )
        items = resp.get("Items", [])
        if not items:
            return None

        return {
            k: v
            for k, v in items[0].items()
            if k not in {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK"}
        }

    def list_by_tenant(
        self,
        tenant_id: str,
        type_filter: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """List integrations for a tenant via GSI1.

        Supports optional type filter using begins_with on GSI1SK,
        and cursor-based pagination.

        Returns:
            Tuple of (items, next_cursor).
        """
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "Limit": limit,
        }

        if cursor:
            kwargs["ExclusiveStartKey"] = decode_cursor(cursor)

        gsi1pk = self._gsi1pk(tenant_id)

        if type_filter:
            kwargs["KeyConditionExpression"] = "GSI1PK = :pk AND begins_with(GSI1SK, :sk_prefix)"
            kwargs["ExpressionAttributeValues"] = {
                ":pk": gsi1pk,
                ":sk_prefix": f"TYPE#{type_filter}#",
            }
        else:
            kwargs["KeyConditionExpression"] = "GSI1PK = :pk"
            kwargs["ExpressionAttributeValues"] = {
                ":pk": gsi1pk,
            }

        resp = self._table.query(**kwargs)
        items = resp.get("Items", [])

        # Strip DynamoDB key attributes from each item
        cleaned = [
            {
                k: v
                for k, v in item.items()
                if k not in {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK"}
            }
            for item in items
        ]

        next_cursor = encode_cursor(resp.get("LastEvaluatedKey"))
        return cleaned, next_cursor

    def update(
        self,
        tenant_id: str,
        integration_id: str,
        updates: dict[str, Any],
        expected_version: int,
        remove: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Update an integration record with optimistic locking.

        Increments the version atomically and requires the current version
        to match ``expected_version``.

        Args:
            tenant_id: Tenant identifier.
            integration_id: Integration identifier.
            updates: Dict of field names to new values.
            expected_version: The version the caller expects (for optimistic lock).
            remove: Attributes to delete in the same write.

        Returns:
            The full updated item dict.

        Raises:
            ConflictError: If the version does not match (concurrent modification).
        """
        pk = self._pk(tenant_id, integration_id)
        sk = self._sk()

        expr_parts: list[str] = []
        attr_names: dict[str, str] = {}
        attr_values: dict[str, Any] = {}

        for idx, (key, value) in enumerate(updates.items()):
            placeholder_name = f"#f{idx}"
            placeholder_value = f":v{idx}"
            attr_names[placeholder_name] = key
            # Serialize complex objects to JSON-compatible dicts
            if hasattr(value, "model_dump_json"):
                attr_values[placeholder_value] = json.loads(value.model_dump_json())
            elif isinstance(value, datetime):
                attr_values[placeholder_value] = value.isoformat()
            else:
                attr_values[placeholder_value] = value
            expr_parts.append(f"{placeholder_name} = {placeholder_value}")

        # Always increment version
        attr_names["#ver"] = "version"
        attr_values[":ver_inc"] = 1
        attr_values[":expected_ver"] = expected_version
        expr_parts.append("#ver = #ver + :ver_inc")

        # Always bump updated_at
        attr_names["#updAt"] = "updated_at"
        attr_values[":updAt"] = datetime.now(tz=None).isoformat()
        expr_parts.append("#updAt = :updAt")

        # Rebuild GSI keys if relevant fields changed
        if "name" in updates or "type" in updates:
            # We need the current record to rebuild GSI keys properly
            current = self.get_by_id(tenant_id, integration_id)
            new_name = updates.get("name", current.get("name") if current else "")
            new_type = updates.get("type", current.get("type") if current else "")

            attr_names["#gsi1sk"] = "GSI1SK"
            attr_values[":gsi1sk"] = self._gsi1sk(new_type, new_name)
            expr_parts.append("#gsi1sk = :gsi1sk")

            if "name" in updates:
                attr_names["#gsi2pk"] = "GSI2PK"
                attr_values[":gsi2pk"] = self._gsi2pk(tenant_id, new_name)
                expr_parts.append("#gsi2pk = :gsi2pk")

        # Rebuild GSI1SK if status changed (to filter deleted items)
        if "status" in updates:
            current = (
                current
                if ("name" in updates or "type" in updates)
                else self.get_by_id(tenant_id, integration_id)
            )
            if current:
                cur_type = updates.get("type", current.get("type", ""))
                cur_name = updates.get("name", current.get("name", ""))
                attr_names.setdefault("#gsi1sk", "GSI1SK")
                attr_values[":gsi1sk"] = self._gsi1sk(cur_type, cur_name)
                if "#gsi1sk = :gsi1sk" not in expr_parts:
                    expr_parts.append("#gsi1sk = :gsi1sk")

        update_expr = "SET " + ", ".join(expr_parts)
        if remove:
            for idx, key in enumerate(remove):
                attr_names[f"#r{idx}"] = key
            update_expr += " REMOVE " + ", ".join(f"#r{idx}" for idx in range(len(remove)))

        try:
            resp = self._table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression=update_expr,
                ConditionExpression="attribute_exists(PK) AND #ver = :expected_ver",
                ExpressionAttributeNames=attr_names,
                ExpressionAttributeValues=attr_values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ConflictError(
                    f"Version mismatch for integration {integration_id}: "
                    f"expected {expected_version}"
                ) from exc
            raise

        item = resp["Attributes"]
        logger.info(
            "Integration updated",
            extra={
                "tenant_id": tenant_id,
                "integration_id": integration_id,
                "new_version": item.get("version"),
            },
        )

        return {
            k: v
            for k, v in item.items()
            if k not in {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK"}
        }

    def soft_delete(
        self,
        tenant_id: str,
        integration_id: str,
        expected_version: int,
    ) -> None:
        """Soft-delete an integration by setting status to 'deleted'.

        Uses optimistic locking via version condition.

        Raises:
            ConflictError: If the version does not match.
        """
        self.update(
            tenant_id=tenant_id,
            integration_id=integration_id,
            updates={"status": "deleted"},
            expected_version=expected_version,
            # A deleted integration has nothing for the refresher to renew.
            remove=_REFRESH_SCHEDULE_KEYS,
        )
        logger.info(
            "Integration soft-deleted",
            extra={
                "tenant_id": tenant_id,
                "integration_id": integration_id,
            },
        )

    def count_by_tenant(self, tenant_id: str) -> int:
        """Count active integrations for a tenant (for limit checking).

        Queries GSI1 with Select=COUNT to avoid transferring item data.
        The 500-integration limit is enforced by the domain service.
        """
        # Sum every page: one Select=COUNT page covers at most 1 MB of index
        # entries, so a large tenant was undercounted and admitted integrations
        # past MAX_INTEGRATIONS_PER_TENANT.
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": "GSI1PK = :pk",
            "ExpressionAttributeValues": {":pk": self._gsi1pk(tenant_id)},
            "Select": "COUNT",
        }
        total = 0
        while True:
            resp = self._table.query(**kwargs)
            total += int(resp.get("Count", 0))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                return total
            kwargs["ExclusiveStartKey"] = last_key

    # ------------------------------------------------------------------
    # Audit records
    # ------------------------------------------------------------------

    def create_audit_record(self, audit: Any) -> None:
        """Write an audit log entry with 180-day TTL.

        PK = TENANT#{tenantId}#INTEGRATION_AUDIT#{integrationId}
        SK = AUDIT#{timestamp}#{auditId}
        GSI3PK = TENANT#{tenantId}#AUDIT_LOG
        GSI3SK = TS#{timestamp}
        """
        timestamp_str = (
            audit.timestamp.isoformat()
            if isinstance(audit.timestamp, datetime)
            else str(audit.timestamp)
        )

        # Compute TTL: 180 days from now
        ttl_epoch = int(time.time()) + (AUDIT_TTL_DAYS * 24 * 60 * 60)

        data = json.loads(audit.model_dump_json()) if hasattr(audit, "model_dump_json") else {}
        data = self._convert_floats(data)
        data["ttl"] = ttl_epoch

        item: dict[str, Any] = {
            "PK": self._audit_pk(audit.tenant_id, audit.integration_id),
            "SK": self._audit_sk(timestamp_str, audit.audit_id),
            "GSI3PK": self._gsi3pk(audit.tenant_id),
            "GSI3SK": self._gsi3sk(timestamp_str),
            **data,
        }

        self._table.put_item(Item=item)

        logger.info(
            "Audit record created",
            extra={
                "tenant_id": audit.tenant_id,
                "integration_id": audit.integration_id,
                "action": audit.action if isinstance(audit.action, str) else audit.action.value,
                "audit_id": audit.audit_id,
            },
        )

    def list_audit_records(
        self,
        tenant_id: str,
        integration_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Query audit logs.

        If ``integration_id`` is provided, queries the table PK for
        per-integration audit records. Otherwise, queries GSI3 for all
        tenant audit records.

        Returns:
            Tuple of (items, next_cursor).
        """
        kwargs: dict[str, Any] = {
            "Limit": limit,
            "ScanIndexForward": False,  # Most recent first
        }

        if cursor:
            kwargs["ExclusiveStartKey"] = decode_cursor(cursor)

        if integration_id:
            # Per-integration audit: query table PK
            kwargs["KeyConditionExpression"] = "PK = :pk AND begins_with(SK, :sk_prefix)"
            kwargs["ExpressionAttributeValues"] = {
                ":pk": self._audit_pk(tenant_id, integration_id),
                ":sk_prefix": "AUDIT#",
            }
        else:
            # All tenant audit: query GSI3
            kwargs["IndexName"] = "GSI3"
            kwargs["KeyConditionExpression"] = "GSI3PK = :pk"
            kwargs["ExpressionAttributeValues"] = {
                ":pk": self._gsi3pk(tenant_id),
            }

        resp = self._table.query(**kwargs)
        items = resp.get("Items", [])

        # Strip DynamoDB key attributes
        cleaned = [
            {
                k: v
                for k, v in item.items()
                if k not in {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK"}
            }
            for item in items
        ]

        next_cursor = encode_cursor(resp.get("LastEvaluatedKey"))
        return cleaned, next_cursor
