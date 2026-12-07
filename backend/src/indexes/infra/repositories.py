"""DynamoDB repository for Search Index records — Config table, single-table design.

Key patterns:
    PK  = TENANT#{tenant_id}#SYSTEM_SETTINGS
    SK  = SEARCH_INDEX#{id}

    GSI1PK = TENANT#{tenant_id}#INDEX_TYPE#{index_type}
    GSI1SK = STATUS#{status}#{id}
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.models import SearchIndex

from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.exceptions import ConflictError, NotFoundError
from shared_utilities.pagination import decode_cursor, encode_cursor

logger = Logger(child=True)

# Module-level singleton — reused across warm invocations
_dynamodb = boto3.resource("dynamodb")

# Key constants
_ENTITY_TYPE = "SEARCH_INDEX"
_PK_SUFFIX = "SYSTEM_SETTINGS"
_SK_PREFIX = "SEARCH_INDEX#"

# Snake_case business attributes that strip_dynamo_keys should strip alongside
# the structural keys (PK/SK/GSI*). These are storage-only fields that are not
# part of the SearchIndex domain model.
_INDEX_EXTRA_KEYS = frozenset({"tenant_id", "entity_type", "ttl"})

# TTL for soft-deleted records: 30 days
_DELETE_TTL_DAYS = 30


def _pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}#{_PK_SUFFIX}"


def _sk(index_id: str) -> str:
    return f"{_SK_PREFIX}{index_id}"


def _gsi1pk(tenant_id: str, index_type: str) -> str:
    return f"TENANT#{tenant_id}#INDEX_TYPE#{index_type}"


def _gsi1sk(status: str, index_id: str) -> str:
    return f"STATUS#{status}#{index_id}"


class SearchIndexRepository:
    """DynamoDB repository for SEARCH_INDEX records in the Config table.

    All operations are tenant-scoped via the partition key
    ``TENANT#{tenant_id}#SYSTEM_SETTINGS``.
    """

    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = table_name or os.environ["CONFIG_TABLE_NAME"]
        self._table = _dynamodb.Table(self._table_name)

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def create_index(
        self,
        tenant_id: str,
        index_id: str,
        body: Any,
        created_by: str,
    ) -> SearchIndex:
        """Create a new SEARCH_INDEX record with status ``pending``.

        Uses ``ConditionExpression: attribute_not_exists(PK)`` to prevent
        duplicate creation.

        Returns:
            The created SearchIndex domain model.

        Raises:
            ConflictError: If a record with the same PK/SK already exists.
        """
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        # Request/body models still use camelCase attribute names (API contract).
        index_type = body.indexType if hasattr(body, "indexType") else body["indexType"]
        storage_backend = (
            body.storageBackend if hasattr(body, "storageBackend") else body["storageBackend"]
        )

        # Extract optional fields
        description = body.description if hasattr(body, "description") else body.get("description")
        keyword_config = (
            body.keywordConfig if hasattr(body, "keywordConfig") else body.get("keywordConfig")
        )
        vector_config = (
            body.vectorConfig if hasattr(body, "vectorConfig") else body.get("vectorConfig")
        )

        # Serialize configs if they are Pydantic models
        kw_config_dict = (
            keyword_config.model_dump()
            if keyword_config is not None and hasattr(keyword_config, "model_dump")
            else keyword_config
        )
        vec_config_dict = (
            vector_config.model_dump()
            if vector_config is not None and hasattr(vector_config, "model_dump")
            else vector_config
        )

        # Construct domain model from business fields only
        domain_model = SearchIndex(
            id=index_id,
            name=body.name if hasattr(body, "name") else body["name"],
            description=description or "",
            index_type=index_type,
            storage_backend=storage_backend,
            provisioning_mode="admin",
            status="pending",
            is_system=False,
            is_default=False,
            keyword_config=kw_config_dict,
            vector_config=vec_config_dict,
            version=1,
            created_at=now,
            created_by=created_by,
            updated_at=now,
        )

        # Build DDB item with internal structural keys (PK, SK, GSI*) plus
        # snake_case business attributes.
        item: dict[str, Any] = {
            "PK": _pk(tenant_id),
            "SK": _sk(index_id),
            "id": domain_model.id,
            "tenant_id": tenant_id,
            "entity_type": _ENTITY_TYPE,
            "name": domain_model.name,
            "index_type": domain_model.index_type,
            "status": domain_model.status,
            "storage_backend": domain_model.storage_backend,
            "provisioning_mode": domain_model.provisioning_mode,
            "is_system": domain_model.is_system,
            "is_default": domain_model.is_default,
            "created_at": domain_model.created_at,
            "created_by": domain_model.created_by,
            "updated_at": domain_model.updated_at,
            "version": domain_model.version,
            # GSI1 keys
            "GSI1PK": _gsi1pk(tenant_id, index_type),
            "GSI1SK": _gsi1sk("pending", index_id),
        }

        if description is not None:
            item["description"] = description
        if kw_config_dict is not None:
            item["keyword_config"] = kw_config_dict
        if vec_config_dict is not None:
            item["vector_config"] = vec_config_dict

        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ConflictError(f"Search index '{index_id}' already exists") from exc
            raise

        return domain_model

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get_index(self, tenant_id: str, index_id: str) -> SearchIndex | None:
        """Get a single SEARCH_INDEX record by PK/SK.

        Returns:
            A SearchIndex domain model, or ``None`` if not found.
        """
        resp = self._table.get_item(
            Key={"PK": _pk(tenant_id), "SK": _sk(index_id)},
        )
        item = resp.get("Item")
        if not item:
            return None
        cleaned = strip_dynamo_keys(item, extra_keys=_INDEX_EXTRA_KEYS)
        return SearchIndex.model_validate(cleaned)

    # ------------------------------------------------------------------
    # List
    # ------------------------------------------------------------------

    def list_indexes(
        self,
        tenant_id: str,
        index_type: str | None = None,
        status: str | None = None,
        storage_backend: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[SearchIndex], str | None]:
        """List SEARCH_INDEX records with optional filters and cursor pagination.

        When ``index_type`` is provided, queries GSI1 for efficient filtering.
        Otherwise, queries the base table by PK with SK prefix filter.

        Returns:
            Tuple of (SearchIndex domain models, next_cursor).
        """
        query_params: dict[str, Any] = {"Limit": limit}

        if cursor:
            try:
                query_params["ExclusiveStartKey"] = decode_cursor(cursor)
            except (ValueError, Exception):
                logger.warning("Invalid pagination cursor, ignoring")

        if index_type:
            # Use GSI1 for efficient type-based queries
            query_params["IndexName"] = "GSI1"
            query_params["KeyConditionExpression"] = "GSI1PK = :gsi1pk"
            expr_values: dict[str, Any] = {
                ":gsi1pk": _gsi1pk(tenant_id, index_type),
            }

            # If status is also provided, use begins_with on GSI1SK
            if status:
                query_params["KeyConditionExpression"] += " AND begins_with(GSI1SK, :sk_prefix)"
                expr_values[":sk_prefix"] = f"STATUS#{status}#"

            query_params["ExpressionAttributeValues"] = expr_values
        else:
            # Query base table by PK with SK prefix
            query_params["KeyConditionExpression"] = "PK = :pk AND begins_with(SK, :sk_prefix)"
            query_params["ExpressionAttributeValues"] = {
                ":pk": _pk(tenant_id),
                ":sk_prefix": _SK_PREFIX,
            }

            # Apply status as a filter expression on base table query
            if status:
                query_params["FilterExpression"] = "#st = :status_val"
                query_params["ExpressionAttributeNames"] = {"#st": "status"}
                query_params["ExpressionAttributeValues"][":status_val"] = status

        # Apply storage_backend as a filter expression
        if storage_backend:
            filter_expr = query_params.get("FilterExpression", "")
            expr_names = query_params.get("ExpressionAttributeNames", {})
            if filter_expr:
                filter_expr += " AND #sb = :sb_val"
            else:
                filter_expr = "#sb = :sb_val"
            expr_names["#sb"] = "storage_backend"
            query_params["ExpressionAttributeValues"][":sb_val"] = storage_backend
            query_params["FilterExpression"] = filter_expr
            query_params["ExpressionAttributeNames"] = expr_names

        resp = self._table.query(**query_params)
        items = resp.get("Items", [])
        domain_models = [
            SearchIndex.model_validate(strip_dynamo_keys(item, extra_keys=_INDEX_EXTRA_KEYS))
            for item in items
        ]
        next_cursor = encode_cursor(resp.get("LastEvaluatedKey"))
        return domain_models, next_cursor

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    def update_index(
        self,
        tenant_id: str,
        index_id: str,
        updates: dict[str, Any],
        expected_version: int,
        updated_by: str | None = None,
    ) -> SearchIndex:
        """Update a SEARCH_INDEX record with optimistic concurrency.

        Increments ``version`` by 1 and updates ``updated_at`` and ``updated_by``.

        Returns:
            The updated SearchIndex domain model.

        Raises:
            ConflictError: If ``expected_version`` does not match.
            NotFoundError: If the record does not exist.
        """
        pk = _pk(tenant_id)
        sk = _sk(index_id)
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")

        update_parts = [
            "#updated_at = :updated_at",
            "#ver = #ver + :one",
        ]
        expr_names: dict[str, str] = {
            "#updated_at": "updated_at",
            "#ver": "version",
        }
        expr_values: dict[str, Any] = {
            ":updated_at": now,
            ":one": 1,
            ":expected_ver": expected_version,
        }

        if updated_by is not None:
            update_parts.append("#updated_by = :updated_by")
            expr_names["#updated_by"] = "updated_by"
            expr_values[":updated_by"] = updated_by

        for key, value in updates.items():
            attr_name = f"#{key}"
            attr_value = f":{key}"
            update_parts.append(f"{attr_name} = {attr_value}")
            expr_names[attr_name] = key
            expr_values[attr_value] = value

        update_expr = "SET " + ", ".join(update_parts)
        condition = "attribute_exists(PK) AND #ver = :expected_ver"

        try:
            resp = self._table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression=update_expr,
                ConditionExpression=condition,
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # Distinguish between not-found and version mismatch
                existing = self.get_index(tenant_id, index_id)
                if existing is None:
                    raise NotFoundError(f"Search index '{index_id}' not found") from exc
                raise ConflictError(
                    f"Search index '{index_id}' version conflict "
                    f"(expected {expected_version}, current {existing.version})"
                ) from exc
            raise

        cleaned = strip_dynamo_keys(resp["Attributes"], extra_keys=_INDEX_EXTRA_KEYS)
        return SearchIndex.model_validate(cleaned)

    # ------------------------------------------------------------------
    # Status transitions
    # ------------------------------------------------------------------

    def update_status(
        self,
        tenant_id: str,
        index_id: str,
        new_status: str,
        expected_version: int,
        extra_updates: dict[str, Any] | None = None,
        updated_by: str | None = None,
    ) -> SearchIndex:
        """Update the status of a SEARCH_INDEX record with version check.

        Also rebuilds GSI1SK to reflect the new status.

        Returns:
            The updated SearchIndex domain model.

        Raises:
            ConflictError: If ``expected_version`` does not match.
            NotFoundError: If the record does not exist.
        """
        pk = _pk(tenant_id)
        sk = _sk(index_id)
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")

        update_parts = [
            "#st = :new_status",
            "#updated_at = :updated_at",
            "#ver = #ver + :one",
            "#gsi1sk = :gsi1sk",
        ]
        expr_names: dict[str, str] = {
            "#st": "status",
            "#updated_at": "updated_at",
            "#ver": "version",
            "#gsi1sk": "GSI1SK",
        }
        expr_values: dict[str, Any] = {
            ":new_status": new_status,
            ":updated_at": now,
            ":one": 1,
            ":expected_ver": expected_version,
            ":gsi1sk": _gsi1sk(new_status, index_id),
        }

        if updated_by is not None:
            update_parts.append("#updated_by = :updated_by")
            expr_names["#updated_by"] = "updated_by"
            expr_values[":updated_by"] = updated_by

        if extra_updates:
            for key, value in extra_updates.items():
                attr_name = f"#{key}"
                attr_value = f":{key}"
                update_parts.append(f"{attr_name} = {attr_value}")
                expr_names[attr_name] = key
                expr_values[attr_value] = value

        update_expr = "SET " + ", ".join(update_parts)
        condition = "attribute_exists(PK) AND #ver = :expected_ver"

        try:
            resp = self._table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression=update_expr,
                ConditionExpression=condition,
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                existing = self.get_index(tenant_id, index_id)
                if existing is None:
                    raise NotFoundError(f"Search index '{index_id}' not found") from exc
                raise ConflictError(
                    f"Search index '{index_id}' version conflict "
                    f"(expected {expected_version}, current {existing.version})"
                ) from exc
            raise

        cleaned = strip_dynamo_keys(resp["Attributes"], extra_keys=_INDEX_EXTRA_KEYS)
        return SearchIndex.model_validate(cleaned)

    # ------------------------------------------------------------------
    # Soft delete
    # ------------------------------------------------------------------

    def delete_index_record(
        self,
        tenant_id: str,
        index_id: str,
        expected_version: int,
    ) -> SearchIndex:
        """Soft-delete a SEARCH_INDEX record by setting status to ``deleted`` with TTL.

        Sets a TTL of 30 days from now for automatic DynamoDB cleanup.

        Returns:
            The updated SearchIndex domain model.

        Raises:
            ConflictError: If ``expected_version`` does not match.
            NotFoundError: If the record does not exist.
        """
        ttl = int(time.time()) + (_DELETE_TTL_DAYS * 86400)
        return self.update_status(
            tenant_id=tenant_id,
            index_id=index_id,
            new_status="deleted",
            expected_version=expected_version,
            extra_updates={"ttl": ttl},
        )
