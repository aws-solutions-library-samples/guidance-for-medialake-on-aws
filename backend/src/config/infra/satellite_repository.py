"""Repository layer for Satellite Region/Account data access.

Handles DynamoDB operations for:
- SatelliteRecord CRUD (create, get, list, update, delete)
- Query by tenant, status, region/account
- CrossAccountRegistration CRUD

Uses single-table design on the Config Service DynamoDB table.

DynamoDB key patterns:
    Satellite:    PK=TENANT#{tenantId}  SK=SATELLITE#region#{region}#account#{accountId}
    Registration: PK=TENANT#{tenantId}  SK=REGISTRATION#{registrationId}

All business-attribute keys are stored as snake_case.
Structural keys (PK, SK, GSI{1..5}{PK,SK}) remain UPPERCASE.

The repository accepts both snake_case and camelCase keys on input (normalized
to snake_case for storage) so legacy callers that still emit camelCase
(for example, API request payloads dumped with ``by_alias=True``) continue to
work during the rollout. All reads return dicts with snake_case business-field
keys.
"""

import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from domain.satellite_models import SatelliteStatus

from shared_utilities.dynamo_utils import strip_dynamo_keys

logger = Logger(child=True)

TABLE_NAME_ENV = "CONFIG_TABLE"

# Domain-specific DynamoDB keys to strip from raw items before returning.
# ``entity_type`` is the snake_case STD discriminator column written by this
# repository; the standard ``_DYNAMO_INTERNAL_KEYS`` set only covers the legacy
# camelCase ``entityType`` and the structural keys (PK/SK/GSI*PK/SK).
_CONFIG_EXTRA_KEYS: frozenset[str] = frozenset({"entity_type"})


# ---------------------------------------------------------------------------
# Input normalization helpers
# ---------------------------------------------------------------------------


# Explicit camelCase → snake_case rename table for known Config business
# attributes. Nested maps (proxy_regions, layers) are normalized by walking
# the top-level dict; the splitter below handles any stray camelCase key not
# present in the table so callers can pass Pydantic-dumped payloads without
# enumerating every field here.
_CAMEL_TO_SNAKE: dict[str, str] = {
    # Satellite
    "satelliteId": "satellite_id",
    "tenantId": "tenant_id",
    "accountId": "account_id",
    "displayName": "display_name",
    "managedBy": "managed_by",
    "provisioningRoleArn": "provisioning_role_arn",
    "executionRoleArn": "execution_role_arn",
    "externalId": "external_id",
    "deployedStackVersion": "deployed_stack_version",
    "eventBusArn": "event_bus_arn",
    "artifactBucket": "artifact_bucket",
    "pipelineIoBucket": "pipeline_io_bucket",
    "layerSyncStatus": "layer_sync_status",
    "artifactSyncStatus": "artifact_sync_status",
    "proxyRegions": "proxy_regions",
    "activeConnectors": "active_connectors",
    "activePipelines": "active_pipelines",
    "createdBy": "created_by",
    "createdAt": "created_at",
    "updatedAt": "updated_at",
    "entityType": "entity_type",
    "decommissionStartedAt": "decommission_started_at",
    # Registration
    "registrationId": "registration_id",
    "targetAccountId": "target_account_id",
    "enabledServices": "enabled_services",
    "templateVersion": "template_version",
    "templateGeneratedAt": "template_generated_at",
    "templateUrl": "template_url",
    "templateExpiresAt": "template_expires_at",
    "trustRoleArn": "trust_role_arn",
    "validatedAt": "validated_at",
}


