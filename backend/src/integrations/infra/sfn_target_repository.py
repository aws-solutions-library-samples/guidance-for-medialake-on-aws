"""DynamoDB adapter for external Step Functions target registrations.

Registered targets are the ONLY way a pipeline may reference an external
state machine — free-form ARNs in node config are prohibited.
Targets live in the integrations table, tenant-partitioned:

    PK  = TENANT#{tenantId}#SFN_TARGET#{targetId}
    SK  = METADATA

    GSI1  PK = TENANT#{tenantId}#SFN_TARGETS
          SK = NAME#{name}

"""

from __future__ import annotations

from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

_dynamodb = boto3.resource("dynamodb")

_KEY_ATTRS = {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK"}


class SfnTargetConflictError(Exception):
    """A target with this id (or name) already exists for the tenant."""


class SfnTargetNotFoundError(Exception):
    """The requested target registration does not exist."""


class SfnTargetRepository:
    """DynamoDB adapter for external SFN target registrations."""

    def __init__(self, table: Any | None = None, table_name: str | None = None) -> None:
        if table is not None:
            self._table = table
        else:
            import os

            name = table_name or os.environ["INTEGRATIONS_TABLE_NAME"]
            self._table = _dynamodb.Table(name)

    @staticmethod
    def _pk(tenant_id: str, target_id: str) -> str:
        return f"TENANT#{tenant_id}#SFN_TARGET#{target_id}"

    @staticmethod
    def _gsi1pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}#SFN_TARGETS"

    @staticmethod
    def _clean(item: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in item.items() if k not in _KEY_ATTRS}

    def create(self, target: dict[str, Any]) -> None:
        """Create a target registration (conditional — never overwrites)."""
        item = {
            "PK": self._pk(target["tenant_id"], target["target_id"]),
            "SK": "METADATA",
            "GSI1PK": self._gsi1pk(target["tenant_id"]),
            "GSI1SK": f"NAME#{target['name']}",
            **target,
        }
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise SfnTargetConflictError(target["target_id"]) from exc
            raise
        logger.info(
            "SFN target registered",
            extra={"tenant_id": target["tenant_id"], "target_id": target["target_id"]},
        )

    def get_by_id(self, tenant_id: str, target_id: str) -> dict[str, Any] | None:
        resp = self._table.get_item(Key={"PK": self._pk(tenant_id, target_id), "SK": "METADATA"})
        item = resp.get("Item")
        return self._clean(item) if item else None

    def list_by_tenant(self, tenant_id: str) -> list[dict[str, Any]]:
        resp = self._table.query(
            IndexName="GSI1",
            KeyConditionExpression="GSI1PK = :pk",
            ExpressionAttributeValues={":pk": self._gsi1pk(tenant_id)},
        )
        return [self._clean(i) for i in resp.get("Items", [])]

    def list_all(self) -> list[dict[str, Any]]:
        """Every tenant's target registrations — the invoker-policy derivation read.

        The ``{prefix}-{env}-ext-sfn-invoker`` role is per-DEPLOYMENT, not
        per-tenant, so the policy derived from the registry must be derived from
        the WHOLE registry: rebuilding it from one tenant's rows would delete
        every other tenant's statements on each mutation (and the policy outright
        when the mutating tenant's list is empty).

        A ``Scan`` is deliberate. The registry holds one row per registered state
        machine per tenant — units, not thousands — and this runs only on a
        registry mutation, never on a request path. A cross-tenant GSI would be
        infrastructure for a table this read never stresses.
        """
        items: list[dict[str, Any]] = []
        scan_kwargs: dict[str, Any] = {
            "FilterExpression": "contains(PK, :marker) AND SK = :meta",
            "ExpressionAttributeValues": {":marker": "#SFN_TARGET#", ":meta": "METADATA"},
        }
        while True:
            resp = self._table.scan(**scan_kwargs)
            items.extend(self._clean(i) for i in resp.get("Items", []))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                return items
            scan_kwargs["ExclusiveStartKey"] = last_key

    def deactivate(self, tenant_id: str, target_id: str) -> None:
        """Deactivate a target (soft — blocks new deploys referencing it)."""
        from datetime import UTC, datetime

        try:
            self._table.update_item(
                Key={"PK": self._pk(tenant_id, target_id), "SK": "METADATA"},
                UpdateExpression="SET #status = :inactive, #upd = :now",
                ConditionExpression="attribute_exists(PK)",
                ExpressionAttributeNames={"#status": "status", "#upd": "updated_at"},
                ExpressionAttributeValues={
                    ":inactive": "inactive",
                    ":now": datetime.now(UTC).isoformat(),
                },
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise SfnTargetNotFoundError(target_id) from exc
            raise
        logger.info(
            "SFN target deactivated",
            extra={"tenant_id": tenant_id, "target_id": target_id},
        )