def _split_camel(name: str) -> str:
    """Convert a camelCase identifier to snake_case.

    Pure ASCII splitter; leaves already-snake_case names unchanged.
    """
    if "_" in name or name.islower():
        return name
    out: list[str] = []
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0:
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def _normalize_keys(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize top-level camelCase keys in a dict to snake_case.

    Values are not recursively walked — nested maps like ``layers`` or items
    inside ``proxy_regions`` already use the naming convention set by their
    producers (Pydantic ``ProxyRegionConfig`` dumps with snake_case fields).
    """
    out: dict[str, Any] = {}
    for key, value in data.items():
        snake_key = _CAMEL_TO_SNAKE.get(key, _split_camel(key))
        out[snake_key] = value
    return out


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


class SatelliteRepository:
    """Repository for satellite region/account records in Config DynamoDB."""

    def __init__(self, table_name: str | None = None) -> None:
        self._dynamodb = boto3.resource("dynamodb")
        resolved_name = table_name or os.environ.get(TABLE_NAME_ENV, "")
        self._table = self._dynamodb.Table(resolved_name)

    # ------------------------------------------------------------------
    # Key helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}"

    def _find_first(
        self, tenant_id: str, sk_prefix: str, filter_expr: Any
    ) -> dict[str, Any] | None:
        """First item under ``PK=TENANT#t, SK begins_with(prefix)`` matching the filter.

        Paginates on ``LastEvaluatedKey``. DynamoDB applies ``Limit`` to
        the items it EVALUATES, before ``FilterExpression``; the old
        ``Limit=1`` therefore inspected exactly one SK-ordered row and only
        matched when the target happened to sort first — so a tenant with two
        satellites could manage only the lexicographically-first region.
        """
        params: dict[str, Any] = {
            "KeyConditionExpression": (
                Key("PK").eq(self._pk(tenant_id)) & Key("SK").begins_with(sk_prefix)
            ),
            "FilterExpression": filter_expr,
        }
        while True:
            response = self._table.query(**params)
            items = response.get("Items", [])
            if items:
                return items[0]
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return None
            params["ExclusiveStartKey"] = last_key

    @staticmethod
    def _satellite_sk(region: str, account_id: str) -> str:
        return f"SATELLITE#region#{region}#account#{account_id}"

    @staticmethod
    def _registration_sk(registration_id: str) -> str:
        return f"REGISTRATION#{registration_id}"

    # ==================================================================
    # Satellite CRUD
    # ==================================================================

    def create_satellite(self, satellite_data: dict[str, Any]) -> dict[str, Any]:
        """Create a new satellite record.

        Args:
            satellite_data: Dict with at least tenant_id/tenantId, region,
                            account_id/accountId, satellite_id/satelliteId,
                            type, and status fields. Keys may be snake_case
                            or camelCase; they are normalized before storage.

        Returns:
            The created satellite item (snake_case keys, structural keys
            preserved as uppercase).

        Raises:
            ConditionalCheckFailedException if a satellite already exists
            for the same (tenant_id, region, account_id) tuple, unless that
            record is decommissioned or failed. Those are replaced whole, so a
            region can be registered again after it was decommissioned.
        """
        normalized = _normalize_keys(satellite_data)

        now = datetime.now(UTC).isoformat()
        tenant_id = normalized["tenant_id"]
        region = normalized["region"]
        account_id = normalized["account_id"]

        item: dict[str, Any] = {
            **normalized,
            "PK": self._pk(tenant_id),
            "SK": self._satellite_sk(region, account_id),
            "entity_type": "SATELLITE",
            "created_at": normalized.get("created_at", now),
            "updated_at": now,
        }

        # A decommissioned or failed record for the same region and account may be replaced:
        # the register routes already allow it, and without this the write refused it and the
        # region could never be registered again (found re-registering a released region).
        # Its model_runtime extension was cleared when its location was released.
        self._table.put_item(
            Item=item,
            ConditionExpression=(
                "attribute_not_exists(PK) OR (#st IN (:decommissioned, :failed) "
                "AND attribute_not_exists(model_runtime))"
            ),
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":decommissioned": SatelliteStatus.DECOMMISSIONED.value,
                ":failed": SatelliteStatus.FAILED.value,
            },
        )
        logger.info(
            "Created satellite record",
            extra={
                "satellite_id": normalized.get("satellite_id"),
                "region": region,
                "account_id": account_id,
            },
        )
        return item

    def get_satellite(self, tenant_id: str, region: str, account_id: str) -> dict[str, Any] | None:
        """Get a satellite by its composite key (tenant, region, account)."""
        try:
            response = self._table.get_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": self._satellite_sk(region, account_id),
                }
            )
            item = response.get("Item")
            if not item:
                return None
            return strip_dynamo_keys(item, extra_keys=_CONFIG_EXTRA_KEYS)
        except Exception as e:
            logger.error(
                "Failed to get satellite",
                extra={"tenant_id": tenant_id, "region": region, "error": str(e)},
            )
            return None

    def get_satellite_by_id(self, tenant_id: str, satellite_id: str) -> dict[str, Any] | None:
        """Get a satellite by its satellite_id.

        Queries all SATELLITE# sort keys for the tenant (every page) and filters
        by the snake_case ``satellite_id`` attribute.
        """
        try:
            item = self._find_first(tenant_id, "SATELLITE#", Attr("satellite_id").eq(satellite_id))
            if item is None:
                return None
            return strip_dynamo_keys(item, extra_keys=_CONFIG_EXTRA_KEYS)
        except Exception as e:
            logger.error(
                "Failed to get satellite by id",
                extra={
                    "tenant_id": tenant_id,
                    "satellite_id": satellite_id,
                    "error": str(e),
                },
            )
            return None

    def list_satellites_by_tenant(self, tenant_id: str) -> list[dict[str, Any]]:
        """List all satellite records for a tenant.

        Returns all items with SK beginning with SATELLITE#.
        """
        try:
            response = self._table.query(
                KeyConditionExpression=(
                    Key("PK").eq(self._pk(tenant_id)) & Key("SK").begins_with("SATELLITE#")
                ),
            )
            items = response.get("Items", [])

            # Handle pagination for large result sets
            while response.get("LastEvaluatedKey"):
                response = self._table.query(
                    KeyConditionExpression=(
                        Key("PK").eq(self._pk(tenant_id)) & Key("SK").begins_with("SATELLITE#")
                    ),
                    ExclusiveStartKey=response["LastEvaluatedKey"],
                )
                items.extend(response.get("Items", []))

            return [strip_dynamo_keys(item, extra_keys=_CONFIG_EXTRA_KEYS) for item in items]
        except Exception as e:
            logger.error(
                "Failed to list satellites",
                extra={"tenant_id": tenant_id, "error": str(e)},
            )
            return []

    def update_satellite_status(
        self,
        tenant_id: str,
        region: str,
        account_id: str,
        status: str,
    ) -> dict[str, Any] | None:
        """Update the status of a satellite record.

        Returns the updated item or None if not found.
        """
        now = datetime.now(UTC).isoformat()
        try:
            response = self._table.update_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": self._satellite_sk(region, account_id),
                },
                UpdateExpression="SET #status = :status, updated_at = :now",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":status": status, ":now": now},
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
            return strip_dynamo_keys(response["Attributes"], extra_keys=_CONFIG_EXTRA_KEYS)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

    def update_satellite(
        self,
        tenant_id: str,
        region: str,
        account_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Partial update of a satellite record.

        Accepts an arbitrary dict of top-level attribute updates. Keys may be
        snake_case or camelCase; they are normalized to snake_case before
        building the UpdateExpression. Reserved DynamoDB attribute names are
        handled via ExpressionAttributeNames.

        Returns the updated item (snake_case) or None if not found.
        """
        if not updates:
            return self.get_satellite(tenant_id, region, account_id)

        normalized_updates = _normalize_keys(updates)

        now = datetime.now(UTC).isoformat()
        set_parts: list[str] = ["updated_at = :_now"]
        expr_names: dict[str, str] = {}
        expr_values: dict[str, Any] = {":_now": now}

        # Reserved words that need aliasing
        reserved = {"status", "type", "name"}

        for idx, (key, value) in enumerate(normalized_updates.items()):
            placeholder_val = f":v{idx}"
            if key in reserved:
                alias = f"#a{idx}"
                expr_names[alias] = key
                set_parts.append(f"{alias} = {placeholder_val}")
            else:
                set_parts.append(f"{key} = {placeholder_val}")
            expr_values[placeholder_val] = value

        update_expr = "SET " + ", ".join(set_parts)

        try:
            kwargs: dict[str, Any] = {
                "Key": {
                    "PK": self._pk(tenant_id),
                    "SK": self._satellite_sk(region, account_id),
                },
                "UpdateExpression": update_expr,
                "ExpressionAttributeValues": expr_values,
                "ConditionExpression": "attribute_exists(PK)",
                "ReturnValues": "ALL_NEW",
            }
            if expr_names:
                kwargs["ExpressionAttributeNames"] = expr_names

            response = self._table.update_item(**kwargs)
            return strip_dynamo_keys(response["Attributes"], extra_keys=_CONFIG_EXTRA_KEYS)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

    def begin_decommission(
        self,
        tenant_id: str,
        region: str,
        account_id: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Move a satellite to ``decommissioning`` only while it hosts no model location.

        Conditional on the record having no ``model_runtime`` extension,
        so this and a runtime location attach (which requires ``active`` and no extension)
        cannot both succeed. Returns the updated item, or ``None`` when the record is missing
        or now carries the extension.
        """
        now = datetime.now(UTC).isoformat()
        values: dict[str, Any] = {":status": "decommissioning", ":now": now}
        sets = ["#status = :status", "updated_at = :now"]
        for idx, (key, value) in enumerate(_normalize_keys(extra or {}).items()):
            sets.append(f"{key} = :x{idx}")
            values[f":x{idx}"] = value
        try:
            response = self._table.update_item(
                Key={"PK": self._pk(tenant_id), "SK": self._satellite_sk(region, account_id)},
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=(
                    "attribute_exists(PK) AND (attribute_not_exists(model_runtime)"
                    " OR model_runtime = :null)"
                ),
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={**values, ":null": None},
                ReturnValues="ALL_NEW",
            )
            return strip_dynamo_keys(response["Attributes"], extra_keys=_CONFIG_EXTRA_KEYS)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

    def update_satellite_status_if(
        self, tenant_id: str, region: str, account_id: str, *, expected: str, status: str
    ) -> bool:
        """Set ``status`` only while the record is in ``expected``; whether it changed."""
        try:
            self._table.update_item(
                Key={"PK": self._pk(tenant_id), "SK": self._satellite_sk(region, account_id)},
                UpdateExpression="SET #status = :status, updated_at = :now",
                ConditionExpression="#status = :expected",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":status": status,
                    ":expected": expected,
                    ":now": datetime.now(UTC).isoformat(),
                },
            )
            return True
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def delete_satellite(self, tenant_id: str, region: str, account_id: str) -> bool:
        """Delete a satellite record.

        Returns True if deleted, False if not found.
        """
        try:
            self._table.delete_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": self._satellite_sk(region, account_id),
                },
                ConditionExpression="attribute_exists(PK)",
            )
            logger.info(
                "Deleted satellite record",
                extra={
                    "tenant_id": tenant_id,
                    "region": region,
                    "account_id": account_id,
                },
            )
            return True
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def query_by_status(self, tenant_id: str, status: str) -> list[dict[str, Any]]:
        """Query satellites for a tenant filtered by status.

        Uses a query on PK + SK prefix with a filter on the status attribute.
        """
        try:
            response = self._table.query(
                KeyConditionExpression=(
                    Key("PK").eq(self._pk(tenant_id)) & Key("SK").begins_with("SATELLITE#")
                ),
                FilterExpression=Attr("status").eq(status),
            )
            items = response.get("Items", [])

            while response.get("LastEvaluatedKey"):
                response = self._table.query(
                    KeyConditionExpression=(
                        Key("PK").eq(self._pk(tenant_id)) & Key("SK").begins_with("SATELLITE#")
                    ),
                    FilterExpression=Attr("status").eq(status),
                    ExclusiveStartKey=response["LastEvaluatedKey"],
                )
                items.extend(response.get("Items", []))

            return [strip_dynamo_keys(item, extra_keys=_CONFIG_EXTRA_KEYS) for item in items]
        except Exception as e:
            logger.error(
                "Failed to query satellites by status",
                extra={"tenant_id": tenant_id, "status": status, "error": str(e)},
            )
            return []

    # ==================================================================
    # CrossAccountRegistration CRUD
    # ==================================================================

    def create_registration(self, registration_data: dict[str, Any]) -> dict[str, Any]:
        """Create a cross-account registration record.

        Args:
            registration_data: Dict with at least tenant_id/tenantId,
                               registration_id/registrationId,
                               target_account_id/targetAccountId,
                               external_id/externalId, regions. Keys may be
                               snake_case or camelCase; they are normalized
                               before storage.

        Returns:
            The created registration item (snake_case keys, structural keys
            preserved as uppercase).

        Raises:
            ConditionalCheckFailedException if a registration with the same
            (tenant_id, registration_id) already exists.
        """
        normalized = _normalize_keys(registration_data)

        now = datetime.now(UTC).isoformat()
        tenant_id = normalized["tenant_id"]
        registration_id = normalized["registration_id"]

        item: dict[str, Any] = {
            **normalized,
            "PK": self._pk(tenant_id),
            "SK": self._registration_sk(registration_id),
            "entity_type": "CROSS_ACCOUNT_REGISTRATION",
            "created_at": normalized.get("created_at", now),
            "updated_at": now,
        }

        self._table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
        )
        logger.info(
            "Created cross-account registration",
            extra={
                "registration_id": registration_id,
                "target_account_id": normalized.get("target_account_id"),
            },
        )
        return item

    def get_registration(self, tenant_id: str, registration_id: str) -> dict[str, Any] | None:
        """Get a cross-account registration by ID."""
        try:
            response = self._table.get_item(
                Key={
                    "PK": self._pk(tenant_id),
                    "SK": self._registration_sk(registration_id),
                }
            )
            item = response.get("Item")
            if not item:
                return None
            return strip_dynamo_keys(item, extra_keys=_CONFIG_EXTRA_KEYS)
        except Exception as e:
            logger.error(
                "Failed to get registration",
                extra={
                    "tenant_id": tenant_id,
                    "registration_id": registration_id,
                    "error": str(e),
                },
            )
            return None

    def get_registration_by_account(
        self, tenant_id: str, target_account_id: str
    ) -> dict[str, Any] | None:
        """Get a cross-account registration by target account ID.

        Queries all REGISTRATION# sort keys for the tenant (every page) and
        filters by the snake_case ``target_account_id`` attribute. Returns the
        first match.
        """
        try:
            item = self._find_first(
                tenant_id, "REGISTRATION#", Attr("target_account_id").eq(target_account_id)
            )
            if item is None:
                return None
            return strip_dynamo_keys(item, extra_keys=_CONFIG_EXTRA_KEYS)
        except Exception as e:
            logger.error(
                "Failed to get registration by account",
                extra={
                    "tenant_id": tenant_id,
                    "target_account_id": target_account_id,
                    "error": str(e),
                },
            )
            return None

    def update_registration(
        self,
        tenant_id: str,
        registration_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Partial update of a cross-account registration record.

        Accepts snake_case or camelCase input keys; they are normalized to
        snake_case before building the UpdateExpression.

        Returns the updated item (snake_case) or None if not found.
        """
        if not updates:
            return self.get_registration(tenant_id, registration_id)

        normalized_updates = _normalize_keys(updates)

        now = datetime.now(UTC).isoformat()
        set_parts: list[str] = ["updated_at = :_now"]
        expr_names: dict[str, str] = {}
        expr_values: dict[str, Any] = {":_now": now}

        reserved = {"status", "type", "name"}

        for idx, (key, value) in enumerate(normalized_updates.items()):
            placeholder_val = f":v{idx}"
            if key in reserved:
                alias = f"#a{idx}"
                expr_names[alias] = key
                set_parts.append(f"{alias} = {placeholder_val}")
            else:
                set_parts.append(f"{key} = {placeholder_val}")
            expr_values[placeholder_val] = value

        update_expr = "SET " + ", ".join(set_parts)

        try:
            kwargs: dict[str, Any] = {
                "Key": {
                    "PK": self._pk(tenant_id),
                    "SK": self._registration_sk(registration_id),
                },
                "UpdateExpression": update_expr,
                "ExpressionAttributeValues": expr_values,
                "ConditionExpression": "attribute_exists(PK)",
                "ReturnValues": "ALL_NEW",
            }
            if expr_names:
                kwargs["ExpressionAttributeNames"] = expr_names

            response = self._table.update_item(**kwargs)
            return strip_dynamo_keys(response["Attributes"], extra_keys=_CONFIG_EXTRA_KEYS)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None
